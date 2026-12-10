"""Dyski CHD z DAT-ów (`<disk>`): MAME/Naomi, dir2dat (Arcade1TB), [T-En].

Suma dysku = SHA-1 z NAGŁÓWKA CHD (chdman info „SHA1"), nie suma pliku."""
from __future__ import annotations

import json
import os
from pathlib import Path

from chd_buddy.core import folder_order as fo
from chd_buddy.core.datfile import game_profile, parse_dat
from chd_buddy.core.datstore import DatEntry, DatStore
from chd_buddy.core.dirrules import DirRules, apply_rule_targets
from chd_buddy.core.fileindex import FileIndex
from chd_buddy.core.linker import same_file
from chd_buddy.core.matcher import RomState, disk_path, match_game
from chd_buddy.core.repair import RepairOptions, repair_collection
from chd_buddy.core.settings import Settings
from tests.test_rebuilder import _write_dat

H1 = "5239b5c6c2f2da5f1d9356670fa614f31e4e3075"
H2 = "2d784ed2f5c00189af8480c9ab5ae9d8b7a152d2"


def _xml(path: Path, name: str, body: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        '<?xml version="1.0"?><datafile><header><name>' + name
        + "</name></header>" + body + "</datafile>", encoding="utf-8")


def test_parser_reads_disks_and_merges_dir2dat_zip(tmp_path):
    p = tmp_path / "naomi2.dat"
    _xml(p, "naomi2",
         f'<game name="beachspi"><disk name="gds-0014" sha1="{H2}"/></game>'
         '<game name="beachspi.zip"><rom name="317-0317-com.pic" size="4" '
         'crc="ef65fe73" sha1="' + "a" * 40 + '"/></game>'
         f'<game name="sotn"><disk name="sotn" sha1="{H1.upper()}"/></game>'
         '<game name="clone"><rom name="c.bin" size="1" crc="00000001"/>'
         '<disk name="x" sha1="' + "b" * 40 + '" merge="x"/>'
         '<disk name="y" status="nodump"/></game>')
    games = {g.name: g for g in parse_dat(p)}
    assert set(games) == {"beachspi", "sotn", "clone"}
    b = games["beachspi"]                     # zip + katalog = jedna gra (MAME)
    assert [r.name for r in b.roms] == ["317-0317-com.pic"]
    assert [(d.name, d.sha1, d.disk) for d in b.disks] == [("gds-0014.chd", H2, True)]
    assert games["sotn"].disks[0].sha1 == H1 and not games["sotn"].roms
    assert games["clone"].disks == []         # merge (u rodzica) i nodump pominięte


def test_parser_cmpro_disk(tmp_path):
    p = tmp_path / "mame.dat"
    p.write_text('clrmamepro ( name "mame" )\n'
                 f'game ( name kinst rom ( name a.bin size 1 crc 00000001 ) '
                 f'disk ( name kinst sha1 {H1} ) )\n', encoding="utf-8")
    g = next(parse_dat(p))
    assert g.name == "kinst" and g.disks[0].name == "kinst.chd"


def test_disk_path_flat_or_set_folder(tmp_path):
    e = DatEntry(dat_path=tmp_path / "x.dat", name="x", target_dir=tmp_path / "t")
    from chd_buddy.core.datfile import DatRom
    assert disk_path(e, "sotn", DatRom("sotn.chd", disk=True)) == tmp_path / "t" / "sotn.chd"
    assert (disk_path(e, "beachspi", DatRom("gds-0014.chd", disk=True))
            == tmp_path / "t" / "beachspi" / "gds-0014.chd")


def _world(tmp_path):
    """ROMS: „Sony - PlayStation" (ES → psx, CHD całej gry) + Arcade1TB: DAT
    dir2dat „psx" z `<disk>` tej gry (suma nagłówka)."""
    dats = tmp_path / "dats"; roms = tmp_path / "roms"; tosort = tmp_path / "ToSort"
    roms.mkdir(); tosort.mkdir()
    tracks = {"Gra (USA) (Track 1).bin": b"T1" * 600, "Gra (USA) (Track 2).bin": b"T2" * 300,
              "Gra (USA).cue": b"CUE"}
    _write_dat(dats / "ROMS" / "psx.dat", "Sony - PlayStation", {"Gra (USA)": tracks})
    _xml(dats / "Arcade1TB" / "psx.dat", "psx",
         f'<game name="Gra (USA)"><disk name="Gra (USA)" sha1="{H1}"/></game>')
    fo.save_order(dats, {"": ["ROMS", "Arcade1TB"]})
    (dats / "_reguly.json").write_text(json.dumps(
        {"ROMS": {"format": "chd", "naming": "es"}}), encoding="utf-8")
    ents = DatStore(dats, roms, use_cache=False).discover()
    apply_rule_targets(ents, DirRules(dats), roms)
    parent = next(e for e in ents if e.name == "Sony - PlayStation")
    child = next(e for e in ents if e.name == "psx")
    parent.target_dir.mkdir(parents=True)
    chd = parent.target_dir / "Gra (USA).chd"
    chd.write_bytes(b"CHD-GRY" * 999)
    st = Settings(dat_root=str(dats), rom_root=str(roms), tosort_dir=str(tosort),
                  ramdisk_enabled=False)
    opts = RepairOptions(dats=str(dats), roms=str(roms), tosort=str(tosort),
                         tosorts=[str(tosort)], dry=False, clean=True,
                         convert=False)
    prof = game_profile(parent.load().games[0].data_roms)
    return parent, child, chd, st, opts, prof


def test_arcade1tb_disk_links_to_roms_chd_never_moves_it(tmp_path):
    parent, child, chd, st, opts, prof = _world(tmp_path)
    logs: list = []
    with FileIndex(tmp_path / "idx.sqlite3") as idx:
        idx.scan(tmp_path / "roms", full=True)
        idx._db.execute("UPDATE files SET data_sha1=?, chd_sha1=?, bad_container=0 "
                        "WHERE path=?", (prof, H1, str(chd)))
        idx._db.commit()
        g = child.load().games[0]
        (s,) = match_game(child, g, idx)
        assert s.state == RomState.ELSEWHERE and s.source_path == str(chd)
        s1 = repair_collection(opts, st, None, idx, log=logs.append)
        assert s1.errors == 0, logs
        dst = child.target_dir / "Gra (USA).chd"
        assert chd.is_file(), logs                    # ROMS zostaje na miejscu
        assert same_file(dst, chd), logs              # Arcade1TB = hardlink
        assert not [m for m in logs if m.startswith(("PRZENIEŚ", "KOPIA"))], logs
        (s,) = match_game(child, child.games[0], idx)
        assert s.state == RomState.HAVE
        logs2: list = []
        s2 = repair_collection(opts, st, None, idx, log=logs2.append)
        assert s2.linked == 0 and s2.moved == 0 and s2.copied == 0, logs2
        assert chd.is_file() and same_file(dst, chd)


def test_dir2dat_es_name_links_to_redump_naming_dat(tmp_path):
    """0.6.93: DAT wyżej z naming=dat (REDUMP „Microsoft - Xbox 360 (Digital)")
    + dir2dat „xbox360" (Arcade1TB, osobny rom_root) = TA SAMA platforma (po
    nazwie ES) → hardlink, nie kopia fizyczna (01.10: 175 plików / 37 GB)."""
    dats = tmp_path / "dats"; roms = tmp_path / "roms"; arc = tmp_path / "arc"
    tosort = tmp_path / "ToSort"
    for d in (roms, arc, tosort):
        d.mkdir()
    data = b"XBLA-GRA" * 700
    _write_dat(dats / "REDUMP" / "x360.dat", "Microsoft - Xbox 360 (Digital)",
               {"Gra (World)": {"584107F2/000D0000/FB6F": data}})
    _write_dat(dats / "Arcade1TB" / "xbox360.dat", "xbox360",
               {"Gra (World)": {"584107F2/000D0000/FB6F": data}})
    fo.save_order(dats, {"": ["REDUMP", "Arcade1TB"]})
    (dats / "_reguly.json").write_text(json.dumps(
        {"REDUMP": {"naming": "dat", "format": "keep"},
         "Arcade1TB": {"naming": "es", "format": "keep", "rom_root": str(arc)}}),
        encoding="utf-8")
    ents = DatStore(dats, roms, use_cache=False).discover()
    apply_rule_targets(ents, DirRules(dats), roms)
    child = next(e for e in ents if e.name == "xbox360")
    src = child.target_dir / "Gra (World)" / "584107F2" / "000D0000" / "FB6F"
    src.parent.mkdir(parents=True)
    src.write_bytes(data)
    st = Settings(dat_root=str(dats), rom_root=str(roms), tosort_dir=str(tosort),
                  ramdisk_enabled=False)
    opts = RepairOptions(dats=str(dats), roms=str(roms), tosort=str(tosort),
                         tosorts=[str(tosort)], dry=False, clean=True,
                         convert=False)
    logs: list = []
    with FileIndex(tmp_path / "idx.sqlite3") as idx:
        idx.scan(arc, full=True)
        s = repair_collection(opts, st, None, idx, log=logs.append)
        assert s.errors == 0, logs
    assert not [m for m in logs if m.startswith("KOPIA")], logs
    parent = next(e for e in ents if e.name.startswith("Microsoft"))
    top = parent.target_dir / "584107F2" / "000D0000" / "FB6F"
    low = child.target_dir / "584107F2" / "000D0000" / "FB6F"
    # plik przeniesiony do DAT-u wyżej, w Arcade1TB hardlink (jeden plik fizyczny)
    assert top.is_file() and low.is_file() and same_file(top, low), logs


def test_mame_game_with_zip_and_two_same_disks_stays_in_set_folder(tmp_path):
    """0.6.93: gra MAME z zipem i DWOMA dyskami o tej samej treści (simpbowl:
    829uaa02 + simpbowl) — oba dyski w `<set>/`, NIE płasko obok zipa; jeden
    plik fizyczny + hardlink; nic nie kasowane."""
    dats = tmp_path / "dats"; roms = tmp_path / "roms"; tosort = tmp_path / "ToSort"
    roms.mkdir(); tosort.mkdir()
    rom = b"25C" * 40
    import hashlib, zlib
    _xml(dats / "Arcade1TB" / "mame.dat", "mame",
         f'<game name="simpbowl"><rom name="simpbowl.25c" size="{len(rom)}" '
         f'crc="{zlib.crc32(rom) & 0xffffffff:08x}" '
         f'sha1="{hashlib.sha1(rom).hexdigest()}"/>'
         f'<disk name="829uaa02" sha1="{H1}"/><disk name="simpbowl" sha1="{H1}"/>'
         '</game>')
    fo.save_order(dats, {"": ["Arcade1TB"]})
    (dats / "_reguly.json").write_text(json.dumps(
        {"Arcade1TB": {"format": "zip", "naming": "es"}}), encoding="utf-8")
    ents = DatStore(dats, roms, use_cache=False).discover()
    apply_rule_targets(ents, DirRules(dats), roms)
    e = ents[0]
    g = e.games[0]
    assert {str(disk_path(e, g.name, d, alone=False).relative_to(e.target_dir))
            for d in g.disks} == {os.path.join("simpbowl", "829uaa02.chd"),
                                  os.path.join("simpbowl", "simpbowl.chd")}
    sd = e.target_dir / "simpbowl"; sd.mkdir(parents=True)
    a = sd / "829uaa02.chd"; b = sd / "simpbowl.chd"
    a.write_bytes(b"CHD" * 999); b.write_bytes(b"CHD" * 999)     # dwie kopie
    import zipfile
    with zipfile.ZipFile(e.target_dir / "simpbowl.zip", "w") as z:
        z.writestr("simpbowl.25c", rom)
    st = Settings(dat_root=str(dats), rom_root=str(roms), tosort_dir=str(tosort),
                  ramdisk_enabled=False)
    opts = RepairOptions(dats=str(dats), roms=str(roms), tosort=str(tosort),
                         tosorts=[str(tosort)], dry=False, clean=True,
                         convert=False)
    logs: list = []
    with FileIndex(tmp_path / "idx.sqlite3") as idx:
        idx.scan(roms, full=True)
        idx._db.execute("UPDATE files SET chd_sha1=? WHERE path LIKE '%.chd'", (H1,))
        idx._db.commit()
        repair_collection(opts, st, None, idx, log=logs.append)
    assert not (e.target_dir / "simpbowl.chd").exists(), logs     # nie płasko
    assert a.is_file() and b.is_file() and same_file(a, b), logs
    assert not [m for m in logs if m.startswith(("KOPIA (dedup", "PRZENIEŚ"))], logs
