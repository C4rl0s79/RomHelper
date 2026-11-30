"""Niskopoziomowe konwertery formatów (ZIP, TorrentZip, CHD, RVZ) oraz wykrywanie formatu.

Wydzielone z `convert.py` z pełnym re-eksportem symboli dla kompatybilności API.
"""
from __future__ import annotations
from .diag import log_suppressed

import os
import re
import subprocess
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Optional, Sequence

from .fileops import replace_rw, unlink_rw
from .fileindex import hash_file

LogCB = Callable[[str], None]

CART_EXTS = {"nes", "sfc", "smc", "gb", "gbc", "gba", "n64", "z64", "v64",
             "md", "gen", "sms", "gg", "nds", "3ds", "cia", "pce", "a26",
             "a78", "lnx", "ws", "wsc", "col", "int", "vec", "rom", "bin"}
DISC_EXTS = {"iso", "cue", "gdi", "bin", "img", "chd"}


@dataclass
class ConvertResult:
    ok: bool
    dst: Optional[Path] = None
    message: str = ""
    # (crc32, md5, sha1) pliku wynikowego, gdy policzone bez ponownego odczytu
    # (przepakowanie w RAM, 0.7.06) — wołający nie czyta pliku z NAS jeszcze raz
    sums: Optional[tuple] = None
    tz: int = -1                       # status TorrentZip wyniku (1/0, -1 = nie wiem)


# --- wykrywanie narzędzi ------------------------------------------------------

def detect_dolphintool(emu_root: Path) -> Optional[Path]:
    """Znajduje DolphinTool.exe (konwersja RVZ) w katalogu emulatorów."""
    for cand in (emu_root / "Dolphin" / "DolphinTool.exe",):
        if cand.is_file():
            return cand
    hits = sorted(emu_root.rglob("DolphinTool.exe"))
    return hits[0] if hits else None


# --- ZIP ----------------------------------------------------------------------

def _zip_compression(method: str):
    """(stała kompresji ZIP, czy metoda dostępna). „zstd" wymaga Pythona 3.14+
    (zipfile.ZIP_ZSTANDARD); gdy niedostępny → fallback DEFLATE."""
    if str(method).lower() == "zstd":
        zst = getattr(zipfile, "ZIP_ZSTANDARD", None)
        if zst is not None:
            return zst, True
        return zipfile.ZIP_DEFLATED, False    # brak wsparcia → deflate
    return zipfile.ZIP_DEFLATED, True


def pack_zip(files: Sequence[Path], dst_zip: Path, *,
             arcnames: Optional[Sequence[str]] = None,
             level: int = 6, method: str = "deflate",
             empty_entries: Sequence[str] = (),
             log: LogCB = lambda m: None) -> ConvertResult:
    """Pakuje pliki do ZIP i WERYFIKUJE (SHA-1 członków po odczycie).
    `level` — poziom 0–9 (0=store, 6=domyślny, 9=maks). `method` — „deflate"
    (zgodne wszędzie) albo „zstd" (mniejszy, ale słabo wspierany).
    `empty_entries` — nazwy ROM-ów o rozmiarze 0 (puste znaczniki, np. `.msu`
    MSU-1): zapisywane jako PUSTE wpisy, żeby archiwum było KOMPLETNE wg DAT-u
    (bez tego zip ma o jeden plik za mało → gra nigdy nie „kompletna" → naprawa
    wypakowuje/pakuje w kółko)."""
    arcnames = list(arcnames) if arcnames else [f.name for f in files]
    tmp = dst_zip.with_name(dst_zip.name + ".chdbuddy_tmp.zip")
    expected: dict[str, str] = {}
    empty_sha = "da39a3ee5e6b4b0d3255bfef95601890afd80709"   # sha1(b"")
    lvl = max(0, min(int(level), 9))
    comp, ok = _zip_compression(method)
    if not ok:
        log("  UWAGA: ZSTD niedostępny w tym Pythonie — pakuję DEFLATE.")
    try:
        if comp == zipfile.ZIP_DEFLATED:
            # TorrentZip (0.6.95): bitowo powtarzalny, jak RomVault
            from .torrentzip import write_torrentzip
            entries = []
            for f, arc in zip(files, arcnames):
                _, _, sha1 = hash_file(f)
                expected[arc] = sha1
                entries.append((arc, (lambda f=f: open(f, "rb"))))
            for name in empty_entries:
                expected[name] = empty_sha
                entries.append((name, b""))     # pusty znacznik (size=0)
            write_torrentzip(tmp, entries)
        else:
            with zipfile.ZipFile(tmp, "w", comp,
                                 compresslevel=lvl) as z:
                for f, arc in zip(files, arcnames):
                    _, _, sha1 = hash_file(f)
                    expected[arc] = sha1
                    z.write(f, arc)
                for name in empty_entries:
                    expected[name] = empty_sha
                    z.writestr(name, b"")       # pusty znacznik (size=0)
    except (OSError, ValueError) as e:
        tmp.unlink(missing_ok=True)
        return ConvertResult(False, message=f"pakowanie ZIP: {e}")
    # weryfikacja
    import hashlib
    try:
        with zipfile.ZipFile(tmp) as z:
            for arc, want in expected.items():
                got = hashlib.sha1(z.read(arc)).hexdigest()
                if got != want:
                    tmp.unlink(missing_ok=True)
                    return ConvertResult(False,
                        message=f"ZIP weryfikacja: {arc} sha1 nie zgadza się")
    except (OSError, zipfile.BadZipFile) as e:
        tmp.unlink(missing_ok=True)
        return ConvertResult(False, message=f"ZIP weryfikacja: {e}")
    replace_rw(tmp, dst_zip)
    _n = len(files) + len(list(empty_entries))
    log(f"  ZIP OK: {dst_zip.name} ({_n} plików, zweryfikowane)")
    return ConvertResult(True, dst=dst_zip)


_ZIP_METHOD_NAMES = {0: "STORE", 8: "DEFLATE", 12: "BZIP2", 14: "LZMA",
                     93: "ZSTD", 99: "AES"}


def _zip_acceptable_methods(method: str):
    """Zbiór metod kompresji AKCEPTOWANYCH dla danego wyboru użytkownika, albo
    None gdy metoda niedostępna w tym Pythonie (zstd < 3.14).

    - "deflate": STORE(0)+DEFLATE(8) — czytelne w KAŻDYM narzędziu.
    - "zstd": tylko ZSTD(93) — user świadomie wybrał mniejszy, mniej zgodny."""
    if str(method).lower() == "zstd":
        zst = getattr(__import__("zipfile"), "ZIP_ZSTANDARD", None)
        return None if zst is None else {zst}
    return {0, 8}


def zip_incompatible_methods(zip_path: Path) -> set:
    """Zbiór metod kompresji w ZIP-ie poza STORE/DEFLATE (niezgodne z emu/
    scraperami). Pusty = czytelny wszędzie. Błąd odczytu → {-1}."""
    import zipfile
    try:
        with zipfile.ZipFile(zip_path) as z:
            return {i.compress_type for i in z.infolist()
                    if not i.is_dir()} - {0, 8}
    except (OSError, zipfile.BadZipFile):
        return {-1}


def zip_needs_repack(zip_path: Path, method: str) -> bool:
    """Czy ZIP UŻYWA innej metody niż wybrana (`method`) → wymaga przepakowania.
    Gdy wybrana metoda niedostępna w tym Pythonie → False (nie ruszamy)."""
    import zipfile
    acc = _zip_acceptable_methods(method)
    if acc is None:
        return False
    try:
        with zipfile.ZipFile(zip_path) as z:
            used = {i.compress_type for i in z.infolist() if not i.is_dir()}
    except (OSError, zipfile.BadZipFile):
        return False
    return bool(used - acc)


# zip do tej wielkości przepakowywany w całości w pamięci (0.7.06)
RAM_REPACK_MAX = 256 * 1024 * 1024


def _data_sums(data: bytes) -> tuple:
    """(crc32, md5, sha1) bajtów — w formacie `hash_file`."""
    import hashlib
    import zlib
    return (f"{zlib.crc32(data) & 0xFFFFFFFF:08x}",
            hashlib.md5(data).hexdigest(), hashlib.sha1(data).hexdigest())


def _repack_tz_in_ram(zip_path: Path, acc: set, *, log: LogCB,
                      on_progress=None) -> Optional[ConvertResult]:
    """Przepakowanie do TorrentZip z JEDNYM odczytem i JEDNYM zapisem na
    dysku (NAS: każda operacja na pliku to rundy SMB, ~0,3–0,5 s przez
    Tailscale; dawniej ~15 na zip). Metoda, status TZ, sumy członków,
    przepakowanie, weryfikacja i sumy NOWEGO pliku — w pamięci. Podmiana
    atomowa (tmp → replace). None = plik większy niż RAM_REPACK_MAX."""
    import hashlib
    import io
    import tempfile as _tf
    from .torrentzip import repack_to_torrentzip, torrentzip_status_bytes
    try:
        with open(zip_path, "rb") as f:
            if os.fstat(f.fileno()).st_size > RAM_REPACK_MAX:
                return None
            data = f.read()
    except OSError as e:
        return ConvertResult(False, message=f"repack ZIP {zip_path.name}: {e}")
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as zin:
            infos = [i for i in zin.infolist() if not i.is_dir()]
            if (not ({i.compress_type for i in infos} - acc)
                    and torrentzip_status_bytes(data) == 1):
                # już w tej postaci
                return ConvertResult(True, dst=zip_path, sums=_data_sums(data),
                                     tz=1)
            want = {}
            for k, i in enumerate(infos, 1):
                if on_progress is not None:
                    on_progress(k, len(infos), f"sumy {zip_path.name}: "
                                f"{i.filename} ({k}/{len(infos)})")
                want[i.filename] = hashlib.sha1(zin.read(i.filename)).hexdigest()
        out = io.BytesIO()
        repack_to_torrentzip(
            io.BytesIO(data), out, verify_sha1=want, label=zip_path.name,
            on_progress=(None if on_progress is None else
                         (lambda d, t, lab: on_progress(d, t, f"przepakowuję {lab}"))))
        new = out.getvalue()
    except (zipfile.BadZipFile, ValueError, OSError) as e:
        return ConvertResult(False, message=f"repack ZIP {zip_path.name}: {e}")
    # UNIKALNY plik tymczasowy (mkstemp = O_EXCL, patrz niżej) — zapis do jego
    # deskryptora, bez ponownego otwierania
    try:
        fd, tmp = _tf.mkstemp(prefix=zip_path.stem + ".",
                              suffix=".chdbuddy_repack.zip",
                              dir=str(zip_path.parent))
    except OSError as e:
        return ConvertResult(False, message=f"repack ZIP {zip_path.name}: {e}")
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(new)
        replace_rw(tmp, zip_path)
    except OSError as e:
        try:
            unlink_rw(tmp)
        except OSError as _exc:
            log_suppressed('core.convert_formats._repack_tz_in_ram', _exc)
        return ConvertResult(False, message=f"repack ZIP {zip_path.name}: {e}")
    log(f"  ZIP przepakowany → TorrentZip: {zip_path.name}")
    return ConvertResult(True, dst=zip_path, sums=_data_sums(new), tz=1)


def repack_zip(zip_path: Path, *, method: str = "deflate", level: int = 6,
               log: LogCB = lambda m: None,
               dry_run: bool = False, on_progress=None) -> ConvertResult:
    """Przepakowuje ZIP na WYBRANĄ metodę (deflate albo zstd), zachowując nazwy
    i ZAWARTOŚĆ członków (weryfikacja SHA-1 round-trip). No-op gdy już w tej
    metodzie. Podmiana atomowa (tmp → replace).
    on_progress(done, total, etykieta) — pasek szczegółowy per członek
    (opcjonalny): odczyty z NAS nie są „ciszą" dla strażnika."""
    import hashlib
    import zipfile
    acc = _zip_acceptable_methods(method)
    if acc is None:
        return ConvertResult(False,
            message="ZSTD niedostępny w tym Pythonie (potrzebny 3.14+)")
    _deflate = str(method).lower() != "zstd"
    if _deflate and not dry_run:
        r = _repack_tz_in_ram(Path(zip_path), acc, log=log,
                              on_progress=on_progress)
        if r is not None:
            return r                       # None = za duży na RAM → strumieniowo
    if not zip_needs_repack(zip_path, method):
        # deflate = TorrentZip (0.6.95): poprawna metoda, ale nie TorrentZip →
        # dalej do przepakowania
        from .torrentzip import torrentzip_status
        if not _deflate or torrentzip_status(zip_path) == 1:
            return ConvertResult(True, dst=zip_path)  # już w tej postaci
    comp, _ok = _zip_compression(method)              # docelowa stała kompresji
    target_name = "ZSTD" if str(method).lower() == "zstd" else "DEFLATE"
    if dry_run:
        log(f"  (podgląd) PRZEPAKUJ ZIP {zip_path.name} → "
            f"{'TorrentZip' if _deflate else target_name}")
        return ConvertResult(True, dst=zip_path)
    lvl = max(0, min(int(level), 9))
    # UNIKALNY, WYŁĄCZNIE utworzony plik tymczasowy (mkstemp = O_EXCL) obok
    # archiwum — nie przewidywalna nazwa. Przewidywalna `.chdbuddy_repack.zip`
    # mogłaby zostać podstawiona przez inny proces jako symlink, a ZipFile("w")
    # podążyłby za nim i nadpisał/zterował cel. mkstemp tworzy świeży, zwykły
    # plik pod losową nazwą → nie ma za czym podążać.
    import tempfile as _tf
    _fd, _tmp = _tf.mkstemp(prefix=zip_path.stem + ".", suffix=".chdbuddy_repack.zip",
                            dir=str(zip_path.parent))
    os.close(_fd)
    tmp = Path(_tmp)
    if _deflate:
        # TorrentZip (bitowo jak RomVault): klasyczny zlib, stała postać
        # JEDEN odczyt źródła (0.7.06): SHA-1 członków liczone przy kompresji,
        # weryfikacja i sumy pliku z lokalnej kopii — dawniej duży zip (MSU-1,
        # do 1,2 GB) szedł z NAS 3× (sumy, przepakowanie, sumy nowego pliku)
        from .torrentzip import repack_to_torrentzip
        try:
            sums = repack_to_torrentzip(
                zip_path, tmp, verify_read=True, label=zip_path.name,
                on_progress=(None if on_progress is None else
                             (lambda d, t, lab: on_progress(d, t, f"przepakowuję {lab}"))))
        except (OSError, zipfile.BadZipFile, ValueError) as e:
            tmp.unlink(missing_ok=True)
            return ConvertResult(False, message=f"repack ZIP {zip_path.name}: {e}")
        replace_rw(tmp, zip_path)
        log(f"  ZIP przepakowany → TorrentZip: {zip_path.name}")
        return ConvertResult(True, dst=zip_path, sums=sums, tz=1)
    try:
        def _step(stage: str, k: int, n: int, name: str) -> None:
            if on_progress is not None:
                on_progress(k, n, f"{stage} {zip_path.name}: {name} ({k}/{n})")
        with zipfile.ZipFile(zip_path) as zin:
            infos = [i for i in zin.infolist() if not i.is_dir()]
            n = len(infos)
            want = {}
            for k, i in enumerate(infos, 1):
                _step("sumy", k, n, i.filename)
                want[i.filename] = hashlib.sha1(zin.read(i.filename)).hexdigest()
            with zipfile.ZipFile(tmp, "w", comp, compresslevel=lvl) as zout:
                for k, i in enumerate(infos, 1):
                    _step("przepakowuję", k, n, i.filename)
                    zi = zipfile.ZipInfo(i.filename, date_time=i.date_time)
                    zi.compress_type = comp
                    zi.external_attr = i.external_attr
                    zout.writestr(zi, zin.read(i.filename))
        with zipfile.ZipFile(tmp) as zchk:
            for k, (name, wsha) in enumerate(want.items(), 1):
                _step("weryfikuję", k, len(want), name)
                if hashlib.sha1(zchk.read(name)).hexdigest() != wsha:
                    tmp.unlink(missing_ok=True)
                    return ConvertResult(False,
                        message=f"repack ZIP: {name} sha1 nie zgadza się")
            if zip_needs_repack(tmp, method):
                tmp.unlink(missing_ok=True)
                return ConvertResult(False, message="repack ZIP: nadal niezgodny")
    except (OSError, zipfile.BadZipFile) as e:
        tmp.unlink(missing_ok=True)
        return ConvertResult(False, message=f"repack ZIP {zip_path.name}: {e}")
    replace_rw(tmp, zip_path)
    log(f"  ZIP przepakowany → {target_name}: {zip_path.name}")
    return ConvertResult(True, dst=zip_path)


def repack_zip_to_deflate(zip_path: Path, *, level: int = 6,
                          log: LogCB = lambda m: None,
                          dry_run: bool = False) -> ConvertResult:
    """Wrapper: przepakuj na DEFLATE (zgodne wszędzie)."""
    return repack_zip(zip_path, method="deflate", level=level, log=log,
                      dry_run=dry_run)


# --- CHD (przez chdman) -------------------------------------------------------

def disc_to_chd(main_file: Path, dst_chd: Path, chdman, settings, *,
                log: LogCB = lambda m: None, on_progress=None) -> ConvertResult:
    """Konwertuje obraz płyty (cue/gdi/iso) do CHD z round-trip.

    Używa istniejącej logiki fixer.create_from_source (create + round-trip
    verify). `on_progress(pct, msg)` — postęp kompresji/weryfikacji (pasek
    szczegółowy). Zwraca ścieżkę CHD po udanej weryfikacji."""
    from . import fixer, presets
    from .models import MediaType
    ext = main_file.suffix.lower().lstrip(".")
    media = MediaType.DVD if ext == "iso" else MediaType.CD
    comp = presets.compression_for(settings.compression_preset, media)
    kw = {"on_progress": on_progress} if on_progress is not None else {}
    out = fixer.create_from_source(
        chdman, main_file, media, dst_chd.parent, settings,
        compression=comp, log=lambda m: log(f"  {m}"), delete_source=False,
        **kw)
    if not out.ok:
        return ConvertResult(False, message=out.message)
    made = dst_chd.parent / (main_file.stem + ".chd")
    if made != dst_chd and made.is_file():
        replace_rw(made, dst_chd)
    log(f"  CHD OK: {dst_chd.name} (round-trip zweryfikowany)")
    return ConvertResult(True, dst=dst_chd)


def disc_archive_to_chd(archive: Path, dst_chd: Path, chdman, settings, *,
                        scratch: Path, log: LogCB = lambda m: None,
                        on_progress=None) -> Optional[ConvertResult]:
    """Buduje CHD z ARCHIWUM płyty (zip/7z z cue/gdi + torami). Wypakowuje
    WSZYSTKICH członków z ich WEWNĘTRZNYMI nazwami (płasko po basename), żeby
    cue trafiał w tory, i robi createcd/createdvd na cue/gdi/iso. CHD wchłania
    layout — wewnętrzny cue NIE musi zgadzać się z DAT-em (liczy się ZAWARTOŚĆ,
    czyli game_profile). Zwraca ConvertResult albo None (brak cue/nieudane)."""
    import shutil as _sh
    import tempfile
    work = Path(tempfile.mkdtemp(prefix="chdbuddy_disc_", dir=str(scratch)))
    try:
        extracted: list = []
        try:
            if archive.suffix.lower() == ".7z":
                import py7zr
                with py7zr.SevenZipFile(archive) as zf:
                    zf.extractall(path=str(work))
                for p in work.rglob("*"):
                    if p.is_file() and p.parent != work:
                        tgt = work / p.name          # spłaszcz do korzenia
                        if not tgt.exists():
                            replace_rw(p, tgt)
                extracted = [p for p in work.iterdir() if p.is_file()]
            else:
                with zipfile.ZipFile(archive) as zf:
                    for i in zf.infolist():
                        if i.is_dir():
                            continue
                        out = work / i.filename.replace("\\", "/").rsplit("/", 1)[-1]    # płasko po nazwie (Windows+Linux)
                        with zf.open(i) as fh, open(out, "wb") as o:
                            _sh.copyfileobj(fh, o, 4 * 1024 * 1024)
                        extracted.append(out)
        except (OSError, zipfile.BadZipFile, Exception) as e:
            log(f"  nie wypakowano {archive.name}: {e}")
            return None
        main = None
        for ext in ("cue", "gdi", "toc", "iso"):
            main = next((p for p in extracted
                         if p.suffix.lower().lstrip(".") == ext), None)
            if main:
                break
        if main is None:
            log(f"  brak cue/gdi/iso w {archive.name} — nie zrobię CHD")
            return None
        log(f"  CHD z archiwum: {archive.name} (opis z {main.name})")
        import sys
        _cv = sys.modules.get("chd_buddy.core.convert")
        _fn = getattr(_cv, "disc_to_chd", disc_to_chd) if _cv is not None else disc_to_chd
        return _fn(main, dst_chd, chdman, settings, log=log,
                   on_progress=on_progress)
    finally:
        _sh.rmtree(work, ignore_errors=True)


# --- RVZ (przez DolphinTool) --------------------------------------------------

_RVZ_TAG = re.compile(r"zstd-(\d{1,2})-(\d{2,5})k", re.IGNORECASE)


def rvz_params(entry, settings) -> tuple:
    """(poziom zstd, blok KB, źródło) dla RVZ danego DAT-u: znacznik
    `[zstd-19-128k]` w nazwie DAT-u (DAT-y NKit RVZ mają sumy SAMYCH plików
    RVZ — inne parametry = inne bajty = niezgodność z DAT-em); bez znacznika —
    ustawienia programu."""
    texts = [getattr(entry, "name", "") or ""]
    dp = getattr(entry, "dat_path", None)
    if dp:
        texts.append(Path(str(dp)).name)
    for t in texts:
        m = _RVZ_TAG.search(t)
        if m:
            return (max(1, min(int(m.group(1)), 22)), int(m.group(2)), "DAT")
    return (int(getattr(settings, "rvz_level", 5) or 5),
            int(getattr(settings, "rvz_block_kb", 128) or 128), "ustawienia")


def iso_to_rvz(iso: Path, dst_rvz: Path, dolphintool: Path, *,
               level: int = 5, block_kb: int = 128,
               log: LogCB = lambda m: None) -> ConvertResult:
    """Konwertuje obraz GameCube/Wii (iso) do RVZ i weryfikuje (verify).
    `level` — zstd 1–22 (5=domyślny); `block_kb` — rozmiar bloku w KB."""
    tmp = dst_rvz.with_name(dst_rvz.name + ".chdbuddy_tmp.rvz")
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    lvl = str(max(1, min(int(level), 22)))
    block = str(max(32, int(block_kb)) * 1024)
    try:
        r = subprocess.run(
            [str(dolphintool), "convert", "-i", str(iso), "-o", str(tmp),
             "-f", "rvz", "-c", "zstd", "-l", lvl, "-b", block],
            capture_output=True, text=True, encoding="utf-8",
            errors="replace", creationflags=flags)
        if r.returncode != 0:
            tmp.unlink(missing_ok=True)
            return ConvertResult(False, message=f"DolphinTool convert: "
                                                f"{(r.stderr or '').strip()[:200]}")
        v = subprocess.run(
            [str(dolphintool), "verify", "-i", str(tmp), "-a", "sha1"],
            capture_output=True, text=True, encoding="utf-8",
            errors="replace", creationflags=flags)
        if v.returncode != 0:
            tmp.unlink(missing_ok=True)
            return ConvertResult(False, message="RVZ verify nieudany")
    except OSError as e:
        tmp.unlink(missing_ok=True)
        return ConvertResult(False, message=f"DolphinTool: {e}")
    replace_rw(tmp, dst_rvz)
    log(f"  RVZ OK: {dst_rvz.name} (DolphinTool verify)")
    return ConvertResult(True, dst=dst_rvz)


# --- plan konwersji per gra ---------------------------------------------------

def current_format(files: Sequence[Path]) -> str:
    """Zgaduje aktualny format zestawu plików gry."""
    exts = {f.suffix.lower().lstrip(".") for f in files}
    if len(files) == 1:
        only = next(iter(exts))
        if only in ("zip", "7z", "chd", "rvz"):
            return only
    if exts == {"m3u"} or "chd" in exts:
        return "chd"
    return "loose"
