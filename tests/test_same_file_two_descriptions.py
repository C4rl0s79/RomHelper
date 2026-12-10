"""0.6.93: ten sam plik opisany różnie — FBNeo zna zip jako GRĘ-ARCHIWUM
(sumy ROM-u w środku), dir2dat (Arcade1TB „nes") jako PLIK (suma całego
zipa). 01.10: naprawa 1 przenosiła zip do FBNeo, naprawa 2 z powrotem
(ping-pong), hardlink nigdy nie powstawał."""
from __future__ import annotations

import dataclasses
import hashlib
import json
import zipfile
import zlib
from pathlib import Path

from chd_buddy.core import folder_order as fo
from chd_buddy.core.fileindex import FileIndex
from chd_buddy.core.linker import same_file
from chd_buddy.core.repair import RepairOptions, repair_collection
from chd_buddy.core.settings import Settings

OPS = ("PRZENIEŚ", "KOPIA", "LINK", "NAZWA", "PRZEPAKUJ", "POPRAW",
       "NIEZNANY", "KASUJ", "(podgląd)")


def _attrs(b: bytes) -> str:
    return (f'size="{len(b)}" crc="{zlib.crc32(b) & 0xffffffff:08x}" '
            f'sha1="{hashlib.sha1(b).hexdigest()}"')


def test_zip_as_game_and_zip_as_file_one_physical_copy(tmp_path):
    dats = tmp_path / "dats"; roms = tmp_path / "roms"; arc = tmp_path / "arc"
    ts = tmp_path / "ToSort"
    for d in (roms, arc, ts):
        d.mkdir()
    rom = b"NES-TMNT3" * 500
    z = arc / "nes" / "TMNT III (USA).zip"
    z.parent.mkdir()
    with zipfile.ZipFile(z, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("TMNT III (USA).nes", rom)
    zb = z.read_bytes()
    (dats / "1G1R").mkdir(parents=True); (dats / "Arcade1TB").mkdir()
    (dats / "1G1R" / "fbn.dat").write_text(
        '<?xml version="1.0"?><datafile><header><name>FinalBurn Neo - NES Games'
        f'</name></header><game name="tmntiii"><rom name="TMNT III (USA).nes" '
        f'{_attrs(rom)}/></game></datafile>', encoding="utf-8")
    (dats / "Arcade1TB" / "nes.dat").write_text(
        '<?xml version="1.0"?><datafile><header><name>nes</name></header>'
        f'<game name="TMNT III (USA)"><rom name="TMNT III (USA).zip" '
        f'{_attrs(zb)}/></game></datafile>', encoding="utf-8")
    fo.save_order(dats, {"": ["1G1R", "Arcade1TB"]})
    (dats / "_reguly.json").write_text(json.dumps(
        {"1G1R": {"format": "zip"},
         "Arcade1TB": {"format": "keep", "naming": "es", "rom_root": str(arc)}}),
        encoding="utf-8")
    st = Settings(dat_root=str(dats), rom_root=str(roms), tosort_dir=str(ts),
                  ramdisk_enabled=False)
    opts = RepairOptions(dats=str(dats), roms=str(roms), tosort=str(ts),
                         tosorts=[str(ts)], dry=False, clean=True,
                         convert=False)
    fb = roms / "1G1R" / "FinalBurn Neo - NES Games" / "tmntiii.zip"
    with FileIndex(tmp_path / "idx.sqlite3") as idx:
        idx.scan(arc, full=True)
        prev: list = []
        repair_collection(dataclasses.replace(opts, dry=True), st, None, idx,
                          log=prev.append)
        # podgląd = to, co zrobi naprawa: przeniesienie do FBNeo + link w „nes"
        assert any(m.startswith("PRZENIEŚ archiwum") for m in prev), prev
        assert any("LINK" in m and "TMNT III (USA).zip" in m for m in prev), [m for m in prev if "TMNT" in m or "tmnt" in m]
        logs1: list = []
        repair_collection(opts, st, None, idx, log=logs1.append)
        assert z.is_file() and fb.is_file() and same_file(z, fb), logs1
        logs2: list = []
        repair_collection(opts, st, None, idx, log=logs2.append)
    assert not [m for m in logs2 if m.startswith(OPS)], logs2   # bez ping-pongu
    assert same_file(z, fb)


def test_two_dats_sharing_dir_same_data_is_hardlink(tmp_path):
    """0.6.93: dwa DAT-y celujące w JEDEN katalog (u usera dir2dat „mame" +
    DAT MAME z dyskami: simpbowl.chd i simpbowl/829uaa02.chd) — te same dane
    pod dwiema nazwami = hardlink, nie kopia fizyczna."""
    from tests.test_rebuilder import _write_dat
    dats = tmp_path / "dats"; roms = tmp_path / "roms"; ts = tmp_path / "ToSort"
    roms.mkdir(); ts.mkdir()
    data = b"PC98-HDD-IMAGE" * 700
    _write_dat(dats / "ROMS" / "a.dat", "NEC - PC-98", {"Gra": {"Gra.hdi": data}})
    _write_dat(dats / "ROMS" / "b.dat", "NEC - PC-98 (HardDisk)",
               {"Gra HD": {"Gra HD.hdi": data}})
    fo.save_order(dats, {"": ["ROMS"]})
    (dats / "_reguly.json").write_text(json.dumps(
        {"ROMS": {"format": "keep", "naming": "es"}}), encoding="utf-8")
    d = roms / "ROMS" / "pc98"
    d.mkdir(parents=True)
    (d / "Gra.hdi").write_bytes(data)
    st = Settings(dat_root=str(dats), rom_root=str(roms), tosort_dir=str(ts),
                  ramdisk_enabled=False)
    opts = RepairOptions(dats=str(dats), roms=str(roms), tosort=str(ts),
                         tosorts=[str(ts)], dry=False, clean=True,
                         convert=False)
    with FileIndex(tmp_path / "idx.sqlite3") as idx:
        idx.scan(roms, full=True)
        logs1: list = []
        repair_collection(opts, st, None, idx, log=logs1.append)
        assert not [m for m in logs1 if m.startswith("KOPIA")], logs1
        assert (d / "Gra.hdi").is_file() and (d / "Gra HD.hdi").is_file(), logs1
        assert same_file(d / "Gra.hdi", d / "Gra HD.hdi"), logs1
        logs2: list = []
        repair_collection(opts, st, None, idx, log=logs2.append)
    assert not [m for m in logs2 if m.startswith(OPS)], logs2
