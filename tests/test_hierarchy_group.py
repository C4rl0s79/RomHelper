"""group_by_platform: hierarchia po TIERZE katalogu (Apple II vs Jaguar)."""
from __future__ import annotations

from pathlib import Path

from chd_buddy.core.datstore import DatEntry, group_by_platform, variant_key


def _e(root: Path, tier: str, fname: str, name: str) -> DatEntry:
    return DatEntry(dat_path=root / tier / fname, name=name, target_dir=Path("."))


def test_variant_key():
    assert variant_key("Apple - II (A2R) (Retool)") == "a2r"
    assert variant_key("Apple - II (Waveform)") == "waveform"
    assert variant_key("Atari - Atari Jaguar (J64)") == "j64"
    assert variant_key("Sony - PlayStation 2 - Datfile (11719)") == ""
    assert variant_key("Sony - PlayStation 2 (Redump - Fresh1G1R - PropeR)") == ""


def test_apple_ii_no_roms_splits_by_variant(tmp_path: Path):
    root = tmp_path
    # brak ROMS: No-Intro ma 3 warianty, 1G1R po jednym Retoolu na wariant
    ents = [
        _e(root, "No-Intro", "a1.dat", "Apple - II (A2R)"),
        _e(root, "No-Intro", "a2.dat", "Apple - II (Waveform)"),
        _e(root, "No-Intro", "a3.dat", "Apple - II (WOZ)"),
        _e(root, "1G1R", "a1r.dat", "Apple - II (A2R) (Retool)"),
        _e(root, "1G1R", "a2r.dat", "Apple - II (Waveform) (Retool)"),
        _e(root, "1G1R", "a3r.dat", "Apple - II (WOZ) (Retool)"),
    ]
    g = group_by_platform(ents, None, root)
    # każdy wariant = OSOBNA grupa (No-Intro rodzic + jego Retool)
    assert set(g) == {"apple ii (a2r)", "apple ii (waveform)", "apple ii (woz)"}
    for key, members in g.items():
        assert len(members) == 2                     # No-Intro + 1G1R
        assert members[0].name.endswith(")")         # No-Intro (rodzic) pierwszy
        assert "Retool" in members[1].name           # 1G1R dziecko


def test_jaguar_with_roms_stays_one_group(tmp_path: Path):
    root = tmp_path
    ents = [
        _e(root, "ROMS", "j.dat", "Atari - Atari Jaguar (J64)"),      # rodzic
        _e(root, "No-Intro", "jn.dat", "Atari - Atari Jaguar (JAG)"),  # dziecko
        _e(root, "1G1R", "jr.dat", "Atari - Atari Jaguar (J64) (Retool)"),
        _e(root, "1G1R", "jr2.dat", "Atari - Atari Jaguar (ROM) (Retool)"),
    ]
    g = group_by_platform(ents, None, root)
    # ROMS ma 1 DAT → cała platforma zostaje JEDNĄ grupą, ROMS pierwszy (rodzic)
    assert set(g) == {"atari atari jaguar"}
    members = g["atari atari jaguar"]
    assert len(members) == 4
    assert members[0].dat_path.parent.name == "ROMS"    # rodzic = ROMS
