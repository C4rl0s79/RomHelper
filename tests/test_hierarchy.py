"""Hierarchia DAT-ów — jedno źródło decyzji „kopia fizyczna czy link"."""
from __future__ import annotations

from pathlib import Path

from chd_buddy.core.datstore import DatEntry
from chd_buddy.core.hierarchy import Hierarchy, is_under


def _e(tmp: Path, name: str, rel: str) -> DatEntry:
    return DatEntry(dat_path=tmp / f"{rel}.dat", name=name, target_dir=tmp / rel)


def _world(tmp: Path, rules=None):
    ps2 = _e(tmp, "Sony - PlayStation 2 - Datfile", "ROMS/ps2")
    msx = _e(tmp, "Microsoft - MSX", "ROMS/msx")
    ps2_ni = _e(tmp, "Sony - PlayStation 2 (No-intro)", "No-intro/ps2")
    ps2_1g = _e(tmp, "Sony - PlayStation 2 (1G1R)", "1G1R/ps2")
    order = [ps2, msx, ps2_ni, ps2_1g]              # sort_entries: rodzice pierwsi
    return Hierarchy(order, rules), ps2, msx, ps2_ni, ps2_1g


def test_child_links_to_parent_same_platform(tmp_path):
    h, ps2, _msx, ni, g1 = _world(tmp_path)
    parent_file = tmp_path / "ROMS/ps2/Gra.chd"
    assert h.above(ni, parent_file) and h.should_link(ni, parent_file)
    assert h.should_link(g1, parent_file)                 # wnuk → rodzic
    assert h.should_link(g1, tmp_path / "No-intro/ps2/Gra.chd")   # → wyżej


def test_never_upwards_or_same_dir(tmp_path):
    h, ps2, msx, ni, _g1 = _world(tmp_path)
    # rodzic nigdy nie linkuje do dziecka
    assert not h.should_link(ps2, tmp_path / "No-intro/ps2/Gra.chd")
    # ta sama kolekcja: duplikat gotowego pliku = hardlink (0.6.93)…
    assert h.should_link(ni, tmp_path / "No-intro/ps2/Inna.chd")
    # …ale nie do LUŹNEGO pliku DAT-u konwertowanego do CHD (konwersja go
    # skasuje — link by wisiał)
    ni.store_format = "chd"
    assert not h.should_link(ni, tmp_path / "No-intro/ps2/Inna (Track 1).bin")
    assert h.should_link(ni, tmp_path / "No-intro/ps2/Inna.chd")
    # inna „platforma" w DAT-cie wyżej — link dozwolony (0.6.93: decyduje
    # hierarchia + treść; treść sprawdza wywołujący po kluczu sum)
    assert h.should_link(ni, tmp_path / "ROMS/msx/Gra.rom")
    # plik spoza katalogów DAT-ów (ToSort)
    assert h.dat_at(tmp_path / "ToSort/Gra.chd") is None
    assert not h.should_link(ni, tmp_path / "ToSort/Gra.chd")


def test_physical_only_flags_block_links(tmp_path):
    def rules(e):
        if e.name.endswith("(1G1R)"):
            return {"dedup_copies": False}
        if "ROMS" in str(e.target_dir):
            return {"dedup_copies": False}
        return {}
    h, ps2, _msx, ni, g1 = _world(tmp_path, rules)
    parent_file = tmp_path / "ROMS/ps2/Gra.chd"
    assert h.should_link(ni, parent_file)
    assert not h.should_link(g1, parent_file)       # dedup_copies=false
    # wymuszenie fizycznych: nie linkuje nawet do DAT-u wyżej tej platformy
    ps2b = _e(tmp_path, "Sony - PlayStation 2 (CD)", "ROMS/ps2cd")
    h.add(ps2b, rules)
    assert not h.should_link(ps2b, parent_file)
    # ale plik u rodzica i tak jest „wyżej" — nie wolno go zabrać
    assert h.above(ps2b, parent_file)


def test_platform_alias_from_rules(tmp_path):
    fbn = _e(tmp_path, "FinalBurn Neo - SNES Games", "FBNeo/snes")
    snes = _e(tmp_path, "Nintendo - Super Nintendo Entertainment System",
              "ROMS/snes")
    h = Hierarchy([snes, fbn], lambda e: (
        {"platform": "Nintendo - Super Nintendo Entertainment System"}
        if e is fbn else {}))
    assert h.should_link(fbn, tmp_path / "ROMS/snes/Gra.sfc")


def test_nested_target_dir_nearest_wins(tmp_path):
    outer = _e(tmp_path, "Sony - PlayStation 2 - Datfile", "ROMS/ps2")
    inner = _e(tmp_path, "Sony - PlayStation 2 (Demo)", "ROMS/ps2/demo")
    h = Hierarchy([outer, inner])
    assert h.dat_at(tmp_path / "ROMS/ps2/demo/x.chd").entry is inner
    assert h.dat_at(tmp_path / "ROMS/ps2/x.chd").entry is outer


def test_is_under():
    assert is_under(r"C:\A\b\c.txt", r"C:\a\B")
    assert is_under(r"C:\a\b", "C:\\a\\b\\")
    assert not is_under(r"C:\a\bc\x", r"C:\a\b")


def test_mutable_files_never_hardlinked(tmp_path):
    """0.6.93: pliki nadpisywane przez programy (gamelist.xml i jego kopia,
    .m3u.bak, .png.tmp) nigdy nie są łączone hardlinkiem — zapis przez jedną
    nazwę zmieniłby drugą."""
    from chd_buddy.core.hierarchy import linkable
    h, ps2, _msx, ni, _g1 = _world(tmp_path)
    d = tmp_path / "No-intro/ps2"
    assert not h.should_link(ni, d / "gamelist.xml")
    assert not h.should_link(ni, d / "Gra.chd", at=d / "gamelist.xml.backup1")
    assert not h.should_link(ni, d / "x.png", at=d / "x.png.tmp")
    assert h.should_link(ni, d / "x.png", at=d / "y.png")
    for n in ("a.m3u.2025-06-10.bak", "save.srm", "Gra.state1", "es.cfg"):
        assert not linkable(n), n
    for n in ("Gra.chd", "gra.zip", "Gra (Track 1).bin", "font.ttf", "v.mp4"):
        assert linkable(n), n
