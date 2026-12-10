"""0.7.01: w miejscu linku dziecka leży TA SAMA gra pod złymi nazwami w środku
zipa (BIOS NGPC: `.ngp` zamiast `.bin`) → hardlink do pliku rodzica, nie
KONFLIKT. Inna treść → KONFLIKT jak dotąd."""
from __future__ import annotations

import json
import zipfile
from pathlib import Path

from chd_buddy.core import folder_order as fo
from chd_buddy.core.datstore import DatStore
from chd_buddy.core.dirrules import DirRules, apply_rule_targets
from chd_buddy.core.fileindex import FileIndex
from chd_buddy.core.linker import same_file
from chd_buddy.core.repair import RepairOptions, repair_collection
from chd_buddy.core.settings import Settings
from tests.test_rebuilder import _write_dat

SYS = "SNK - NeoGeo Pocket Color"
BIOS = "[BIOS] SNK NeoGeo Pocket Color (World) (En,Ja)"
ROM = b"NGPC-BIOS-" * 400


def _zip(path: Path, name: str, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr(name, data)


def _world(tmp_path, child_data: bytes):
    dats = tmp_path / "dats"; roms = tmp_path / "roms"; tosort = tmp_path / "ToSort"
    tosort.mkdir(); roms.mkdir()
    for d in ("ROMS", "No-intro"):
        _write_dat(dats / d / "ngpc.dat", SYS, {BIOS: {BIOS + ".bin": ROM}})
    fo.save_order(dats, {"": ["ROMS", "No-intro"]})
    (dats / "_reguly.json").write_text(json.dumps(
        {"ROMS": {"format": "zip"}, "No-intro": {"format": "zip"}}),
        encoding="utf-8")
    ents = DatStore(dats, roms, use_cache=False).discover()
    apply_rule_targets(ents, DirRules(dats), roms)
    parent = next(e for e in ents if "ROMS" in str(e.dat_path))
    child = next(e for e in ents if e is not parent)
    _zip(parent.target_dir / f"{BIOS}.zip", BIOS + ".bin", ROM)
    # dziecko: stara nazwa wewnątrz zipa (poprzednia wersja DAT-u)
    _zip(child.target_dir / f"{BIOS}.zip", BIOS + ".ngp", child_data)
    st = Settings(dat_root=str(dats), rom_root=str(roms), tosort_dir=str(tosort),
                  ramdisk_enabled=False)
    opts = dict(dats=str(dats), roms=str(roms), tosort=str(tosort),
                tosorts=[str(tosort)])
    return st, opts, roms, parent, child


def _run(tmp_path, st, opts, roms, dry):
    logs: list = []
    with FileIndex(tmp_path / "idx.sqlite3") as idx:
        idx.scan(roms, full=True)
        repair_collection(RepairOptions(dry=dry, **opts), st, None, idx,
                          log=logs.append)
    return logs


def test_same_game_old_names_relinked_not_conflict(tmp_path):
    st, opts, roms, parent, child = _world(tmp_path, ROM)
    cpath = child.target_dir / f"{BIOS}.zip"
    ppath = parent.target_dir / f"{BIOS}.zip"
    logs = _run(tmp_path, st, opts, roms, dry=True)
    assert not any("KONFLIKT" in m for m in logs), logs
    assert any(m.startswith("POPRAW LINK") and str(cpath) in m for m in logs), logs
    logs = _run(tmp_path, st, opts, roms, dry=False)
    assert not any("KONFLIKT" in m for m in logs), logs
    assert same_file(cpath, ppath)
    with zipfile.ZipFile(cpath) as z:
        assert z.namelist() == [BIOS + ".bin"]


def test_other_content_preview_plans_tosort_and_link(tmp_path):
    st, opts, roms, parent, child = _world(tmp_path, b"INNA-TRESC" * 400)
    cpath = child.target_dir / f"{BIOS}.zip"
    logs = _run(tmp_path, st, opts, roms, dry=True)
    assert not any("KONFLIKT" in m for m in logs), logs
    assert any(m.startswith("TOSORT (inna treść pod nazwą z DAT-u)")
               and str(cpath) in m for m in logs), logs
    assert any(m.startswith("LINK (tworzę)") and str(cpath) in m
               for m in logs), logs
    assert cpath.is_file() and not same_file(
        cpath, parent.target_dir / f"{BIOS}.zip")        # podgląd nic nie rusza


def test_other_content_moved_to_tosort_then_linked(tmp_path):
    """0.7.04: pod nazwą gry INNA treść → ToSort (nic nie ginie), na miejsce
    hardlink rodzica (dawniej KONFLIKT na zawsze)."""
    other = b"INNA-TRESC" * 400
    st, opts, roms, parent, child = _world(tmp_path, other)
    cpath = child.target_dir / f"{BIOS}.zip"
    logs = _run(tmp_path, st, opts, roms, dry=False)
    assert not any("KONFLIKT" in m for m in logs), logs
    assert same_file(cpath, parent.target_dir / f"{BIOS}.zip")
    moved = [p for p in (tmp_path / "ToSort").rglob("*.zip")]
    assert len(moved) == 1
    with zipfile.ZipFile(moved[0]) as z:
        assert z.read(BIOS + ".ngp") == other
