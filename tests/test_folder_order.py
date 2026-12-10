"""Kolejność katalogów DAT-ów w drzewie = priorytet rodzic → dzieci."""
from __future__ import annotations

from pathlib import Path

from chd_buddy.core import folder_order as fo
from chd_buddy.core.datstore import DatStore
from chd_buddy.core.dirrules import DirRules, save_rule
from tests.test_rebuilder import _write_dat


def _world(tmp_path: Path):
    dat_root = tmp_path / "dats"
    rom_root = tmp_path / "roms"
    # różna treść DAT-ów — identyczne pliki DAT są scalane przy discover
    _write_dat(dat_root / "1G1R" / "a.dat", "Atari - Atari 2600 (Retool)",
               {"G": {"g.a26": b"x" * 40}})
    _write_dat(dat_root / "No-intro" / "b.dat", "Atari - Atari 2600 (No-Intro)",
               {"G": {"g.a26": b"x" * 40}, "H": {"h.a26": b"y" * 40}})
    _write_dat(dat_root / "ROMS" / "c.dat", "Atari - Atari 2600",
               {"G": {"g.a26": b"x" * 40}, "K": {"k.a26": b"z" * 40}})
    return dat_root, rom_root


def _folders(entries, dat_root):
    return [e.dat_path.parent.relative_to(dat_root).parts[0] for e in entries]


def test_migracja_rodzica_do_kolejnosci_i_kopii_fizycznych(tmp_path):
    """Wycofana reguła parent_priority: folder-rodzic trafia do _kolejnosc.json
    (zostaje na górze), a „zawsze fizycznie" przechodzi w dedup_copies=false."""
    import json
    dat_root, rom_root = _world(tmp_path)
    save_rule(dat_root, "ROMS", {"parent_priority": True, "format": "auto"})
    entries = DatStore(dat_root, rom_root, use_cache=False).discover()
    assert _folders(entries, dat_root)[0] == "ROMS"
    raw = json.loads((dat_root / "_reguly.json").read_text(encoding="utf-8"))
    assert raw["ROMS"] == {"format": "auto", "dedup_copies": False}
    assert fo._load_raw(dat_root)[""] == ["ROMS"]
    assert DirRules(dat_root).notice == ""          # jednorazowo


def test_przesuniecie_ustala_hierarchie_roms_noint_1g1r(tmp_path):
    dat_root, rom_root = _world(tmp_path)
    sib = ["1G1R", "No-intro", "ROMS"]
    # start alfabetyczny: 1G1R, No-intro, ROMS → ROMS dwa razy w górę
    assert fo.move_folder(dat_root, "ROMS", -1, sib)
    assert fo.move_folder(dat_root, "ROMS", -1, sib)
    # No-intro nad 1G1R
    assert fo.move_folder(dat_root, "No-intro", -1, sib)
    entries = DatStore(dat_root, rom_root, use_cache=False).discover()
    assert _folders(entries, dat_root) == ["ROMS", "No-intro", "1G1R"]
    # wielkość liter z drzewa zostaje w pliku
    assert fo._load_raw(dat_root)[""] == ["ROMS", "No-intro", "1G1R"]


def test_przesuniecie_poza_krawedz_nic_nie_zmienia(tmp_path):
    dat_root, _ = _world(tmp_path)
    assert fo.move_folder(dat_root, "1G1R", -1, ["1G1R", "No-intro", "ROMS"]) is False
    assert not (dat_root / fo.ORDER_FILENAME).exists()


def test_nowy_katalog_nie_przeskakuje_ustalonej_kolejnosci(tmp_path):
    dat_root, rom_root = _world(tmp_path)
    fo.save_order(dat_root, {"": ["ROMS", "No-intro", "1G1R"]})
    _write_dat(dat_root / "Aaa" / "d.dat", "Atari - Atari 2600 (Aaa)",
               {"G": {"g.a26": b"x" * 40}})
    entries = DatStore(dat_root, rom_root, use_cache=False).discover()
    assert _folders(entries, dat_root) == ["ROMS", "No-intro", "1G1R", "Aaa"]


def test_pierwsze_przesuniecie_startuje_od_widocznej_kolejnosci(tmp_path):
    """ROMS stoi na górze (zapisana kolejność) — przesunięcie No-intro w górę
    ma go postawić tuż POD ROMS, a nie nad nim."""
    dat_root, rom_root = _world(tmp_path)
    fo.save_order(dat_root, {"": ["ROMS"]})
    assert fo.move_folder(dat_root, "No-intro", -1, ["1G1R", "No-intro", "ROMS"])
    entries = DatStore(dat_root, rom_root, use_cache=False).discover()
    assert _folders(entries, dat_root) == ["ROMS", "No-intro", "1G1R"]
