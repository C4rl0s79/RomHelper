"""0.7.09 (user): tożsamość plików i gier WYŁĄCZNIE po sumach — nazwa z DAT-u
wyznacza miejsce, nie to, czym plik jest."""
from __future__ import annotations

import zipfile
import zlib
import hashlib
from pathlib import Path

from chd_buddy.core.convert import convert_reports
from chd_buddy.core.datfile import DatGame, DatRom
from chd_buddy.core.datstore import DatEntry
from chd_buddy.core.fileindex import FileIndex
from chd_buddy.core.matcher import RomState, match_game
from tests.test_0706_perf import _inplace_world, _zip_rules


def _rom(name: str, data: bytes) -> DatRom:
    return DatRom(name=name, size=len(data),
                  crc=f"{zlib.crc32(data) & 0xFFFFFFFF:08x}",
                  sha1=hashlib.sha1(data).hexdigest())


def test_file_with_rom_name_but_other_content_not_packed(tmp_path, monkeypatch):
    """Plik pod nazwą ROM-u z INNĄ treścią (np. zły zrzut) nie trafia do zipa
    gry — dawniej wystarczyła nazwa."""
    idx, reports, target = _inplace_world(tmp_path, monkeypatch,
                                          {"Gra (USA).sfc": b"DOBRY" * 3000})
    (target / "Gra (USA).sfc").write_bytes(b"ZLY-ZRZUT" * 2000)
    idx.scan(target, full=True)                    # indeks zna INNĄ treść
    st = convert_reports(reports, _zip_rules, {"settings": None}, index=idx)
    assert st.converted == 0
    assert not (target / "Gra (USA).zip").exists()


def test_multi_file_game_packs_only_its_roms(tmp_path, monkeypatch):
    """Gra wieloplikowa w podfolderze: zip z ROM-ów gry (po sumach); plik spoza
    DAT-u w tym podfolderze NIE trafia do zipa (dawniej: wszystko z folderu)."""
    import chd_buddy.core.scratch as sc
    from chd_buddy.core.datstore import DatStore
    from chd_buddy.core.matcher import match_store
    from tests.test_datcache import _write_dat
    dat_root, rom_root = tmp_path / "dats", tmp_path / "roms"
    scratch = tmp_path / "ram"; scratch.mkdir()
    monkeypatch.setattr(sc, "pick_scratch_root",
                        lambda need, prefer=None, log=None, fallback=None: scratch)
    a, b = b"CZESC-A" * 900, b"CZESC-B" * 900
    _write_dat(dat_root / "x.dat", "x", {"Gra": {"a.rom": a, "b.rom": b}})
    entries = DatStore(dat_root, rom_root).discover()
    d = entries[0].target_dir / "Gra"
    d.mkdir(parents=True)
    (d / "a.rom").write_bytes(a); (d / "b.rom").write_bytes(b)
    (d / "zapis.srm2").write_bytes(b"OBCY" * 10)          # spoza DAT-u
    idx = FileIndex(tmp_path / "idx.sqlite3"); idx.scan(rom_root, full=True)
    reports = match_store(entries, idx)
    st = convert_reports(reports, _zip_rules, {"settings": None}, index=idx)
    assert st.converted == 1
    z = entries[0].target_dir / "Gra.zip"
    with zipfile.ZipFile(z) as zf:
        assert sorted(zf.namelist()) == ["a.rom", "b.rom"]
    assert (d / "zapis.srm2").is_file()


def test_chd_rebuild_picks_game_chd_by_content(tmp_path):
    """Odbudowa CHD: CHD gry pod INNĄ nazwą jest sprawdzany (po treści), a
    obcy CHD pod nazwą gry — pominięty."""
    from chd_buddy.core import chdrebuild
    from tests.test_chdrebuild import _Chd, _Entry, _Game, _Rom, _settings
    from chd_buddy.core.models import MediaType
    tdir = tmp_path / "ps2"; tdir.mkdir()
    games = [_Game("Gra", [_Rom("Gra.iso", "a" * 40, 10)], MediaType.DVD),
             _Game("Inna", [_Rom("Inna.iso", "b" * 40, 10)], MediaType.DVD)]
    (tdir / "Gra (zla nazwa).chd").write_bytes(b"CHD")   # treść gry „Gra"
    (tdir / "Inna.chd").write_bytes(b"CHD")              # treść obca
    idx = FileIndex(tmp_path / "idx.sqlite3")
    idx.record_file(tdir / "Gra (zla nazwa).chd", "c", "m", "s1")
    idx.set_data_sha1(tdir / "Gra (zla nazwa).chd", "a" * 40)
    idx.set_bad_container(tdir / "Gra (zla nazwa).chd", 1)
    idx.record_file(tdir / "Inna.chd", "c", "m", "s2")
    idx.set_data_sha1(tdir / "Inna.chd", "f" * 40)       # nie „Inna"
    idx.set_bad_container(tdir / "Inna.chd", 1)
    logs: list = []
    st = chdrebuild.rebuild_bad_chds([_Entry(tdir, games)], lib=None,
                                     chd=_Chd(), settings=_settings(),
                                     index=idx, dry_run=True, log=logs.append)
    assert st.rebuilt == 1, logs
    assert any("ODBUDOWA" in m and "Gra (zla nazwa).chd" in m for m in logs)
    assert not any("ODBUDOWA" in m and "Inna.chd" in m for m in logs)


def test_foreign_chd_under_game_name_renamed_or_tosorted(tmp_path):
    """User 05.10: obcy CHD pod nazwą gry → najpierw dopasować do WŁAŚCIWEJ
    gry (po treści) i nadać jej nazwę; treść nieznana żadnemu DAT-owi →
    ToSort (nieznane)."""
    import json
    from chd_buddy.core import folder_order as fo
    from chd_buddy.core.repair import RepairOptions, repair_collection
    from chd_buddy.core.settings import Settings
    dats, roms, ts = tmp_path / "dats", tmp_path / "roms", tmp_path / "ToSort"
    roms.mkdir(); ts.mkdir()
    shas = {g: hashlib.sha1(g.encode()).hexdigest() for g in ("A", "B", "C")}
    games = "".join(
        f'<game name="Gra {g}"><rom name="Gra {g}.iso" size="1000" '
        f'crc="{zlib.crc32(g.encode()) & 0xffffffff:08x}" sha1="{s}"/></game>'
        for g, s in shas.items())
    (dats / "ROMS").mkdir(parents=True)
    (dats / "ROMS" / "ps2.dat").write_text(
        '<?xml version="1.0"?><datafile><header><name>Sony - PlayStation 2'
        f'</name></header>{games}</datafile>', encoding="utf-8")
    fo.save_order(dats, {"": ["ROMS"]})
    (dats / "_reguly.json").write_text(json.dumps(
        {"ROMS": {"format": "chd"}}), encoding="utf-8")
    t = roms / "ROMS" / "Sony - PlayStation 2"
    t.mkdir(parents=True)
    (t / "Gra A.chd").write_bytes(b"CHD-Z-TRESCIA-B" * 100)   # treść gry B
    (t / "Gra C.chd").write_bytes(b"CHD-OBCY" * 100)          # treść nieznana
    st = Settings(dat_root=str(dats), rom_root=str(roms), tosort_dir=str(ts),
                  ramdisk_enabled=False)
    opts = RepairOptions(dats=str(dats), roms=str(roms), tosort=str(ts),
                         tosorts=[str(ts)], dry=False, clean=True, convert=False)
    logs: list = []
    with FileIndex(tmp_path / "idx.sqlite3") as idx:
        idx.scan(roms, full=True)
        idx.set_data_sha1(t / "Gra A.chd", shas["B"])
        idx.set_data_sha1(t / "Gra C.chd", hashlib.sha1(b"obcy").hexdigest())
        repair_collection(opts, st, None, idx, log=logs.append)
    assert (t / "Gra B.chd").is_file(), logs           # dopasowany po treści
    assert not (t / "Gra A.chd").exists(), logs
    assert not (t / "Gra C.chd").exists(), logs
    assert any(p.name == "Gra C.chd" for p in ts.rglob("*.chd")), logs


def test_zip_named_like_other_game_with_this_content_is_wrong_name(tmp_path):
    """Zip nazwany jak INNA gra DAT-u, ale z treścią TEJ gry → „zła nazwa"
    (zmiana na nazwę tej gry). Zip z kompletem tamtej gry → jej plik."""
    a, b = b"GRA-A" * 800, b"GRA-B" * 800
    tdir = tmp_path / "roms" / "x"; tdir.mkdir(parents=True)
    with zipfile.ZipFile(tdir / "Gra B.zip", "w") as z:     # treść gry A
        z.writestr("Gra A.bin", a)
    ga = DatGame(name="Gra A", roms=[_rom("Gra A.bin", a)])
    gb = DatGame(name="Gra B", roms=[_rom("Gra B.bin", b)])
    entry = DatEntry(dat_path=tmp_path / "x.dat", name="x", target_dir=tdir)
    entry.games = [ga, gb]
    entry.store_format = "zip"
    with FileIndex(tmp_path / "idx.sqlite3") as idx:
        idx.scan(tmp_path / "roms", full=True)
        sts = match_game(entry, ga, idx)
    assert {s.state for s in sts} == {RomState.WRONG_NAME}
    assert str(sts[0].canonical_path).endswith("Gra A.zip")
