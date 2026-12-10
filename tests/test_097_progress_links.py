"""0.6.97: podgląd nie zgłasza „POPRAW LINK" dla poprawnych hardlinków dzieci
(przepakowanie TorrentZip rodzica); pasek ogólny = cały etap, dolny = gra."""
from __future__ import annotations

import json
import os
import zipfile
from pathlib import Path

from chd_buddy.core import folder_order as fo
from chd_buddy.core.datstore import DatStore
from chd_buddy.core.dirrules import DirRules, apply_rule_targets
from chd_buddy.core.fileindex import FileIndex
from chd_buddy.core.rebuilder import Rebuilder
from chd_buddy.core.repair import RepairOptions, repair_collection, stage_progress
from chd_buddy.core.settings import Settings
from tests.test_rebuilder import _write_dat

NES = "Nintendo - Nintendo Entertainment System"


def _zip(path: Path, name: str, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path, "w") as z:
        z.writestr(name, data)


def test_dry_hardlinked_child_is_not_relinked(tmp_path, monkeypatch):
    """Dziecko = hardlink rodzica (indeks: link_of). Podgląd: „już OK", bez
    `readlink` (NAS) i bez „POPRAW LINK" (dawniej 20 tys. fałszywych linii)."""
    parent = tmp_path / "No-intro" / "Gra.zip"
    child = tmp_path / "1G1R" / "Gra.zip"
    _zip(parent, "Gra.nes", b"G" * 300)
    child.parent.mkdir(parents=True)
    os.link(parent, child)
    logs: list = []
    with FileIndex(tmp_path / "idx.sqlite3") as idx:
        idx.scan(tmp_path, full=True)
        idx.record_hardlink(child, parent)

        def _no_readlink(*a, **k):
            raise AssertionError("readlink (NAS) w podglądzie")
        monkeypatch.setattr(os, "readlink", _no_readlink)
        rb = Rebuilder(idx, tosort=None, dry_run=True, log=logs.append)
        assert rb._link_over_copy(child, parent) is False
    assert not any("POPRAW LINK" in m for m in logs), logs


def test_dry_own_copy_of_other_content_still_relinked(tmp_path):
    """Własna kopia INNEJ treści (np. stara wersja zipa) → dalej POPRAW LINK."""
    parent = tmp_path / "No-intro" / "Gra.zip"
    child = tmp_path / "1G1R" / "Gra.zip"
    _zip(parent, "Gra.nes", b"G" * 300)
    _zip(child, "Gra.nes", b"H" * 300)
    logs: list = []
    with FileIndex(tmp_path / "idx.sqlite3") as idx:
        idx.scan(tmp_path, full=True)
        rb = Rebuilder(idx, tosort=None, dry_run=True, log=logs.append)
        assert rb._link_over_copy(child, parent) is True
    assert any(m.startswith("POPRAW LINK") for m in logs), logs
    assert rb.stats.linked == 1


def test_stage_progress_whole_stage_monotonic():
    calls: list = []
    prog = lambda d, t, s: calls.append((d, t, s))
    cb = stage_progress(prog, 2, 3, 10, "NES")
    cb()                                   # start katalogu
    cb(81, 1214, "naprawa: NES")           # licznik plików rb.run
    cb(0, 0, "konwersja…")                 # podfaza nieokreślona — nie cofa
    cb(5, 10, "konwersja: x")              # kolejna podfaza od zera — nie cofa
    vals = [c[0] for c in calls]
    assert vals == sorted(vals)
    assert all(c[1] == 10 * 1000 for c in calls)
    assert all(3000 <= v < 4000 for v in vals)
    assert calls[0][2] == "etap 2/2 — katalog 4/10: NES"
    assert "pliki do ułożenia (81/1214)" in calls[1][2]


def test_repair_overall_bar_is_stage_and_detail_shows_game(tmp_path):
    dats = tmp_path / "dats"; roms = tmp_path / "roms"; tosort = tmp_path / "ToSort"
    tosort.mkdir(); roms.mkdir()
    g = b"GRA-" * 500
    _write_dat(dats / "ROMS" / "nes.dat", NES, {"Gra (USA)": {"Gra (USA).nes": g}})
    _write_dat(dats / "No-intro" / "nes.dat", NES, {"Gra (USA)": {"Gra (USA).nes": g}})
    fo.save_order(dats, {"": ["ROMS", "No-intro"]})
    (dats / "_reguly.json").write_text(json.dumps(
        {"ROMS": {"format": "zip"}, "No-intro": {"format": "zip"}}), encoding="utf-8")
    ents = DatStore(dats, roms, use_cache=False).discover()
    apply_rule_targets(ents, DirRules(dats), roms)
    (tosort / "gra.nes").write_bytes(g)
    st = Settings(dat_root=str(dats), rom_root=str(roms), tosort_dir=str(tosort),
                  ramdisk_enabled=False)
    calls: list = []
    details: list = []
    with FileIndex(tmp_path / "idx.sqlite3") as idx:
        idx.scan(roms, full=True); idx.scan(tosort, full=True)
        repair_collection(
            RepairOptions(dats=str(dats), roms=str(roms), tosort=str(tosort),
                          tosorts=[str(tosort)], dry=True),
            st, None, idx, log=lambda m: None,
            progress=lambda d, t, s: calls.append((d, t, s)),
            detail=lambda d, t, s: details.append((d, t, s)))
    for stage in (1, 2):
        st_calls = [c for c in calls if c[2].startswith(f"etap {stage}/2")]
        assert st_calls, calls
        vals = [c[0] for c in st_calls]
        assert vals == sorted(vals), st_calls        # pasek etapu się nie cofa
        assert {c[1] for c in st_calls} == {2 * 1000}
        assert any("katalog 2/2" in c[2] for c in st_calls)
    assert any("gra 1/1" in (d[2] or "") for d in details), details
