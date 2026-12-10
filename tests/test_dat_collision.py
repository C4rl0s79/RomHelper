"""KOLIZJA DAT tylko w tym samym tierze; identyczny DAT w ROMS i No-Intro = oba."""
from __future__ import annotations

from pathlib import Path

from chd_buddy.core.datstore import DatStore


def _w(p: Path, b: bytes):
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(b)


def test_identical_dat_across_tiers_kept_same_tier_deduped(tmp_path: Path):
    dat_root = tmp_path / "DatRoot"
    same = b"<datafile><game/></datafile>" + b"X" * 500
    uniq = b"<datafile><game/></datafile>" + b"Y" * 500
    _w(dat_root / "ROMS" / "a.dat", same)          # tier ROMS
    _w(dat_root / "No-Intro" / "a.dat", same)      # tier No-Intro (inny → zostaje)
    _w(dat_root / "No-Intro" / "b.dat", same)      # ten sam tier co ^ → dedup
    _w(dat_root / "1G1R" / "c.dat", uniq)          # unikalny rozmiar/treść

    store = DatStore(dat_root, tmp_path / "roms")
    files = [f for f in sorted(dat_root.rglob("*.dat")) if f.is_file()]
    logs = []
    chosen = store._dedupe_collisions(files, logs.append)
    rels = sorted(str(p.relative_to(dat_root)).replace("\\", "/") for p in chosen)

    # ROMS i No-Intro (różne tiery) — OBA zostają; w No-Intro dedup do jednego
    assert "ROMS/a.dat" in rels, rels
    assert "1G1R/c.dat" in rels
    noi = [r for r in rels if r.startswith("No-Intro/")]
    assert noi == ["No-Intro/a.dat"], noi          # b.dat zdedupowany w tierze
    assert len(rels) == 3
    # log kolizji dotyczy TEGO SAMEGO katalogu
    assert any("No-Intro" in m and "b.dat" in m for m in logs)
    assert not any("ROMS/a.dat" in m and "używam No-Intro" in m for m in logs)
