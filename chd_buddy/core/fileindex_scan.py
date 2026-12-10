"""Funkcje skanowania, hashowania i odczytu archiwów wydzielone z `fileindex.py`.

Wszystkie symbole są re-eksportowane w `fileindex.py` dla zachowania pełnej
kompatybilności wstecznej API.
"""
from __future__ import annotations
from .diag import log_suppressed

import hashlib
import os
import stat as stat_mod
import zlib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterator, Optional

from . import netguard
from .fileops import unlink_rw

ARCHIVE_EXTS = {"zip", "7z"}
_HASH_CHUNK = 4 * 1024 * 1024

def count_files(root: Path, cancel=None, skip_dirs: Optional[set] = None) -> int:
    """Szybko liczy pliki pod `root` (sam scandir, bez stat/hashowania) — daje
    MIANOWNIK do paska „plik X z Y". Pomija artefakty tymczasowe i NIE wchodzi
    w dowiązane katalogi (jak `_walk`).

    `skip_dirs` — normcase-owe ścieżki poddrzew liczonych OSOBNO (nie schodzimy
    w nie), by mianownik zgadzał się z faktycznym zakresem skanu (ten sam wyjątek
    co w `scan`), inaczej pasek nie dobija do 100%."""
    n = 0
    stack = [Path(root)]
    while stack:
        if cancel is not None and cancel.is_set():
            break
        d = stack.pop()
        try:
            it = os.scandir(d)
        except OSError:
            continue
        with it:
            for e in it:
                try:
                    is_dir = e.is_dir(follow_symlinks=False)
                except OSError:
                    continue
                if _is_temp_artifact(e.name, is_dir):
                    continue
                if is_dir:
                    try:
                        if is_reparse_stat(e.stat(follow_symlinks=False)):
                            continue          # link do katalogu — nie wchodzimy
                    except OSError:
                        continue
                    if skip_dirs and os.path.normcase(e.path) in skip_dirs:
                        continue              # liczone osobno (Faza 1)
                    stack.append(Path(e.path))
                else:
                    n += 1
    return n


class HashAborted(Exception):
    """Hashowanie przerwane przez użytkownika (cancel) w trakcie czytania."""


def hash_file(path: Path, on_progress=None, cancel=None) -> tuple[str, str, str]:
    """Liczy (crc32, md5, sha1) w jednym przebiegu po pliku.

    on_progress(done_bytes, total_bytes) — wołane co porcję, żeby GUI pokazało
    postęp BAJTOWY w obrębie jednego wielkiego pliku (CHD/ISO/RVZ po kilka GB,
    gdzie samo liczenie sum trwa minuty).

    cancel — threading.Event: sprawdzany co blok; ustawiony → HashAborted (żeby
    „Przerwij" reagował także W ŚRODKU wielkiego pliku, nie dopiero po nim)."""
    crc = 0
    md5 = hashlib.md5()
    sha1 = hashlib.sha1()
    try:
        total = os.path.getsize(path)
    except OSError:
        total = 0
    done = 0
    with open(path, "rb") as fh:
        while True:
            if cancel is not None and cancel.is_set():
                raise HashAborted()
            chunk = fh.read(_HASH_CHUNK)
            if not chunk:
                break
            crc = zlib.crc32(chunk, crc)
            md5.update(chunk)
            sha1.update(chunk)
            if on_progress is not None:
                done += len(chunk)
                on_progress(done, total)
    return f"{crc & 0xFFFFFFFF:08x}", md5.hexdigest(), sha1.hexdigest()


def unlink_tracked(path, index=None) -> bool:
    """Kasuje plik i jego wpis w indeksie. True = skasowany TERAZ; False =
    pliku już nie było (skasował go wcześniej ten przebieg — np. rodzic po
    konwersji, zanim dziecko z tym samym źródłem do niego doszło): to nie
    błąd, wpis indeksu i tak znika (0.7.07). Inne błędy (blokada, prawa)
    lecą dalej."""
    try:
        unlink_rw(path)
        gone_now = True
    except FileNotFoundError:
        gone_now = False
    if index is not None:
        try:
            index.remove_path(path)
        except Exception as _exc:
            log_suppressed('core.fileindex_scan.unlink_tracked', _exc)
    return gone_now


def _prefix_bounds(prefix: str) -> tuple:
    """(od, do) dla „ścieżka zaczyna się od `prefix`" jako ZAKRES na indeksie
    ścieżki: `path >= od AND path < do` (0.7.06). Ta sama semantyka co
    `substr(path, 1, len) = prefix` (porównanie bajtowe, z rozróżnieniem
    wielkości liter), ale bez przeglądania całej tabeli."""
    return prefix, prefix[:-1] + chr(ord(prefix[-1]) + 1)


def is_reparse_stat(st: os.stat_result) -> bool:
    """Czy wpis to reparse point (symlink/junction) — po lstat."""
    if stat_mod.S_ISLNK(st.st_mode):
        return True
    attrs = getattr(st, "st_file_attributes", 0)
    reparse = getattr(stat_mod, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)
    return bool(attrs & reparse)


# Artefakty robocze kombajnu — NIGDY nie indeksowane (żywe pliki tymczasowe
# naprawy/ekstrakcji/dedupu nie mogą stać się kandydatami dopasowania).
_TEMP_DIR_PREFIXES = ("chdbuddy_", "chddeep_", "chd_buddy_", ".rh_upload_")
_TEMP_FILE_MARKERS = (".rtcheck.", ".chdbuddy_extract_tmp",
                      ".chdbuddy_dedup_tmp", ".chd_tmp", ".json.tmp",
                      # przerwana wysyłka / podmiana symlinku na hardlink —
                      # resztki NIE mogą trafić do indeksu jako zwykłe pliki
                      ".chdbuddy_move_tmp", ".rh_hardlink_tmp",
                      ".chdbuddy_rebuild_tmp")


def _is_temp_artifact(name: str, is_dir: bool) -> bool:
    low = name.lower()
    if is_dir:
        return low.startswith(_TEMP_DIR_PREFIXES)
    return (low.startswith("chdbuddy_tmp_")
            or any(m in low for m in _TEMP_FILE_MARKERS))


def _list_dir(d: Path) -> list:
    """Jeden katalog: [(ścieżka, lstat, czy_katalog, czy_link)] bez plików
    tymczasowych kombajnu. Na Windows `DirEntry.stat(follow_symlinks=False)`
    bierze dane z listingu (bez dodatkowej rundy SMB). OSError z scandir leci
    wyżej (obsługa zaniku sieci w obchodzie)."""
    out = []
    with os.scandir(d) as it:
        entries = list(it)
    for e in entries:
        try:
            st = e.stat(follow_symlinks=False)
            is_dir = e.is_dir(follow_symlinks=False)
        except OSError:
            continue
        if _is_temp_artifact(e.name, is_dir):
            continue
        out.append((Path(e.path), st, is_dir, is_reparse_stat(st)))
    return out


def _walk(root: Path, skip_dirs: Optional[set] = None, cancel=None,
          workers: int = 1) -> Iterator[tuple[Path, os.stat_result, bool]]:
    """Rekurencyjny scandir; yielduje (ścieżka, lstat, czy_link).

    W linkowane katalogi NIE wchodzi (yielduje je jako linki) — inaczej
    zdeduplikowana kolekcja byłaby liczona wielokrotnie. Katalogi i pliki
    tymczasowe kombajnu są pomijane w całości.

    `skip_dirs` — zbiór ścieżek (normcase, absolutne) katalogów, w które NIE
    schodzimy (np. już przeskanowane w tej samej rundzie z innego korzenia).
    Sam pokrywający korzeń zostaje przeskanowany, tylko te podkatalogi pomijamy
    — bez utraty pokrycia reszty drzewa (ważne: pominięte pliki NIE są liczone
    jako widziane, więc nie stają się „duchami").

    `workers` > 1 — katalogi listowane RÓWNOLEGLE (NAS: każdy scandir to
    runda sieciowa ~33 ms przez Tailscale; tysiące katalogów gier bin/cue
    szeregowo = minuty samego czekania). Kolejność plików wtedy dowolna.
    """
    def _dispatch(listing, push):
        for path, st, is_dir, link in listing:
            if is_dir:
                if link:
                    yield path, st, True
                elif skip_dirs and os.path.normcase(str(path)) in skip_dirs:
                    continue                   # już przeskanowany osobno
                else:
                    push(path)
            else:
                yield path, st, link

    def _net_retry(d, err) -> Optional[bool]:
        """NAS zniknął (uśpienie laptopa, restart routera)? — czekaj i
        przeczytaj katalog PONOWNIE; pominięcie oznaczyłoby całe drzewo jako
        „brakujące". True = ponów, False = koniec obchodu (przerwane czekanie
        — skan zauważy przerwanie i niczego nie oznaczy jako brak), None =
        zwykły błąd katalogu (pomiń)."""
        if netguard.is_net_error(err) or not netguard.alive(d):
            return bool(netguard.wait_until_back([d], cancel=cancel))
        return None

    if workers <= 1:
        stack = [root]
        while stack:
            d = stack.pop()
            try:
                listing = _list_dir(d)
            except OSError as err:
                r = _net_retry(d, err)
                if r:
                    stack.append(d)
                elif r is False:
                    return
                continue
            yield from _dispatch(listing, stack.append)
        return

    from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
    ex = ThreadPoolExecutor(max_workers=workers)
    pending: dict = {}

    def push(d):
        pending[ex.submit(_list_dir, d)] = d

    try:
        push(root)
        while pending:
            if cancel is not None and cancel.is_set():
                return
            done, _ = wait(list(pending), timeout=0.5,
                           return_when=FIRST_COMPLETED)
            for fut in done:
                d = pending.pop(fut)
                try:
                    listing = fut.result()
                except OSError as err:
                    r = _net_retry(d, err)
                    if r:
                        push(d)
                    elif r is False:
                        return
                    continue
                yield from _dispatch(listing, push)
    finally:
        ex.shutdown(wait=False, cancel_futures=True)


@dataclass
class ScanStats:
    seen: int = 0          # wszystkie napotkane wpisy (pliki + linki)
    hashed: int = 0        # policzone od nowa
    unchanged: int = 0     # zgodny (rozmiar, mtime) => sumy z bazy
    links: int = 0         # zarejestrowane symlinki/junctions
    filtered: int = 0      # pominięte filtrem rozszerzeń
    missing: int = 0       # oznaczone jako nieobecne pod korzeniem
    errors: int = 0        # błędy odczytu
    bytes_hashed: int = 0
    adopted: int = 0       # przeniesione pliki przejęte z bazy (bez czytania)
    oversize_moved: int = 0   # obce (za duże) przeniesione do ToSort (rename)
    cancelled: bool = False   # przerwany przez użytkownika (postęp zapisany)

    def summary(self) -> str:
        if self.cancelled:
            return (f"PRZERWANY — plików {self.seen}, policzono {self.hashed} "
                    f"({self.bytes_hashed / 2**30:.2f} GiB), zapisane")
        return (f"plików {self.seen}, policzono {self.hashed} "
                f"({self.bytes_hashed / 2**30:.2f} GiB), bez zmian {self.unchanged}, "
                f"przejęte po przenosinach {self.adopted}, "
                f"obce→ToSort {self.oversize_moved}, "
                f"linki {self.links}, brakujące {self.missing}, błędy {self.errors}")


@dataclass
class DupGroup:
    sha1: str
    size: int
    paths: list[str] = field(default_factory=list)
