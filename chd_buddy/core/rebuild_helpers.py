"""Funkcje pomocnicze i struktury danych dla `rebuilder.py`."""
from __future__ import annotations
from .diag import log_suppressed

import os
import re
from dataclasses import dataclass
from pathlib import Path

from . import netguard
from .matcher import RomStatus

def _retry_locked(fn, attempts: int = 4, delay: float = 0.4):
    """Ponawia operację plikową przy chwilowej blokadzie Windows.

    WinError 32 (plik używany przez inny proces — antywirus, indexer,
    równoległy chdman) i 5 (odmowa dostępu) bywają przejściowe; PyLinks
    miał tę samą lekcję przy zapisie .lnk. Inne błędy lecą od razu.
    """
    import time

    def _locked():
        for i in range(attempts):
            try:
                return fn()
            except OSError as e:
                if getattr(e, "winerror", None) not in (5, 32) or i == attempts - 1:
                    raise
                time.sleep(delay * (i + 1))
    # ZERWANY NAS (uśpienie laptopa, restart routera): czekaj, aż dysk wróci,
    # i ponów całość — zamiast błędu i pominiętej gry
    return netguard.call(_locked)


@dataclass
class RebuildStats:
    already_ok: int = 0
    moved: int = 0
    renamed: int = 0
    linked: int = 0
    copied: int = 0
    unpacked: int = 0
    tosorted: int = 0
    deduped: int = 0
    tosort_deleted: int = 0
    substituted: int = 0
    created: int = 0            # puste pliki-znaczniki (size=0, np. .msu)
    repacked: int = 0          # ZIP-y przepakowane na DEFLATE (normalizacja)
    conflicts: int = 0
    skipped: int = 0
    links_skipped: int = 0      # symlink niemożliwy => NIC nie tworzymy
    incomplete: int = 0
    bad_container: int = 0      # złe kontenery CHD (naprawia je krok CD→DVD)
    errors: int = 0
    cancelled: bool = False     # przerwane przez użytkownika
    reports: object = None      # podgląd: raporty = aktualny stan (odśwież GUI)

    def summary(self) -> str:
        extra = f", puste pliki {self.created}" if self.created else ""
        if self.repacked:
            extra += f", ZIP→deflate {self.repacked}"
        if self.bad_container:
            extra += f", zły kontener→przebudowa {self.bad_container}"
        return (f"na miejscu {self.already_ok}, przeniesiono {self.moved}, "
                f"zmieniono nazwę {self.renamed}, symlinki {self.linked}, "
                f"skopiowano {self.copied}, wypakowano {self.unpacked}{extra}, "
                f"do ToSort {self.tosorted}, kopie→symlinki {self.deduped}, "
                f"skasowano z ToSort {self.tosort_deleted}, "
                f"tłumaczenia {self.substituted}, "
                f"konflikty {self.conflicts}, pominięto {self.skipped}, "
                f"pominięte symlinki {self.links_skipped}, "
                f"niekompletne gry {self.incomplete}, błędy {self.errors}")


# Znacznik fanowskiego tłumaczenia w nazwie gry: [T-En by X v1.0], (T-En) itd.
_T_EN_RE = re.compile(r"[\[\(]t-en", re.IGNORECASE)
# Wydanie japońskie (kandydat do podmiany na tłumaczenie).
_JAPAN_RE = re.compile(r"\(japan", re.IGNORECASE)


def _base_title(name: str) -> str:
    """Tytuł bez wszystkich tagów () i [] — do parowania gry z tłumaczeniem."""
    out = re.sub(r"[\(\[][^\)\]]*[\)\]]", " ", name)
    return re.sub(r"\s+", " ", out).strip().lower()


def _arc_game_sig(entry, game_name: str, names: bool = False) -> str:
    """Odcisk TREŚCI gry (sumy jej efektywnych ROM-ów; `names` — także nazwy
    plików w archiwum) — cache na entry. Ta sama gra w DAT-cie rodzica i
    dziecka ma ten sam odcisk (link dziecko→rodzic), dwie RÓŻNE gry — różny,
    nawet gdy leżą w tym samym źródłowym zipie."""
    cache = getattr(entry, "_arc_sig", None)
    if cache is None:
        cache = {}
        try:
            entry._arc_sig = cache
        except Exception as _exc:
            log_suppressed('core.rebuild_helpers._arc_game_sig', _exc)
    ck = (game_name, names)
    sig = cache.get(ck)
    if sig is None:
        import hashlib
        from . import mamesets
        game = mamesets._by_name(entry).get(game_name)
        if game is None:
            sig = "g=" + game_name
        else:
            parts = sorted(
                (f"{r.name.replace(chr(92), '/').lower()}:" if names else "")
                + f"{r.size or 0}:{(r.crc or '').lower()}:{(r.sha1 or '').lower()}"
                for r in mamesets.effective_roms(entry, game))
            sig = hashlib.sha1("|".join(parts).encode("utf-8")).hexdigest()[:16]
        cache[ck] = sig
    return sig


def _claim_key(s: RomStatus) -> str:
    # Gra jako CAŁY plik (CHD / archiwum) — klucz = TREŚĆ gry, NIE ścieżka
    # źródła. Ta sama gra u rodzica i dziecka to jedna kopia fizyczna niezależnie
    # od tego, gdzie leży plik (dawniej ścieżka w kluczu: dziecko z własnym
    # plikiem nie rozpoznawało rodzica → kopia / osobne przepakowanie).
    # Dwie RÓŻNE gry z jednego źródłowego zipa (pgm w ddp2.zip) mają różne klucze.
    if s.via_chd:
        return "chdset:" + _arc_game_sig(s.entry, s.game)
    if s.via_archive:
        # + NAZWY w środku: link do zipa z innymi nazwami byłby zły dla dziecka
        return "arcset:" + _arc_game_sig(s.entry, s.game, names=True)
    # DEDUP po WSZYSTKICH sumach z DAT-a (size + CRC + MD5 + SHA-1), nie tylko
    # po najsilniejszej. Link (jedna kopia fizyczna) powstaje TYLKO, gdy dwa
    # wpisy zgadzają się we WSZYSTKICH dostępnych sumach — inaczej każdy dostaje
    # własną kopię. Chroni przed błędnym scaleniem plików, które mają zgodny
    # jeden hash, a różnią się rozmiarem/inną sumą (uszkodzony/spreparowany DAT).
    r = s.rom
    parts = [f"size={r.size or 0}"]
    if r.crc:
        parts.append("crc=" + r.crc.lower().zfill(8))
    if r.md5:
        parts.append("md5=" + r.md5.lower())
    if r.sha1:
        parts.append("sha1=" + r.sha1.lower())
    return "sums:" + "|".join(parts)


def _size_ok(path: Path, expected: int) -> bool:
    """Plik nie zmienił się od skanu (kontrola rozmiaru przed operacją)."""
    if expected <= 0:
        return True
    try:
        return os.lstat(path).st_size == expected
    except OSError:
        return False


class _VerifyingReader:
    """Strumień członka zipa liczący SHA-1/CRC w locie; na końcu porównuje z
    ROM-em z DAT-u — zła treść = wyjątek (nic ze złą treścią nie powstaje)."""

    def __init__(self, fh, rom):
        import hashlib
        self._fh, self._rom = fh, rom
        self._h = hashlib.sha1()
        self._crc = 0

    def read(self, n: int = -1) -> bytes:
        import zlib
        b = self._fh.read(n)
        if b:
            self._h.update(b)
            self._crc = zlib.crc32(b, self._crc)
            return b
        r = self._rom
        if r.sha1 and self._h.hexdigest() != r.sha1.lower():
            raise ValueError(f"SHA-1 nie zgadza się: {r.name}")
        if r.crc and f"{self._crc & 0xFFFFFFFF:08x}" != r.crc.lower().zfill(8):
            raise ValueError(f"CRC nie zgadza się: {r.name}")
        return b

    def __enter__(self):
        return self

    def __exit__(self, *a):
        self._fh.close()
        return False
