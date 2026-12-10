"""Konwersja ze źródła decyduje „link czy kopia" WYŁĄCZNIE z hierarchii DAT-ów
(ta sama reguła co rebuilder). Naprawa woła konwersję KATALOG PO KATALOGU —
mapa gotowych finałów (`finals`) jest współdzielona, więc dziecko w późniejszym
katalogu linkuje do pliku zrobionego przez rodzica wcześniej w tej naprawie."""
from __future__ import annotations

from pathlib import Path

from chd_buddy.core import folder_order as fo
from chd_buddy.core.convert import convert_from_source
from chd_buddy.core.datstore import DatStore
from chd_buddy.core.dirrules import DEFAULT_RULES, DirRules, apply_rule_targets
from chd_buddy.core.fileindex import FileIndex
from chd_buddy.core.hierarchy import Hierarchy
from chd_buddy.core.matcher import match_store
from tests.test_datcache import _write_dat

DATA = b"KARTRIDZ-NES" * 200
OTHER = b"INNA-GRA" * 200


def _run(tmp_path, monkeypatch, dats: dict, rules: dict | None = None):
    """dats: {"ROMS/nes.dat": (nazwa DAT, {gra: {rom: dane}})}; zwraca log."""
    import chd_buddy.core.scratch as sc
    monkeypatch.setattr(sc, "pick_scratch_root",
                        lambda need, prefer=None, log=None, fallback=None:
                        tmp_path)
    dat_root = tmp_path / "dats"; rom_root = tmp_path / "roms"
    tosort = tmp_path / "tosort"; tosort.mkdir()
    for rel, (name, games) in dats.items():
        _write_dat(dat_root / rel, name, games)
    fo.save_order(dat_root, {"": ["ROMS", "No-intro"]})
    # format w REGUŁACH katalogów (jak w programie) — apply_rule_targets i
    # konwersja widzą TEN SAM format (entry.store_format = jedno źródło)
    import json
    (dat_root / "_reguly.json").write_text(json.dumps(
        {"ROMS": {"format": "zip"}, "No-intro": {"format": "zip"}}),
        encoding="utf-8")
    (tosort / "zrodlo.nes").write_bytes(DATA)
    (tosort / "inna.nes").write_bytes(OTHER)
    idx = FileIndex(tmp_path / "idx.sqlite3"); idx.scan(tosort)
    entries = DatStore(dat_root, rom_root).discover()
    dr = DirRules(dat_root)
    apply_rule_targets(entries, dr, rom_root)
    reports = match_store(entries, idx)

    def rules_fn(e):
        r = dict(DEFAULT_RULES); r["format"] = "zip"
        r.update((rules or {}).get(e.name, {}))
        return r

    hier = Hierarchy(entries, rules_fn)
    finals: dict = {}
    logs: list = []
    for rep in reports:                       # jak naprawa: katalog po katalogu
        convert_from_source([rep], rules_fn, {"settings": None}, index=idx,
                            dry_run=True, log=logs.append, hierarchy=hier,
                            finals=finals)
    return logs


NES = "Nintendo - Nintendo Entertainment System"


def test_child_in_later_directory_links_to_parent(tmp_path, monkeypatch):
    logs = _run(tmp_path, monkeypatch, {
        "ROMS/nes.dat": (NES, {"Gra (USA)": {"Gra (USA).nes": DATA},
                               "Inna (USA)": {"Inna (USA).nes": OTHER}}),
        "No-intro/nes.dat": (NES + " (No-Intro)",
                             {"Gra (USA)": {"Gra (USA).nes": DATA}}),
    })
    links = [m for m in logs if "LINK(dziecko)" in m]
    assert len(links) == 1, logs
    assert "No-intro" in links[0] and "ROMS" in links[0].split(" -> ")[1]


def test_child_with_physical_override_does_not_link(tmp_path, monkeypatch):
    logs = _run(tmp_path, monkeypatch, {
        "ROMS/nes.dat": (NES, {"Gra (USA)": {"Gra (USA).nes": DATA},
                               "Inna (USA)": {"Inna (USA).nes": OTHER}}),
        "No-intro/nes.dat": (NES + " (No-Intro)",
                             {"Gra (USA)": {"Gra (USA).nes": DATA}}),
    }, rules={NES + " (No-Intro)": {"dedup_copies": False}})
    assert not any("LINK(dziecko)" in m for m in logs), logs


def test_same_collection_duplicate_is_linked(tmp_path, monkeypatch):
    """0.6.93: duplikat treści w tej samej kolekcji = hardlink (gotowy plik
    po konwersji, nie luźne źródło)."""
    logs = _run(tmp_path, monkeypatch, {
        "ROMS/nes.dat": (NES, {"Gra (USA)": {"Gra (USA).nes": DATA},
                               "Gra (Europe)": {"Gra (Europe).nes": DATA}}),
    })
    assert any("LINK(dziecko)" in m for m in logs), logs


def test_other_platform_same_content_is_linked(tmp_path, monkeypatch):
    """0.6.93: o linku decyduje hierarchia + treść, nie nazwa platformy —
    te same dane w DAT-cie niżej (inna „platforma") = link do rodzica."""
    logs = _run(tmp_path, monkeypatch, {
        "ROMS/nes.dat": (NES, {"Gra (USA)": {"Gra (USA).nes": DATA}}),
        "No-intro/fds.dat": ("Nintendo - Family Computer Disk System",
                             {"Gra (Japan)": {"Gra (Japan).nes": DATA}}),
    })
    assert any("LINK(dziecko)" in m for m in logs), logs
