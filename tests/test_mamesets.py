"""Testy czystej logiki składania setów arcade (split/merged/non-merged)."""
from __future__ import annotations

from chd_buddy.core.datfile import DatGame, DatRom
from chd_buddy.core import mamesets as ms


def _rom(name, crc, merge=""):
    return DatRom(name=name, size=8192, crc=crc, sha1=crc * 5, merge=merge)


# Rodzic + klon (2 ROM-y współdzielone przez merge=, 1 unikalny) + BIOS + gra
# zależna od BIOS-u (romof=bios).
PARENT = DatGame(name="mario", roms=[
    _rom("p_shared_a", "aaaa"), _rom("p_shared_b", "bbbb"), _rom("p_only", "cccc")])
CLONE = DatGame(name="mariog", cloneof="mario", romof="mario", roms=[
    _rom("g_shared_a", "aaaa", merge="p_shared_a"),   # = p_shared_a (treść aaaa)
    _rom("g_shared_b", "bbbb", merge="p_shared_b"),
    _rom("g_only", "dddd")])                           # unikalny klona
BIOS = DatGame(name="pgm", isbios=True, roms=[_rom("pgm_bios", "eeee")])
GAME = DatGame(name="ddp2", romof="pgm", roms=[_rom("ddp2_prog", "ffff")])
GAMES = [PARENT, CLONE, BIOS, GAME]


def _names(roms):
    return sorted(r.name for r in roms)


def test_non_merged_each_set_full():
    plan = ms.plan_sets(GAMES, "non-merged")
    assert _names(plan["mario"]) == ["p_only", "p_shared_a", "p_shared_b"]
    # klon KOMPLETNY pod własnymi nazwami (także współdzielone)
    assert _names(plan["mariog"]) == ["g_only", "g_shared_a", "g_shared_b"]
    assert _names(plan["pgm"]) == ["pgm_bios"]
    assert _names(plan["ddp2"]) == ["ddp2_prog"]     # BIOS osobno, nie wtapiamy


def test_split_clone_only_unique():
    plan = ms.plan_sets(GAMES, "split")
    assert _names(plan["mario"]) == ["p_only", "p_shared_a", "p_shared_b"]
    assert _names(plan["mariog"]) == ["g_only"]       # tylko unikalny (bez merge=)
    assert _names(plan["pgm"]) == ["pgm_bios"]
    assert _names(plan["ddp2"]) == ["ddp2_prog"]


def test_merged_clone_folds_into_parent():
    plan = ms.plan_sets(GAMES, "merged")
    # rodzic + UNIKALNY ROM klona; współdzielone już są w rodzicu
    assert _names(plan["mario"]) == ["g_only", "p_only", "p_shared_a", "p_shared_b"]
    assert "mariog" not in plan                        # klon NIE ma własnego setu
    assert _names(plan["pgm"]) == ["pgm_bios"]
    assert not ms.set_exists(CLONE, GAMES, "merged")
    assert ms.set_exists(CLONE, GAMES, "split")
    assert ms.set_exists(PARENT, GAMES, "merged")


def test_orphan_clone_kept_standalone_in_merged():
    orphan = DatGame(name="xx", cloneof="nieobecny", roms=[_rom("x1", "9999")])
    plan = ms.plan_sets([orphan], "merged")
    assert _names(plan["xx"]) == ["x1"]               # nie gubimy danych


def test_normalize_format():
    assert ms.normalize_format("Non_Merged") == "non-merged"
    assert ms.normalize_format(None) == "non-merged"
    assert ms.normalize_format("split") == "split"
    assert ms.normalize_format("bzdura") == "non-merged"


def test_families_group_parent_clone_bios_separate():
    fam = ms.families(GAMES)
    assert sorted(fam["mario"], key=lambda g: g.name) == [CLONE, PARENT] \
        or {g.name for g in fam["mario"]} == {"mario", "mariog"}
    assert {g.name for g in fam["mario"]} == {"mario", "mariog"}  # rodzic+klon
    assert {g.name for g in fam["pgm"]} == {"pgm"}                # BIOS osobno
    assert {g.name for g in fam["ddp2"]} == {"ddp2"}              # zwykła gra
    assert ms.family_of(CLONE) == "mario"
    assert ms.family_of(PARENT) == "mario"
    assert ms.family_of(BIOS) == "pgm"


def test_orphan_clone_is_own_family():
    orphan = DatGame(name="xx", cloneof="nieobecny", roms=[_rom("x1", "9999")])
    fam = ms.families([orphan])
    assert {g.name for g in fam["xx"]} == {"xx"}
