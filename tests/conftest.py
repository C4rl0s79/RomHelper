"""Wspólne fixtures testów.

IZOLACJA OD PRAWDZIWEGO RAM-DYSKU: `ramdisk.active_root()` wykrywa zamontowany
RAM-dysk po literze (R:) — potrzebne w produkcji, bo `_ACTIVE` bywa nieustawione
(create() w tle / relaunch elewacji). Ale na maszynie dev/usera R: JEST realnym
ramdyskiem, więc bez izolacji scratch testów (pick_scratch_root/deep_identify)
lądowałby na prawdziwym R: → kolizje między testami i ENOSPC. Domyślnie więc
zerujemy `_ACTIVE` i wymuszamy `_ready→False` (żaden R: „nie istnieje"), przez co
`active_root()` zwraca None i scratch idzie do izolowanego tmp. Testy, które
CELOWO sprawdzają ramdysk, nadpisują `_ready`/`active_root` we własnym zakresie
(monkeypatch w ciele testu wygrywa z tym autouse)."""
from __future__ import annotations

import pytest

import chd_buddy.core.ramdisk as _ramdisk


@pytest.fixture(autouse=True)
def _isolate_real_ramdisk(monkeypatch):
    monkeypatch.setattr(_ramdisk, "_ACTIVE", None, raising=False)
    monkeypatch.setattr(_ramdisk, "_ready", lambda root: False)
    yield


@pytest.fixture(autouse=True)
def _tz_unknown_by_default(request, monkeypatch):
    """0.6.95: zip nie-TorrentZip = do przepakowania. Testy budują „dobre"
    zipy biblioteką Pythona (nie TorrentZip) — sprawdzają dopasowanie/linki,
    nie postać zipa. Domyślnie więc TorrentZip „nieznany" (-1, jak wpisy sprzed
    0.6.95 — nic nie jest przepakowywane z tego powodu). Testy TorrentZip:
    znacznik `tz_real`."""
    if request.node.get_closest_marker("tz_real") is None:
        import chd_buddy.core.torrentzip as _tz
        monkeypatch.setattr(_tz, "torrentzip_status", lambda path: -1)
    yield


@pytest.fixture(autouse=True)
def _isolate_cache_db(tmp_path, monkeypatch):
    """Izoluje domyślną bazę `chd_buddy_cache.sqlite3` do `tmp_path`,
    aby testy nigdy nie zapisywały do pliku cache w korzeniu repozytorium."""
    import chd_buddy.core.cachedb as _cachedb
    monkeypatch.setattr(_cachedb, "app_base_dir", lambda: tmp_path)
    yield
