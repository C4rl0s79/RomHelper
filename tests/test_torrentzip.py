"""0.6.95: TorrentZip — bitowo powtarzalny zip (jak RomVault/TrrntZip)."""
from __future__ import annotations

import hashlib
import json
import zipfile
import zlib
from pathlib import Path

import pytest

from chd_buddy.core import folder_order as fo
from chd_buddy.core.fileindex import FileIndex
from chd_buddy.core.linker import same_file
from chd_buddy.core.repair import RepairOptions, repair_collection
from chd_buddy.core.settings import Settings
from chd_buddy.core.torrentzip import (classic_zlib_version, torrentzip_status,
                                       write_torrentzip)
from tests.test_rebuilder import _write_dat

pytestmark = pytest.mark.tz_real


def test_classic_zlib_is_used():
    v = classic_zlib_version()
    assert v and "ng" not in v          # zlib-ng daje inne bajty niż RomVault


def test_deterministic_sorted_and_valid(tmp_path):
    a, b = tmp_path / "a.zip", tmp_path / "b.zip"
    write_torrentzip(a, [("Zeta.bin", b"Z" * 5000), ("alfa.bin", b"A" * 300),
                         ("Beta.bin", b"")])
    write_torrentzip(b, [("Beta.bin", b""), ("alfa.bin", b"A" * 300),
                         ("Zeta.bin", b"Z" * 5000)])
    assert a.read_bytes() == b.read_bytes()              # kolejność wejścia bez znaczenia
    assert torrentzip_status(a) == 1
    with zipfile.ZipFile(a) as z:
        assert z.namelist() == ["alfa.bin", "Beta.bin", "Zeta.bin"]
        i = z.getinfo("Zeta.bin")
        assert i.date_time == (1996, 12, 24, 23, 32, 0)
        assert i.flag_bits == 2 and i.compress_type == 8 and not i.extra
        assert z.comment.startswith(b"TORRENTZIPPED-")
        assert z.read("Zeta.bin") == b"Z" * 5000 and z.testzip() is None


def test_status_detects_plain_and_broken_comment(tmp_path):
    p = tmp_path / "p.zip"
    with zipfile.ZipFile(p, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("x", b"1")
    assert torrentzip_status(p) == 0
    q = tmp_path / "q.zip"
    write_torrentzip(q, [("x", b"1")])
    raw = bytearray(q.read_bytes())
    raw[-1:] = b"0" if raw[-1:] != b"0" else b"1"       # zły CRC w komentarzu
    q.write_bytes(bytes(raw))
    assert torrentzip_status(q) == 0


def test_scan_marks_tz(tmp_path):
    d = tmp_path / "r"; d.mkdir()
    with zipfile.ZipFile(d / "plain.zip", "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("a.bin", b"A" * 100)
    write_torrentzip(d / "tz.zip", [("a.bin", b"A" * 100)])
    with FileIndex(tmp_path / "i.sqlite3") as idx:
        idx.scan(d, full=True)
        assert idx.lookup(d / "plain.zip")["tz"] == 0
        assert idx.lookup(d / "tz.zip")["tz"] == 1


def _world(tmp_path, extra_dat=None):
    dats = tmp_path / "dats"; roms = tmp_path / "roms"; ts = tmp_path / "ToSort"
    roms.mkdir(); ts.mkdir()
    rom = b"GRA-ROM-" * 600
    _write_dat(dats / "ROMS" / "nes.dat", "Nintendo - Nintendo Entertainment System",
               {"Gra (USA)": {"Gra (USA).nes": rom}})
    _write_dat(dats / "No-intro" / "nes.dat", "Nintendo - Nintendo Entertainment System",
               {"Gra (USA)": {"Gra (USA).nes": rom}})
    order = ["ROMS", "No-intro"]
    if extra_dat:
        extra_dat(dats)
        order.append("Arcade1TB")
    fo.save_order(dats, {"": order})
    (dats / "_reguly.json").write_text(json.dumps(
        {"ROMS": {"format": "zip", "naming": "es"}, "No-intro": {"format": "zip"},
         "Arcade1TB": {"format": "keep", "naming": "es"}}), encoding="utf-8")
    top = roms / "ROMS" / "nes"; top.mkdir(parents=True)
    z = top / "Gra (USA).zip"
    with zipfile.ZipFile(z, "w", zipfile.ZIP_DEFLATED) as zf:    # NIE TorrentZip
        zf.writestr("Gra (USA).nes", rom)
    st = Settings(dat_root=str(dats), rom_root=str(roms), tosort_dir=str(ts),
                  ramdisk_enabled=False, zip_method="deflate")
    opts = RepairOptions(dats=str(dats), roms=str(roms), tosort=str(ts),
                         tosorts=[str(ts)], dry=False, clean=True, convert=False)
    return roms, z, rom, st, opts


def test_non_torrentzip_repacked_in_stage2_and_children_relinked(tmp_path):
    roms, z, rom, st, opts = _world(tmp_path)
    logs: list = []
    with FileIndex(tmp_path / "idx.sqlite3") as idx:
        idx.scan(roms, full=True)
        repair_collection(opts, st, None, idx, log=logs.append)
    assert torrentzip_status(z) == 1, logs
    with zipfile.ZipFile(z) as zf:
        assert zf.read("Gra (USA).nes") == rom
    child = roms / "No-intro" / "Nintendo - Nintendo Entertainment System" / "Gra (USA).zip"
    assert child.is_file() and same_file(child, z), logs
    # druga naprawa: nic do zrobienia
    logs2: list = []
    with FileIndex(tmp_path / "idx.sqlite3") as idx:
        repair_collection(opts, st, None, idx, log=logs2.append)
    assert not [m for m in logs2 if m.startswith(("REPACK", "PRZEPAKUJ", "KOPIA"))], logs2


def test_zip_described_as_whole_file_is_not_repacked(tmp_path):
    """dir2dat (Arcade1TB) zna sumę CAŁEGO zipa — przepakowanie zmieniłoby ją
    i zip przestałby pasować do tamtego DAT-u."""
    holder = {}

    def extra(dats):
        holder["dats"] = dats
    roms, z, rom, st, opts = _world(tmp_path, extra)
    zb = z.read_bytes()
    dats = holder["dats"]
    (dats / "Arcade1TB").mkdir(parents=True)
    (dats / "Arcade1TB" / "nes.dat").write_text(
        '<?xml version="1.0"?><datafile><header><name>nes</name></header>'
        f'<game name="Gra (USA)"><rom name="Gra (USA).zip" size="{len(zb)}" '
        f'crc="{zlib.crc32(zb) & 0xffffffff:08x}" sha1="{hashlib.sha1(zb).hexdigest()}"/>'
        '</game></datafile>', encoding="utf-8")
    logs: list = []
    with FileIndex(tmp_path / "idx.sqlite3") as idx:
        idx.scan(roms, full=True)
        repair_collection(opts, st, None, idx, log=logs.append)
    assert z.read_bytes() == zb, logs                    # nietknięty
    assert not [m for m in logs if "TorrentZip" in m and "REPACK" in m], logs
