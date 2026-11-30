"""TorrentZip — ZIP o BITOWO POWTARZALNEJ postaci (jak TrrntZip / RomVault).

Ta sama zawartość (te same nazwy i dane) daje zawsze te same bajty pliku, więc
ten sam zip w dwóch DAT-ach to jeden plik fizyczny + hardlink (dedup), a
RomVault uznaje go za poprawny i nie przepakowuje.

Reguły formatu:
- pliki posortowane po nazwie bez rozróżniania wielkości liter (remis →
  porządek z rozróżnianiem), separator „/";
- deflate zlib poziom 9 (raw, okno 15, memLevel 8), flaga 0x0002 („max");
- stała data/czas DOS 1996-12-24 23:32:00, brak pól extra, atrybuty 0,
  „version made by" 0, „needed" 20 (45 dla zip64);
- komentarz końcowy `TORRENTZIPPED-XXXXXXXX` = CRC32 katalogu centralnego.
"""
from __future__ import annotations
from .diag import log_suppressed

import os
import ctypes.util
import struct
import threading
import zlib
from pathlib import Path
from typing import BinaryIO, Callable, Iterable, Optional, Tuple

import ctypes
import sys

TZ_TIME = 0xBC00              # 23:32:00
TZ_DATE = 0x2198              # 1996-12-24
_FLAG_MAX = 0x0002
_FLAG_UTF8 = 0x0800
_ZIP64_LIMIT = 0xFFFFFFFF
_CHUNK = 4 * 1024 * 1024
COMMENT_PREFIX = b"TORRENTZIPPED-"

# źródło danych członka: bajty albo funkcja otwierająca strumień do odczytu
Source = "bytes | Callable[[], BinaryIO]"
ProgCB = Callable[[int, int, str], None]


# --- KLASYCZNY zlib (bitowa zgodność z RomVault/TrrntZip) --------------------
# Python 3.14 na Windows ma zlib-ng — kompresuje INACZEJ (0/10 zgodnych
# strumieni). Klasyczny zlib 1.2.11/1.3.1/1.3.2 = 10/10 identycznych z
# TorrentZipami RomVaulta. Dołączona `chd_zlib1.dll` (zlib 1.3.2 mingw, tylko
# kernel32/msvcrt).

class _ZStream(ctypes.Structure):
    _fields_ = [("next_in", ctypes.c_void_p), ("avail_in", ctypes.c_uint),
                ("total_in", ctypes.c_ulong), ("next_out", ctypes.c_void_p),
                ("avail_out", ctypes.c_uint), ("total_out", ctypes.c_ulong),
                ("msg", ctypes.c_char_p), ("state", ctypes.c_void_p),
                ("zalloc", ctypes.c_void_p), ("zfree", ctypes.c_void_p),
                ("opaque", ctypes.c_void_p), ("data_type", ctypes.c_int),
                ("adler", ctypes.c_ulong), ("reserved", ctypes.c_ulong)]


_ZLIB = None          # ctypes.CDLL albo False (brak)
_ZLIB_LOCK = threading.Lock()


def _configure_zlib_signatures(lib: ctypes.CDLL) -> None:
    lib.zlibVersion.argtypes = []
    lib.zlibVersion.restype = ctypes.c_char_p
    lib.deflateInit2_.argtypes = [
        ctypes.c_void_p,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_char_p,
        ctypes.c_int,
    ]
    lib.deflateInit2_.restype = ctypes.c_int
    lib.deflate.argtypes = [ctypes.c_void_p, ctypes.c_int]
    lib.deflate.restype = ctypes.c_int
    lib.deflateEnd.argtypes = [ctypes.c_void_p]
    lib.deflateEnd.restype = ctypes.c_int


def _dll_candidates():
    # unikalna nazwa modułu na Windows; na POSIX dodatkowo systemowe libz.so.1 / libz.dylib
    names = ("chd_zlib1.dll",) if sys.platform == "win32" else ("libchd_zlib.so.1", "libz.so.1")
    dirs = []
    if getattr(sys, "_MEIPASS", None):
        dirs.append(Path(sys._MEIPASS))
    if getattr(sys, "frozen", False):
        dirs.append(Path(sys.executable).parent)
    dirs.append(Path(__file__).resolve().parent.parent / "bin")
    for d in dirs:
        for n in names:
            yield str(d / n)
    if sys.platform != "win32":
        found = ctypes.util.find_library("z")
        if found:
            yield found
        for fallback in ("libz.so.1", "libz.dylib"):
            yield fallback


def classic_zlib():
    """Klasyczny zlib (ctypes, thread-safe) albo None, gdy niedostępny."""
    global _ZLIB
    if _ZLIB is None:
        with _ZLIB_LOCK:
            if _ZLIB is None:
                loaded = False
                for c in _dll_candidates():
                    if ("/" in c or "\\" in c) and not Path(c).is_file():
                        continue
                    try:
                        lib = ctypes.CDLL(c)
                        _configure_zlib_signatures(lib)
                        ver = lib.zlibVersion() or b""
                        if b"ng" in ver.lower():
                            continue
                        loaded = lib
                        break
                    except OSError:
                        continue
                _ZLIB = loaded
    return _ZLIB or None


def classic_zlib_version() -> str:
    lib = classic_zlib()
    return lib.zlibVersion().decode() if lib else ""


class _ClassicDeflater:
    """Odpowiednik `zlib.compressobj(9, DEFLATED, -15, 8)` na klasycznym zlib."""

    _OUT = 1 << 20

    def __init__(self, lib):
        self._lib = lib
        self._s = _ZStream()
        r = lib.deflateInit2_(ctypes.byref(self._s), 9, 8, -15, 8, 0,
                              lib.zlibVersion(), ctypes.sizeof(self._s))
        if r != 0:
            raise OSError(f"deflateInit2 = {r}")
        self._out = ctypes.create_string_buffer(self._OUT)
        self._closed = False

    def _run(self, data: bytes, flush: int) -> bytes:
        s = self._s
        inb = ctypes.create_string_buffer(data, len(data)) if data else None
        s.next_in = ctypes.cast(inb, ctypes.c_void_p) if inb else None
        s.avail_in = len(data)
        res = bytearray()
        while True:
            s.next_out = ctypes.cast(self._out, ctypes.c_void_p)
            s.avail_out = self._OUT
            r = self._lib.deflate(ctypes.byref(s), flush)
            if r not in (0, 1, -5):          # Z_OK, Z_STREAM_END, Z_BUF_ERROR
                raise OSError(f"deflate = {r}")
            res += self._out.raw[:self._OUT - s.avail_out]
            if flush == 4:
                if r == 1:
                    break
            elif s.avail_in == 0 and s.avail_out != 0:
                break
        return bytes(res)

    def compress(self, data: bytes) -> bytes:
        return self._run(data, 0) if data else b""

    def close(self) -> None:
        if not getattr(self, "_closed", True):
            self._closed = True
            self._lib.deflateEnd(ctypes.byref(self._s))

    def flush(self) -> bytes:
        try:
            return self._run(b"", 4)
        finally:
            self.close()

    def __del__(self) -> None:
        try:
            self.close()
        except Exception as _exc:
            log_suppressed('core.torrentzip._ClassicDeflater.__del__', _exc)


def _deflater():
    lib = classic_zlib()
    if lib is not None:
        return _ClassicDeflater(lib)
    # awaryjnie: poprawny TorrentZip, ale bajty mogą różnić się od RomVaulta
    return zlib.compressobj(9, zlib.DEFLATED, -15, 8, zlib.Z_DEFAULT_STRATEGY)


def tz_sort_key(name: str) -> Tuple[str, str]:
    """Kolejność TrrntZip: małe litery, potem dokładna nazwa."""
    return (name.lower(), name)


def _name_bytes(name: str) -> Tuple[bytes, int]:
    try:
        return name.encode("ascii"), 0
    except UnicodeEncodeError:
        return name.encode("utf-8"), _FLAG_UTF8


# bufor budowy TorrentZipa: do tylu bajtów w RAM, większe — lokalny plik
# tymczasowy (nie NAS)
_SPOOL_RAM = 64 * 1024 * 1024


def _sorted_items(entries) -> list:
    return sorted(((str(e[0]).replace("\\", "/"), e[1],
                   e[2] if len(e) > 2 else 0) for e in entries),
                  key=lambda x: tz_sort_key(x[0]))


def _tz_spool(entries, on_progress: Optional[ProgCB], label: str):
    """TorrentZip zbudowany LOKALNIE (RAM / lokalny plik tymczasowy), kursor
    na początku. Budowa uzupełnia nagłówki przez `seek` po każdym członku —
    na NAS każdy taki skok to osobna runda SMB (0.7.06)."""
    import tempfile
    buf = tempfile.SpooledTemporaryFile(max_size=_SPOOL_RAM)
    try:
        _write_tz(buf, _sorted_items(entries), on_progress, label)
    except BaseException:
        buf.close()
        raise
    buf.seek(0)
    return buf


def _copy_out(buf, out_path) -> tuple:
    """Gotowy bufor → plik jednym ciągłym zapisem. Zwraca (crc32, md5, sha1)
    zapisanych bajtów (format `hash_file`) — liczone z lokalnej kopii, bez
    ponownego czytania pliku docelowego."""
    import hashlib
    buf.seek(0)
    crc = 0
    md5 = hashlib.md5()
    sha1 = hashlib.sha1()
    with open(out_path, "wb") as f:
        while True:
            b = buf.read(_CHUNK)
            if not b:
                break
            crc = zlib.crc32(b, crc)
            md5.update(b)
            sha1.update(b)
            f.write(b)
    return f"{crc & 0xFFFFFFFF:08x}", md5.hexdigest(), sha1.hexdigest()


class _HashingReader:
    """Strumień członka źródła liczący SHA-1 tego, co przeczytano (do
    weryfikacji wyniku bez osobnego przebiegu po źródle)."""

    def __init__(self, f, h):
        self._f = f
        self._h = h

    def read(self, n=-1):
        b = self._f.read(n)
        self._h.update(b)
        return b

    def __enter__(self):
        return self

    def __exit__(self, *a):
        self._f.close()
        return False


def write_torrentzip(out_path, entries: Iterable[Tuple[str, object]], *,
                     on_progress: Optional[ProgCB] = None,
                     label: str = "") -> int:
    """Zapisuje TorrentZip do `out_path` (plik tymczasowy — wywołujący robi
    atomową podmianę) albo do podanego obiektu pliku (np. BytesIO). `entries`:
    (nazwa, bajty | funkcja→strumień). Zwraca rozmiar. Dane są kompresowane
    STRUMIENIOWO (członki po setki MB); do pliku trafiają jednym zapisem."""
    if hasattr(out_path, "write"):
        return _write_tz(out_path, _sorted_items(entries), on_progress,
                         label or "")
    with _tz_spool(entries, on_progress,
                   label or Path(str(out_path)).name) as buf:
        size = buf.seek(0, os.SEEK_END)
        _copy_out(buf, out_path)
    return size


def _write_tz(f, items: list, on_progress: Optional[ProgCB],
              label: str) -> int:
    """Zapis TorrentZipa do otwartego pliku `f` (z możliwością `seek`) od
    bieżącej pozycji; przesunięcia w archiwum liczone względem niej."""
    central = bytearray()
    total_items = len(items)
    base = f.tell()
    for idx, (name, src, known) in enumerate(items, 1):
        nb, uflag = _name_bytes(name)
        flags = _FLAG_MAX | uflag
        offset = f.tell() - base
        # nagłówek lokalny z zerami — uzupełniany po kompresji (seek)
        f.write(b"\0" * (30 + len(nb)))
        comp = _deflater()
        crc = 0
        usize = 0
        csize = 0
        lab = f"{label}: {name} ({idx}/{total_items})"
        try:
            if isinstance(src, (bytes, bytearray, memoryview)):
                data = bytes(src)
                crc = zlib.crc32(data)
                usize = len(data)
                out = comp.compress(data) + comp.flush()
                f.write(out)
                csize = len(out)
                if on_progress:
                    on_progress(usize, usize, lab)
            else:
                with src() as fin:
                    while True:
                        buf = fin.read(_CHUNK)
                        if not buf:
                            break
                        crc = zlib.crc32(buf, crc)
                        usize += len(buf)
                        out = comp.compress(buf)
                        if out:
                            f.write(out)
                            csize += len(out)
                        if on_progress:
                            on_progress(usize, known or 0, lab)
                out = comp.flush()
                f.write(out)
                csize += len(out)
        finally:
            if hasattr(comp, "close"):
                comp.close()
        crc &= 0xFFFFFFFF
        end = f.tell()
        zip64 = (usize >= _ZIP64_LIMIT or csize >= _ZIP64_LIMIT
                 or offset >= _ZIP64_LIMIT)
        if zip64:
            raise ValueError(f"TorrentZip: członek >4 GB nieobsługiwany ({name})")
        f.seek(base + offset)
        f.write(struct.pack("<IHHHHHIIIHH", 0x04034B50, 20, flags, 8,
                            TZ_TIME, TZ_DATE, crc, csize, usize, len(nb), 0))
        f.write(nb)
        f.seek(end)
        central += struct.pack("<IHHHHHHIIIHHHHHII", 0x02014B50, 0, 20,
                               flags, 8, TZ_TIME, TZ_DATE, crc, csize,
                               usize, len(nb), 0, 0, 0, 0, 0, offset)
        central += nb
    cd_offset = f.tell() - base
    if cd_offset >= _ZIP64_LIMIT or total_items > 0xFFFF:
        raise ValueError("TorrentZip: archiwum >4 GB / >65535 plików")
    f.write(central)
    comment = COMMENT_PREFIX + f"{zlib.crc32(bytes(central)) & 0xFFFFFFFF:08X}".encode("ascii")
    f.write(struct.pack("<IHHHHIIH", 0x06054B50, 0, 0, total_items,
                        total_items, len(central), cd_offset, len(comment)))
    f.write(comment)
    return f.tell() - base


def _tz_status_of(f) -> int:
    """Status TorrentZip z otwartego pliku (z `seek`); patrz torrentzip_status."""
    f.seek(0, os.SEEK_END)
    size = f.tell()
    back = min(size, 22 + 0xFFFF)
    f.seek(size - back)
    tail = f.read(back)
    i = tail.rfind(b"PK\x05\x06")
    if i < 0:
        return -1
    (_sig, _d, _dc, _n1, _n2, cd_size, cd_off,
     clen) = struct.unpack("<IHHHHIIH", tail[i:i + 22])
    comment = tail[i + 22:i + 22 + clen]
    if not comment.startswith(COMMENT_PREFIX) or len(comment) != 22:
        return 0
    f.seek(cd_off)
    cd = f.read(cd_size)
    want = f"{zlib.crc32(cd) & 0xFFFFFFFF:08X}".encode("ascii")
    return 1 if comment[len(COMMENT_PREFIX):] == want else 0


def torrentzip_status(path) -> int:
    """1 = poprawny TorrentZip (komentarz + CRC katalogu centralnego zgodne),
    0 = inny zip, -1 = nie da się odczytać. Czyta tylko końcówkę pliku."""
    try:
        with open(path, "rb") as f:
            return _tz_status_of(f)
    except (OSError, struct.error):
        return -1


def torrentzip_status_bytes(data: bytes) -> int:
    """Jak `torrentzip_status`, dla zipa już wczytanego do pamięci."""
    import io
    try:
        return _tz_status_of(io.BytesIO(data))
    except struct.error:
        return -1


def _verify_tz(f, verify_sha1: Optional[dict]) -> None:
    import zipfile
    f.seek(0)
    with zipfile.ZipFile(f) as zchk:
        bad = zchk.testzip()
        if bad is not None:
            raise ValueError(f"TorrentZip: błąd CRC członka {bad}")
        if verify_sha1:
            import hashlib
            for n, want in verify_sha1.items():
                h = hashlib.sha1()
                with zchk.open(n) as fh:
                    for b in iter(lambda: fh.read(_CHUNK), b""):
                        h.update(b)
                if h.hexdigest() != want.lower():
                    raise ValueError(f"TorrentZip: SHA-1 {n} nie zgadza się")


def repack_to_torrentzip(src_zip, out_path, *, on_progress: Optional[ProgCB] = None,
                         verify_sha1: Optional[dict] = None,
                         verify_read: bool = False,
                         label: str = "") -> Optional[tuple]:
    """Przepakowuje istniejący zip (dowolna metoda, także zstd/RVZSTD) do
    TorrentZip pod `out_path` (ścieżka albo obiekt pliku, np. BytesIO).
    Treść członków bez zmian; `verify_sha1` {nazwa: sha1} — kontrola PRZED
    zapisem do pliku docelowego (na lokalnej kopii, nie ponownym odczytem
    z NAS). `verify_read` — SHA-1 członków liczone w TYM SAMYM odczycie co
    kompresja (zamiast osobnego przebiegu po źródle; CRC członka sprawdza
    zipfile przy odczycie). Zwraca (crc32, md5, sha1) pliku dla ścieżki."""
    import hashlib
    import zipfile
    with zipfile.ZipFile(src_zip) as zin:
        infos = [i for i in zin.infolist() if not i.is_dir()]
        read_h: dict = {}

        def _opener(n):
            if not verify_read:
                return lambda: zin.open(n)
            h = read_h.setdefault(n, hashlib.sha1())
            return lambda: _HashingReader(zin.open(n), h)
        entries = [(i.filename, _opener(i.filename), i.file_size)
                   for i in infos]
        lab = label or (Path(str(src_zip)).name if isinstance(src_zip, (str, Path))
                        else "zip")

        def _want() -> Optional[dict]:
            # sumy z odczytu znane dopiero PO kompresji (ten sam przebieg)
            if verify_read and verify_sha1 is None:
                return {n: h.hexdigest() for n, h in read_h.items()}
            return verify_sha1
        if hasattr(out_path, "write"):
            start = out_path.tell()
            _write_tz(out_path, _sorted_items(entries), on_progress, lab)
            out_path.seek(start)
            import io
            _verify_tz(io.BytesIO(out_path.read()), _want())
            return None
        with _tz_spool(entries, on_progress, lab) as buf:
            _verify_tz(buf, _want())
            return _copy_out(buf, out_path)
