"""0.6.93: niewczytany DAT nie może zrobić ze swojego katalogu „sieroty"
(pliki → ToSort / kasowanie), a błąd zapisu cache nie psuje wczytania."""
from __future__ import annotations

import json
from pathlib import Path

from chd_buddy.core import datcache, datstore
from chd_buddy.core import folder_order as fo
from chd_buddy.core.datstore import DatStore
from chd_buddy.core.fileindex import FileIndex
from chd_buddy.core.repair import RepairOptions, repair_collection
from chd_buddy.core.settings import Settings
from tests.test_rebuilder import _write_dat


def test_cache_write_failure_does_not_drop_dat(tmp_path, monkeypatch):
    """Zajęty plik tymczasowy cache (drugi proces) → DAT i tak wczytany."""
    dats = tmp_path / "dats"
    _write_dat(dats / "1G1R" / "a.dat", "Sys A", {"g": {"g.bin": b"X" * 10}})
    monkeypatch.setattr(datcache, "app_base_dir", lambda: tmp_path / "base",
                        raising=False)

    def boom(*a, **k):
        raise PermissionError(32, "plik używany przez inny proces")
    real_unlink = Path.unlink

    def unlink(self, *a, **k):
        if self.name.endswith(".tmp"):
            boom()
        return real_unlink(self, *a, **k)
    monkeypatch.setattr(datcache.os, "replace", boom)
    monkeypatch.setattr(Path, "unlink", unlink)
    logs: list = []
    ents = DatStore(dats, tmp_path / "roms").discover(log=logs.append)
    assert [e.name for e in ents] == ["Sys A"], logs
    assert datstore.failed_dats() == []


def test_tmp_name_is_per_process(tmp_path):
    import os
    t = datcache._tmp_for(tmp_path / "abc.pkl")
    assert str(os.getpid()) in t.name and t.name.endswith(".tmp")


def _world(tmp_path):
    dats = tmp_path / "dats"; roms = tmp_path / "roms"; tosort = tmp_path / "ToSort"
    roms.mkdir(); tosort.mkdir()
    _write_dat(dats / "1G1R" / "ok.dat", "Sys OK", {"g": {"g.bin": b"OK" * 50}})
    bad = dats / "1G1R" / "fbn.dat"
    _write_dat(bad, "FinalBurn Neo - ColecoVision Games",
               {"2010": {"2010.col": b"COL" * 50}})
    fo.save_order(dats, {"": ["1G1R"]})
    (dats / "_reguly.json").write_text(json.dumps({"1G1R": {"format": "keep"}}),
                                       encoding="utf-8")
    # katalog DAT-u FBNeo z jego plikiem — po „niewczytaniu" wygląda na sierotę
    fdir = roms / "1G1R" / "FinalBurn Neo - ColecoVision Games"
    fdir.mkdir(parents=True)
    (fdir / "2010.col").write_bytes(b"COL" * 50)
    st = Settings(dat_root=str(dats), rom_root=str(roms), tosort_dir=str(tosort),
                  ramdisk_enabled=False)
    opts = RepairOptions(dats=str(dats), roms=str(roms), tosort=str(tosort),
                         tosorts=[str(tosort)], dry=False, clean=True,
                         convert=False)
    return bad, fdir, st, opts


def test_unloaded_dat_dir_is_not_swept_to_tosort(tmp_path, monkeypatch):
    bad, fdir, st, opts = _world(tmp_path)
    from chd_buddy.core import datfile
    real = datfile.parse_dat

    def flaky(path, *a, **k):
        if Path(path) == bad:
            raise PermissionError(32, "chwilowy błąd odczytu")
        return real(path, *a, **k)
    monkeypatch.setattr(datstore, "parse_dat", flaky)
    monkeypatch.setattr(datcache, "parse_dat", flaky)
    logs: list = []
    with FileIndex(tmp_path / "idx.sqlite3") as idx:
        idx.scan(tmp_path / "roms", full=True)
        repair_collection(opts, st, None, idx, log=logs.append)
    assert (fdir / "2010.col").is_file(), logs
    assert not [m for m in logs if m.startswith("NIEZNANY")], logs
    assert any(m.startswith("POMIJAM sprzątanie sierot") for m in logs), logs


def test_all_loaded_sweep_still_runs(tmp_path):
    """Kontrola: wszystkie DAT-y wczytane → sprzątanie sierot jak dotąd."""
    bad, fdir, st, opts = _world(tmp_path)
    stray = Path(opts.roms) / "1G1R" / "Obcy katalog"
    stray.mkdir(parents=True)
    (stray / "x.bin").write_bytes(b"nikt tego nie ma")
    logs: list = []
    with FileIndex(tmp_path / "idx.sqlite3") as idx:
        idx.scan(tmp_path / "roms", full=True)
        repair_collection(opts, st, None, idx, log=logs.append)
    assert any(m.startswith("NIEZNANY") and "x.bin" in m for m in logs), logs
    assert (fdir / "2010.col").is_file()
