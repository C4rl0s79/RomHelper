"""0.7.04: plik rozpoznany po sumach ma mieć nazwę CO DO LITERY jak w DAT-cie
(także wielkość liter) — „WipEout" → „Wipeout", „Seed" → „SEED"; zip w
katalogu DAT-u pod złą nazwą → NAZWA; indeks znajduje plik niezależnie od
wielkości liter; `link_of` czyszczony po podmianie celu."""
from __future__ import annotations

import json
import os
import zipfile
from pathlib import Path

from chd_buddy.core import folder_order as fo
from chd_buddy.core.datstore import DatStore
from chd_buddy.core.dirrules import DirRules, apply_rule_targets
from chd_buddy.core.fileindex import FileIndex
from chd_buddy.core.linker import same_file
from chd_buddy.core.matcher import RomState, match_store
from chd_buddy.core.rebuilder import Rebuilder
from chd_buddy.core.repair import RepairOptions, repair_collection
from chd_buddy.core.settings import Settings
from tests.test_rebuilder import _write_dat

DATA = b"WIPEOUT-DATA-" * 300


def _names(d: Path) -> list:
    return sorted(os.listdir(d))


def _single(tmp_path, fmt: str):
    dat_root = tmp_path / "dats"; rom_root = tmp_path / "roms"
    _write_dat(dat_root / "ps.dat", "PS", {"Wipeout (USA)": {"Wipeout (USA).bin": DATA}})
    ents = DatStore(dat_root, rom_root, use_cache=False).discover()
    for e in ents:
        e.store_format = fmt
    return ents, ents[0].target_dir


def _rules_fmt(fmt):
    def _r(e):
        from chd_buddy.core.dirrules import DEFAULT_RULES
        r = dict(DEFAULT_RULES)
        r["format"] = fmt
        return r
    return _r


def test_loose_file_case_only_renamed(tmp_path):
    ents, tdir = _single(tmp_path, "keep")
    tdir.mkdir(parents=True)
    (tdir / "WipEout (USA).bin").write_bytes(DATA)
    with FileIndex(tmp_path / "idx.sqlite3") as idx:
        idx.scan(tmp_path / "roms", full=True)
        reports = match_store(ents, idx)
        (s,) = reports[0].statuses
        assert s.state == RomState.WRONG_NAME            # dawniej: HAVE
        logs: list = []
        Rebuilder(idx, dry_run=True, log=logs.append).run(
            reports, rules=_rules_fmt("keep"))
        assert any("NAZWA (wielkość liter)" in m for m in logs), logs
        assert not any("KONFLIKT" in m for m in logs), logs
        logs = []
        Rebuilder(idx, dry_run=False, log=logs.append).run(
            reports, rules=_rules_fmt("keep"))
        assert _names(tdir) == ["Wipeout (USA).bin"], _names(tdir)
        assert idx.lookup(tdir / "Wipeout (USA).bin")["path"].endswith(
            "Wipeout (USA).bin")


def _zip(path: Path, name: str, data: bytes, comment: bytes = b"") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr(name, data)
        z.comment = comment


def test_zip_in_dat_dir_under_wrong_name_renamed(tmp_path):
    ents, tdir = _single(tmp_path, "zip")
    _zip(tdir / "zla nazwa.zip", "Wipeout (USA).bin", DATA)
    with FileIndex(tmp_path / "idx.sqlite3") as idx:
        idx.scan(tmp_path / "roms", full=True)
        reports = match_store(ents, idx)
        assert reports[0].statuses[0].state == RomState.WRONG_NAME
        Rebuilder(idx, dry_run=False, log=lambda m: None).run(
            reports, rules=_rules_fmt("zip"))
    assert _names(tdir) == ["Wipeout (USA).zip"], _names(tdir)


def test_zip_case_only_renamed(tmp_path):
    ents, tdir = _single(tmp_path, "zip")
    _zip(tdir / "WIPEOUT (USA).zip", "Wipeout (USA).bin", DATA)
    with FileIndex(tmp_path / "idx.sqlite3") as idx:
        idx.scan(tmp_path / "roms", full=True)
        reports = match_store(ents, idx)
        logs: list = []
        Rebuilder(idx, dry_run=False, log=logs.append).run(
            reports, rules=_rules_fmt("zip"))
    assert _names(tdir) == ["Wipeout (USA).zip"], (_names(tdir), logs)


def test_child_case_variant_becomes_named_hardlink(tmp_path):
    sysname, game = "Bandai - WonderSwan Color", "Kidou Senshi Gundam SEED (Japan)"
    rom = b"GUNDAM-SEED-" * 500
    dats = tmp_path / "dats"; roms = tmp_path / "roms"; tosort = tmp_path / "ToSort"
    tosort.mkdir(); roms.mkdir()
    for d in ("ROMS", "No-intro"):
        _write_dat(dats / d / "wsc.dat", sysname, {game: {game + ".wsc": rom}})
    fo.save_order(dats, {"": ["ROMS", "No-intro"]})
    (dats / "_reguly.json").write_text(json.dumps(
        {"ROMS": {"format": "zip"}, "No-intro": {"format": "zip"}}),
        encoding="utf-8")
    ents = DatStore(dats, roms, use_cache=False).discover()
    apply_rule_targets(ents, DirRules(dats), roms)
    parent = next(e for e in ents if "ROMS" in str(e.dat_path))
    child = next(e for e in ents if e is not parent)
    ppath = parent.target_dir / f"{game}.zip"
    _zip(ppath, game + ".wsc", rom)
    # dziecko: stara wielkość liter w nazwie pliku, inne bajty zipa
    _zip(child.target_dir / "Kidou Senshi Gundam Seed (Japan).zip",
         game + ".wsc", rom, comment=b"stary")
    st = Settings(dat_root=str(dats), rom_root=str(roms), tosort_dir=str(tosort),
                  ramdisk_enabled=False)
    opts = dict(dats=str(dats), roms=str(roms), tosort=str(tosort),
                tosorts=[str(tosort)])
    with FileIndex(tmp_path / "idx.sqlite3") as idx:
        idx.scan(roms, full=True)
        logs: list = []
        repair_collection(RepairOptions(dry=True, **opts), st, None, idx,
                          log=logs.append)
        assert not any("KONFLIKT" in m for m in logs), logs
        assert any("NAZWA (wielkość liter)" in m for m in logs), logs
        logs = []
        repair_collection(RepairOptions(dry=False, **opts), st, None, idx,
                          log=logs.append)
        assert not any("KONFLIKT" in m for m in logs), logs
    cpath = child.target_dir / f"{game}.zip"
    assert _names(child.target_dir) == [f"{game}.zip"], _names(child.target_dir)
    assert same_file(cpath, ppath)


def test_zip_named_as_other_game_is_not_renamed(tmp_path):
    """Arcade (porównanie podglądów 0.7.04): zip RODZICA `720g.zip` zawiera
    ROM-y klona `720gr1` — to plik innej gry tego DAT-u, NIE „zła nazwa"
    klona (dawniej: PRZENIEŚ 720g.zip → 720gr1.zip, rodzic bez pliku)."""
    dat_root = tmp_path / "dats"; rom_root = tmp_path / "roms"
    a, b = b"ROM-A" * 200, b"ROM-B" * 200
    _write_dat(dat_root / "fbneo.dat", "FBNeo",
               {"720g": {"a.rom": a, "b.rom": b},
                "720gr1": {"a.rom": a, "b.rom": b}})
    ents = DatStore(dat_root, rom_root, use_cache=False).discover()
    ents[0].store_format = "zip"
    tdir = ents[0].target_dir
    tdir.mkdir(parents=True)
    with zipfile.ZipFile(tdir / "720g.zip", "w") as z:
        z.writestr("a.rom", a)
        z.writestr("b.rom", b)
    with FileIndex(tmp_path / "idx.sqlite3") as idx:
        idx.scan(rom_root, full=True)
        reports = match_store(ents, idx)
        logs: list = []
        Rebuilder(idx, dry_run=True, log=logs.append).run(
            reports, rules=_rules_fmt("zip"))
    assert not any("720g.zip -> " in m and "720gr1" in m for m in logs), logs
    assert not any(m.startswith(("PRZENIEŚ", "NAZWA")) and "720g.zip" in m
                   for m in logs), logs


def test_chd_case_variant_not_counted_as_done(tmp_path, monkeypatch):
    """`_disc_on_verified_chd`: CHD pod nazwą różną wielkością liter NIE jest
    „gotowe" (inaczej gra wypadała z naprawy przed NAZWA — WipEout/TNN)."""
    from chd_buddy.core import convert, datfile
    from types import SimpleNamespace
    d = tmp_path / "roms" / "psx"
    d.mkdir(parents=True)
    (d / "WipEout (USA).chd").write_bytes(b"CHD" * 100)
    monkeypatch.setattr(datfile, "game_profile", lambda roms: "ab" * 20)
    with FileIndex(tmp_path / "idx.sqlite3") as idx:
        idx.scan(d, full=True)
        idx._db.execute("UPDATE files SET data_sha1=?", ("ab" * 20,))
        idx._db.commit()
        g = SimpleNamespace(name="Wipeout (USA)", data_roms=[1])
        assert convert._disc_on_verified_chd(g, d, idx, True) is False
        g2 = SimpleNamespace(name="WipEout (USA)", data_roms=[1])
        assert convert._disc_on_verified_chd(g2, d, idx, True) is True


def test_index_lookup_ignores_case_and_link_of_cleared(tmp_path):
    d = tmp_path / "roms"
    d.mkdir()
    a = d / "Gra SEED.bin"
    b = d / "kopia.bin"
    a.write_bytes(DATA)
    b.write_bytes(DATA)
    with FileIndex(tmp_path / "idx.sqlite3") as idx:
        idx.scan(d, full=True)
        r = idx.lookup(d / "Gra Seed.bin")
        assert r is not None and r["path"].endswith("Gra SEED.bin")
        idx.set_link_of(b, a)
        assert idx.lookup(b)["link_of"]
        a.write_bytes(b"NOWA-TRESC" * 100)          # podmiana treści celu
        idx.record_file(a, "0", "0", "f" * 40)
        assert idx.lookup(b)["link_of"] == ""       # już nie „hardlink a"
