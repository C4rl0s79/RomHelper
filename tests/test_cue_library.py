"""0.6.93: <ToSort>/cues = biblioteka cue TYLKO DO ODCZYTU (user 01.10): naprawa
bierze z niej kopię brakującego cue, nigdy go nie kasuje ani nie przenosi."""
from __future__ import annotations

import dataclasses
import json
import zipfile
from pathlib import Path

from chd_buddy.core import folder_order as fo
from chd_buddy.core.fileindex import FileIndex
from chd_buddy.core.repair import RepairOptions, repair_collection
from chd_buddy.core.settings import Settings
from tests.test_rebuilder import _write_dat

CUE = b'FILE "Gra (USA).bin" BINARY\n  TRACK 01 MODE2/2352\n    INDEX 01 00:00:00\n'
BIN = b"\x00\xff" * 4000


def _world(tmp_path):
    dats = tmp_path / "dats"; roms = tmp_path / "roms"; ts = tmp_path / "ToSort"
    roms.mkdir(); (ts / "cues").mkdir(parents=True)
    _write_dat(dats / "ROMS" / "psx.dat", "Sony - PlayStation",
               {"Gra (USA)": {"Gra (USA).bin": BIN, "Gra (USA).cue": CUE}})
    fo.save_order(dats, {"": ["ROMS"]})
    (dats / "_reguly.json").write_text(json.dumps(
        {"ROMS": {"format": "keep", "naming": "dat"}}), encoding="utf-8")
    st = Settings(dat_root=str(dats), rom_root=str(roms), tosort_dir=str(ts),
                  ramdisk_enabled=False)
    opts = RepairOptions(dats=str(dats), roms=str(roms), tosort=str(ts),
                         tosorts=[str(ts)], dry=False, clean=True,
                         convert=False, del_tosort=True)
    return roms, ts, st, opts


def _run(tmp_path, roms, ts, st, opts, dry=False):
    logs: list = []
    with FileIndex(tmp_path / "idx.sqlite3") as idx:
        idx.scan(roms, full=True)
        idx.scan(ts, full=True)
        repair_collection(dataclasses.replace(opts, dry=dry), st, None, idx,
                          log=logs.append)
    return logs


def test_lone_bin_takes_cue_copy_from_library(tmp_path):
    roms, ts, st, opts = _world(tmp_path)
    (ts / "Gra (USA).bin").write_bytes(BIN)          # samotny bin
    lib = ts / "cues" / "Gra (USA).cue"
    lib.write_bytes(CUE)
    prev = _run(tmp_path, roms, ts, st, opts, dry=True)
    assert not [m for m in prev if "KASUJ" in m and "cues" in m], prev
    logs = _run(tmp_path, roms, ts, st, opts)
    game = next(roms.rglob("Gra (USA).cue"))
    assert game.read_bytes() == CUE and (game.parent / "Gra (USA).bin").is_file()
    assert lib.is_file(), logs                        # biblioteka nietknięta


def test_library_pack_and_lone_cue_never_deleted(tmp_path):
    roms, ts, st, opts = _world(tmp_path)
    # gra kompletna w kolekcji
    tdir = roms / "ROMS" / "Sony - PlayStation" / "Gra (USA)"
    tdir.mkdir(parents=True)
    (tdir / "Gra (USA).bin").write_bytes(BIN)
    (tdir / "Gra (USA).cue").write_bytes(CUE)
    # biblioteka: paczka z TYM cue (cała treść już w kolekcji) + luźny cue bez binów
    pack = ts / "cues" / "Sony - PlayStation - Cuesheets.zip"
    with zipfile.ZipFile(pack, "w") as z:
        z.writestr("Gra (USA).cue", CUE)
    lone = ts / "cues" / "Inna (Europe).cue"
    lone.write_bytes(b'FILE "Inna (Europe).bin" BINARY\n')
    # kontrola: ten sam układ POZA biblioteką jest sprzątany jak dotąd
    junk = ts / "inne" / "Inna (Europe).cue"
    junk.parent.mkdir()
    junk.write_bytes(b'FILE "Inna (Europe).bin" BINARY\n')
    logs = _run(tmp_path, roms, ts, st, opts)
    assert pack.is_file() and lone.is_file(), logs
    assert not junk.exists(), logs
