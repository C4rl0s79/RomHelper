"""0.6.96: koniec operacji bez „Brak odpowiedzi".

Po skanie / podglądzie / naprawie / wczytaniu DAT-ów okno samo zapisywało i
wczytywało stan wszystkich DAT-ów (11 s), liczyło gry per DAT (1,4 s), czytało
reguły i ToSort z NAS i budowało indeks tłumaczeń — w wątku GUI. Teraz robi to
`core.viewdata.prepare_view` w wątku roboczym; okno tylko rysuje."""
from __future__ import annotations

import os
from pathlib import Path
from types import SimpleNamespace

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest  # noqa: E402

import chd_buddy.core.datcache as dc  # noqa: E402
from chd_buddy.core.datstore import DatStore  # noqa: E402
from chd_buddy.core.fileindex import FileIndex  # noqa: E402
from chd_buddy.core.matcher import game_stats_from_states, match_store  # noqa: E402
from chd_buddy.core.viewdata import (dat_counts, dat_key, live_view,  # noqa: E402
                                     prepare_view)



def _write_dat(path: Path, name: str, games: dict) -> None:
    import hashlib
    import zlib
    parts = ['<?xml version="1.0"?><datafile>',
             f"<header><name>{name}</name></header>"]
    for game, roms in games.items():
        parts.append(f'<game name="{game}">')
        for rn, c in roms.items():
            parts.append(f'<rom name="{rn}" size="{len(c)}" '
                         f'crc="{zlib.crc32(c) & 0xFFFFFFFF:08x}" '
                         f'sha1="{hashlib.sha1(c).hexdigest()}"/>')
        parts.append("</game>")
    parts.append("</datafile>")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(parts), encoding="utf-8")


def _collection(tmp_path: Path):
    dat_root = tmp_path / "dats"
    rom_root = tmp_path / "roms"
    have = b"MAM" * 40
    _write_dat(dat_root / "a.dat", "System A",
               {"Gra 1": {"Gra 1.iso": have},
                "Gra 2": {"Gra 2.iso": b"NIE-MAM" * 40}})
    _write_dat(dat_root / "b.dat", "System B",
               {"Gra B": {"Gra B.bin": b"B" * 64}})
    (rom_root / "System A").mkdir(parents=True)
    (rom_root / "System A" / "Gra 1.iso").write_bytes(have)
    tosort = tmp_path / "ToSort"
    tosort.mkdir()
    (tosort / "x.bin").write_bytes(b"x")
    (tosort / "y.bin").write_bytes(b"y")
    idx = FileIndex(tmp_path / "idx.sqlite3")
    idx.scan(rom_root)
    entries = DatStore(dat_root, rom_root).discover()
    return dat_root, rom_root, tosort, entries, match_store(entries, idx)


def _old_counts(entries, reports, states):
    """Dawne liczenie w oknie (`_game_states_for` + game_stats_from_states)."""
    by_id = {id(r.entry): r for r in reports}
    out = {}
    for e in entries:
        rep = by_id.get(id(e))
        if rep is not None:
            m: dict = {}
            for s in rep.statuses:
                m.setdefault(s.game, {})[s.rom.name.lower()] = s.state
        else:
            m = {g: {rn: s.state for rn, s in roms.items()}
                 for g, roms in (states.get(dat_key(e)) or {}).items()}
        if m:
            out[dat_key(e)] = game_stats_from_states(m)
    return out


@pytest.fixture
def states_dir(tmp_path, monkeypatch):
    d = tmp_path / "app" / "report_states"
    monkeypatch.setattr(dc, "report_cache_path", lambda: d)
    return d


def test_prepare_view_counts_match_old_window_logic(tmp_path, states_dir):
    dat_root, rom_root, tosort, entries, reports = _collection(tmp_path)
    v = prepare_view(entries, reports=reports, save=True, dat_root=dat_root,
                     tosort_dirs=[str(tosort)], rom_root=rom_root)
    assert v["counts"] == _old_counts(entries, reports, v["states"])
    a = [e for e in entries if e.dat_path.name == "a.dat"][0]
    assert v["counts"][dat_key(a)] == (2, 1, 0, 1)
    assert v["tosort"] == [(str(tosort), True, "2")]
    assert v["skip"] == {dat_key(e): False for e in entries}
    assert v["summary"][0] == len(reports)
    assert v["variant_index"] is not None and v["trans_store"] is not None
    # zapis w wątku (jak dawniej w oknie) — stan obu DAT-ów na dysku;
    # od 0.6.99 wczytywany LENIWIE per DAT (przy pierwszym użyciu)
    assert states_dir.is_dir()
    assert all(v["states"].get(dat_key(e)) for e in entries)


def test_prepare_view_keeps_state_of_dats_outside_report(tmp_path, states_dir):
    """Skan tylko części DAT-ów: pozostałe zachowują zapamiętany stan
    (save DOKŁADA do zapisanego) — liczby dla nich z zapisanego stanu."""
    dat_root, rom_root, tosort, entries, reports = _collection(tmp_path)
    prepare_view(entries, reports=reports, save=True, dat_root=dat_root)
    only_a = [r for r in reports if r.entry.dat_path.name == "a.dat"]
    v = prepare_view(entries, reports=only_a, save=True, dat_root=dat_root)
    b = [e for e in entries if e.dat_path.name == "b.dat"][0]
    assert v["counts"][dat_key(b)] == (1, 0, 0, 1)
    assert v["counts"] == _old_counts(entries, only_a, v["states"])


def test_prepare_view_without_reports_loads_saved(tmp_path, states_dir):
    """Po naprawie / wczytaniu DAT-ów: tylko odczyt stanu + liczby (bez
    tłumaczeń i bez zapisu)."""
    dat_root, rom_root, tosort, entries, reports = _collection(tmp_path)
    dc.save_report_states(reports)
    v = prepare_view(entries, dat_root=dat_root, tosort_dirs=[str(tosort)])
    assert v["counts"] == _old_counts(entries, [], v["states"])
    assert v["variant_index"] is None and v["summary"] is None
    # gotowy stan (wczytany już w zadaniu) — bez ponownego odczytu
    saved = dc.load_report_states(known_keys={dat_key(e) for e in entries})
    v2 = prepare_view(entries, saved=saved, dat_root=dat_root)
    assert v2["states"] is saved[1] and v2["counts"] == v["counts"]


def test_live_view_counts(tmp_path):
    dat_root, rom_root, tosort, entries, reports = _collection(tmp_path)
    states = dc.states_from_reports(reports)
    v = live_view(entries, states, dat_root, [str(tosort)])
    assert v["counts"] == dat_counts(entries, states)
    assert v["counts"] == _old_counts(entries, [], states)
    assert v["tosort"][0][2] == "2"


# ── okno: z widokiem NIE liczy niczego w wątku GUI ──────────────────────────

def _window(tmp_path, monkeypatch, entries, tosort):
    import pytest
    pytest.importorskip("PySide6")
    from PySide6.QtWidgets import QApplication, QListWidget, QTreeWidget
    from chd_buddy.ui import suite_window as sw
    app = QApplication.instance() or QApplication([])
    tree = QTreeWidget()
    tree.setColumnCount(5)
    w = SimpleNamespace(
        tree=tree, game_list=QListWidget(), rom_list=QListWidget(),
        row_dats=SimpleNamespace(path=str(tmp_path / "dats")),
        settings=SimpleNamespace(tosort_dirs=[str(tosort)],
                                 ui_collapsed_groups=[], rom_root=str(tmp_path)),
        _reports_by_id={}, _saved_states={}, _saved_at=None, _filling=False,
        _log=lambda m: None, _refresh_lang_filter=lambda: None)
    w._dat_key = lambda e: sw.SuiteWindow._dat_key(w, e)
    w._display_order = sw.SuiteWindow._display_order
    w._paint_dat_item = sw.SuiteWindow._paint_dat_item
    w._group_parent = lambda *a: sw.SuiteWindow._group_parent(w, *a)
    w._game_statuses_for = lambda e: sw.SuiteWindow._game_statuses_for(w, e)
    w._game_states_for = lambda e: sw.SuiteWindow._game_states_for(w, e)
    w._fill_dats = lambda *a, **k: sw.SuiteWindow._fill_dats(w, *a, **k)
    return app, sw, w


def _forbid_gui_work(monkeypatch):
    """Wszystko, co dawniej zamrażało okno — w wątku GUI zabronione."""
    import chd_buddy.core.dirrules as dr
    import chd_buddy.core.matcher as m
    import chd_buddy.core.translations as tr

    def _boom(name):
        def f(*a, **k):
            raise AssertionError(f"{name} w wątku okna")
        return f
    monkeypatch.setattr(dc, "load_report_states", _boom("load_report_states"))
    monkeypatch.setattr(dc, "save_report_states", _boom("save_report_states"))
    monkeypatch.setattr(m, "game_stats_from_states", _boom("liczenie gier"))
    monkeypatch.setattr(dr, "DirRules", _boom("DirRules (NAS)"))
    monkeypatch.setattr(tr, "build_variant_index", _boom("build_variant_index"))
    monkeypatch.setattr(Path, "iterdir", _boom("iterdir ToSort (NAS)"))


def test_fill_reports_with_view_does_no_work_on_gui(tmp_path, states_dir,
                                                    monkeypatch):
    dat_root, rom_root, tosort, entries, reports = _collection(tmp_path)
    view = prepare_view(entries, reports=reports, save=True, dat_root=dat_root,
                        tosort_dirs=[str(tosort)], rom_root=rom_root)
    _app, sw, w = _window(tmp_path, monkeypatch, entries, tosort)
    _forbid_gui_work(monkeypatch)
    sw.SuiteWindow._fill_reports(w, (entries, reports, view))
    a = [e for e in entries if e.dat_path.name == "a.dat"][0]
    assert w._dat_counts[dat_key(a)] == [2, 1, 0, 1]
    assert w._saved_states is view["states"]
    top = w.tree.topLevelItem(0)
    assert top.text(1) == "2"                       # licznik ToSort z widoku


def test_fill_dats_loaded_and_live_reload_with_view(tmp_path, states_dir,
                                                    monkeypatch):
    dat_root, rom_root, tosort, entries, reports = _collection(tmp_path)
    dc.save_report_states(reports)
    saved = dc.load_report_states(known_keys={dat_key(e) for e in entries})
    view = prepare_view(entries, saved=saved, dat_root=dat_root,
                        tosort_dirs=[str(tosort)])
    lv = live_view(entries, dc.states_from_reports(reports), dat_root,
                   [str(tosort)])
    _app, sw, w = _window(tmp_path, monkeypatch, entries, tosort)
    w._entries = entries
    _forbid_gui_work(monkeypatch)
    sw.SuiteWindow._fill_dats_loaded(w, (entries, saved, view))
    assert len(w._dat_counts) == 2
    sw.SuiteWindow._on_live_reload(w, lv)
    assert len(w._dat_counts) == 2
