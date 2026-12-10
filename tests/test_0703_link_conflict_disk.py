"""0.7.03: realna naprawa — miejsce linku zajęte plikiem, którego indeks nie zna
(albo zna z nieaktualnym `link_of`). Rozstrzygnięcie Z DYSKU: ta sama treść i
poprawne nazwy w celu → hardlink; inna treść → KONFLIKT."""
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

SYS = "Bandai - WonderSwan Color"
GAME = "Kidou Senshi Gundam SEED (Japan)"
ROM = b"GUNDAM-SEED-" * 500


def _zip(path: Path, name: str, data: bytes, comment: bytes = b"") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr(name, data)
        z.comment = comment


def _world(tmp_path, child_name: str, child_data: bytes):
    dats = tmp_path / "dats"; roms = tmp_path / "roms"; tosort = tmp_path / "ToSort"
    tosort.mkdir(); roms.mkdir()
    for d in ("ROMS", "No-intro"):
        _write_dat(dats / d / "wsc.dat", SYS, {GAME: {GAME + ".wsc": ROM}})
    fo.save_order(dats, {"": ["ROMS", "No-intro"]})
    (dats / "_reguly.json").write_text(json.dumps(
        {"ROMS": {"format": "zip"}, "No-intro": {"format": "zip"}}),
        encoding="utf-8")
    ents = DatStore(dats, roms, use_cache=False).discover()
    apply_rule_targets(ents, DirRules(dats), roms)
    parent = next(e for e in ents if "ROMS" in str(e.dat_path))
    child = next(e for e in ents if e is not parent)
    ppath = parent.target_dir / f"{GAME}.zip"
    _zip(ppath, GAME + ".wsc", ROM)
    st = Settings(dat_root=str(dats), rom_root=str(roms), tosort_dir=str(tosort),
                  ramdisk_enabled=False)
    idx = FileIndex(tmp_path / "idx.sqlite3")
    idx.scan(roms, full=True)            # indeks zna TYLKO plik rodzica
    cpath = child.target_dir / f"{GAME}.zip"
    _zip(cpath, child_name, child_data, comment=b"inne bajty")
    opts = RepairOptions(dats=str(dats), roms=str(roms), tosort=str(tosort),
                         tosorts=[str(tosort)], dry=False)
    return st, opts, idx, ppath, cpath


def test_unindexed_same_content_becomes_hardlink(tmp_path):
    st, opts, idx, ppath, cpath = _world(tmp_path, GAME + ".wsc", ROM)
    logs: list = []
    repair_collection(opts, st, None, idx, log=logs.append)
    idx.close()
    assert not any("KONFLIKT" in m for m in logs), logs
    assert same_file(cpath, ppath)


def test_old_internal_names_fixed_by_hardlink(tmp_path):
    st, opts, idx, ppath, cpath = _world(tmp_path, "stara nazwa.wsc", ROM)
    logs: list = []
    repair_collection(opts, st, None, idx, log=logs.append)
    idx.close()
    assert same_file(cpath, ppath)
    with zipfile.ZipFile(cpath) as z:
        assert z.namelist() == [GAME + ".wsc"]


def test_other_content_moved_to_tosort_then_linked(tmp_path):
    """0.7.04: plik NIEZNANY indeksowi z INNĄ treścią pod nazwą gry (stary
    zrzut, jak Blackthorne Beta) → ToSort, na miejsce hardlink rodzica."""
    other = b"INNA-TRESC" * 500
    st, opts, idx, ppath, cpath = _world(tmp_path, GAME + ".wsc", other)
    logs: list = []
    repair_collection(opts, st, None, idx, log=logs.append)
    idx.close()
    assert not any("KONFLIKT" in m for m in logs), logs
    assert same_file(cpath, ppath)
    moved = list((tmp_path / "ToSort").rglob("*.zip"))
    assert len(moved) == 1
    with zipfile.ZipFile(moved[0]) as z:
        assert z.read(GAME + ".wsc") == other
