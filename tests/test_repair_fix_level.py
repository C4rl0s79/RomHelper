"""Testy podłączenia poziomu naprawy `FixLevel` / `cmb_fix` (BUG-03)."""
from __future__ import annotations

import hashlib
import os
import zlib
from pathlib import Path

from chd_buddy.core.fileindex import FileIndex
from chd_buddy.core.levels import FixLevel
from chd_buddy.core.matcher import RomState
from chd_buddy.core.repair import RepairOptions, repair_collection
from chd_buddy.core.settings import Settings


def _write_dat(path: Path, header_name: str, game: str, rom_name: str, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    crc = f"{zlib.crc32(data) & 0xFFFFFFFF:08x}"
    md5 = hashlib.md5(data).hexdigest()
    sha1 = hashlib.sha1(data).hexdigest()
    path.write_text(
        f'<?xml version="1.0"?>\n'
        f'<datafile>\n'
        f'  <header><name>{header_name}</name></header>\n'
        f'  <game name="{game}">\n'
        f'    <rom name="{rom_name}" size="{len(data)}" crc="{crc}" md5="{md5}" sha1="{sha1}"/>\n'
        f'  </game>\n'
        f'</datafile>\n',
        encoding="utf-8",
    )


def _corrupt_keeping_size_and_mtime(path: Path, corrupted: bytes) -> None:
    st = path.stat()
    assert len(corrupted) == st.st_size
    path.write_bytes(corrupted)
    os.utime(path, ns=(st.st_atime_ns, st.st_mtime_ns))


def test_fix_level_full_detects_bitrot_while_normal_trusts_index(tmp_path):
    """FixLevel.NORMAL ufa indeksowi (size+mtime), a FixLevel.FULL przelicza sumy
    na miejscu i wykrywa ciche uszkodzenie (bitrot) mimo niezmienionego mtime."""
    dats = tmp_path / "dats"
    roms = tmp_path / "roms"
    tosort = tmp_path / "ToSort"
    tosort.mkdir()
    good = b"VALID-ROM-DATA-" * 200
    bad = b"CORRUPTED-DATA-" * 200
    sysname = "Nintendo - Game Boy"
    game = "Tetris (World)"
    rom_name = "Tetris (World).gb"

    _write_dat(dats / "gb.dat", sysname, game, rom_name, good)
    rom_path = roms / sysname / rom_name
    rom_path.parent.mkdir(parents=True, exist_ok=True)
    rom_path.write_bytes(good)

    st = Settings(dat_root=str(dats), rom_root=str(roms), tosort_dir=str(tosort),
                  ramdisk_enabled=False)

    with FileIndex(tmp_path / "idx.sqlite3") as idx:
        idx.scan(roms, full=True)
        # Ciche uszkodzenie bajtów bez zmiany rozmiaru i mtime.
        _corrupt_keeping_size_and_mtime(rom_path, bad)

        # NORMAL (domyślny): ufa indeksowi, nie czyta dysku → nadal HAVE.
        opts_norm = RepairOptions(
            dats=str(dats), roms=str(roms), tosort=str(tosort),
            tosorts=[str(tosort)], dry=True, convert=False,
            fix_level=FixLevel.NORMAL)
        res_norm = repair_collection(opts_norm, st, None, idx)
        assert res_norm is not None
        assert res_norm.reports[0].statuses[0].state == RomState.HAVE

        # FULL: re-weryfikuje pliki na miejscu → wykrywa uszkodzenie (MISSING).
        logs: list[str] = []
        opts_full = RepairOptions(
            dats=str(dats), roms=str(roms), tosort=str(tosort),
            tosorts=[str(tosort)], dry=True, convert=False,
            fix_level=FixLevel.FULL)
        res_full = repair_collection(opts_full, st, None, idx, log=logs.append)
        assert res_full is not None
        assert any("PEŁNY" in m for m in logs)
        assert res_full.reports[0].statuses[0].state == RomState.MISSING


def test_suite_window_passes_cmb_fix_to_repair_options(tmp_path, monkeypatch):
    """Wybór w `SuiteWindow.cmb_fix` trafia do `RepairOptions.fix_level`."""
    import pytest

    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    pytest.importorskip("PySide6")
    from PySide6.QtWidgets import QApplication
    from chd_buddy.ui.suite_window import SuiteWindow

    _app = QApplication.instance() or QApplication([])
    monkeypatch.setattr(Settings, "path", classmethod(
        lambda cls: tmp_path / "settings.json"))
    dats = tmp_path / "dats"
    roms = tmp_path / "roms"
    tosort = tmp_path / "ToSort"
    dats.mkdir()
    roms.mkdir()
    tosort.mkdir()

    s = Settings(dat_root=str(dats), rom_root=str(roms), tosort_dir=str(tosort),
                 ramdisk_enabled=False)
    win = SuiteWindow(s)
    captured: list[RepairOptions] = []

    def _fake_run(fn, on_done, *, title=""):
        # Wywołujemy funkcję roboczą synchronicznie ze zmockowanym repair_collection.
        pass

    import chd_buddy.core.repair as rep_mod

    orig_opts = rep_mod.RepairOptions

    def _spy_opts(*a, **k):
        obj = orig_opts(*a, **k)
        captured.append(obj)
        return obj

    monkeypatch.setattr(rep_mod, "RepairOptions", _spy_opts)
    monkeypatch.setattr(win, "_run", _fake_run)
    try:
        idx_full = win.cmb_fix.findData(FixLevel.FULL)
        assert idx_full >= 0
        win.cmb_fix.setCurrentIndex(idx_full)
        win._collection_fix(dry=True)
        assert len(captured) == 1
        assert captured[0].fix_level is FixLevel.FULL
    finally:
        win.close()


def test_fix_level_full_preserves_intact_chd_with_clean_and_catches_chd_bitrot(tmp_path):
    """Regresja HIGH: FixLevel.FULL + clean=True NIE usuwa/nie przenosi poprawnego
    .chd (zachowuje data_sha1 gdy sha1 kontenera bez zmian), ale łapie bitrot .chd."""
    dats = tmp_path / "dats"
    roms = tmp_path / "roms"
    tosort = tmp_path / "ToSort"
    tosort.mkdir()
    disc_data = b"ISO-TRACK-PAYLOAD-" * 100
    chd_bytes = b"MComprHD-INTACT---" * 100
    chd_corrupt = b"MComprHD-CORRUPT--" * 100
    sysname = "Sony - PlayStation"
    game = "Crash Bandicoot (USA)"
    rom_name = "Crash Bandicoot (USA).bin"

    _write_dat(dats / "ps1.dat", sysname, game, rom_name, disc_data)
    chd_path = roms / sysname / f"{game}.chd"
    chd_path.parent.mkdir(parents=True, exist_ok=True)
    chd_path.write_bytes(chd_bytes)

    st = Settings(dat_root=str(dats), rom_root=str(roms), tosort_dir=str(tosort),
                  chdman_path=str(tmp_path / "no_chdman.exe"), ramdisk_enabled=False)

    with FileIndex(tmp_path / "idx.sqlite3") as idx:
        idx.scan(roms, full=True)
        # Symulujemy wcześniejszą głęboką identyfikację CHD (data_sha1 = sha1 ścieżki z DAT).
        idx.set_data_sha1(chd_path, hashlib.sha1(disc_data).hexdigest())

        # 1) Intact CHD + FixLevel.FULL + clean=True + dry=False → zostaje na miejscu!
        opts_run = RepairOptions(
            dats=str(dats), roms=str(roms), tosort=str(tosort),
            tosorts=[str(tosort)], dry=False, clean=True, convert=False,
            fix_level=FixLevel.FULL)
        res = repair_collection(opts_run, st, None, idx)
        assert res is not None
        assert chd_path.is_file(), "Poprawny .chd został błędnie przeniesiony przy FixLevel.FULL!"
        assert not list(tosort.rglob("*.chd"))
        assert idx.lookup(chd_path)["data_sha1"] == hashlib.sha1(disc_data).hexdigest()

        # 2) Bitrot w kontenerze .chd (ten sam rozmiar i mtime) → wykryty jako MISSING.
        _corrupt_keeping_size_and_mtime(chd_path, chd_corrupt)
        opts_dry = RepairOptions(
            dats=str(dats), roms=str(roms), tosort=str(tosort),
            tosorts=[str(tosort)], dry=True, clean=True, convert=False,
            fix_level=FixLevel.FULL)
        res_bad = repair_collection(opts_dry, st, None, idx)
        assert res_bad is not None
        assert res_bad.reports[0].statuses[0].state == RomState.MISSING


def test_fix_level_full_early_return_on_cancel(tmp_path):
    """Przerwanie podczas weryfikacji FixLevel.FULL kończy repair_collection od razu."""
    import threading

    dats = tmp_path / "dats"
    roms = tmp_path / "roms"
    tosort = tmp_path / "ToSort"
    tosort.mkdir()
    data = b"GAME-BYTES" * 50
    _write_dat(dats / "gb.dat", "Nintendo - Game Boy", "Game", "Game.gb", data)
    rom_path = roms / "Nintendo - Game Boy" / "Game.gb"
    rom_path.parent.mkdir(parents=True, exist_ok=True)
    rom_path.write_bytes(data)

    st = Settings(dat_root=str(dats), rom_root=str(roms), tosort_dir=str(tosort),
                  ramdisk_enabled=False)
    cancel = threading.Event()
    opts = RepairOptions(
        dats=str(dats), roms=str(roms), tosort=str(tosort),
        tosorts=[str(tosort)], dry=True, convert=False,
        fix_level=FixLevel.FULL)

    with FileIndex(tmp_path / "idx.sqlite3") as idx:
        orig_scan = idx.scan

        def _scan_and_cancel(*a, **k):
            cancel.set()
            return orig_scan(*a, **k)

        idx.scan = _scan_and_cancel  # type: ignore[method-assign]
        res = repair_collection(opts, st, None, idx, cancel=cancel)
        assert res is not None
        assert res.cancelled is True
