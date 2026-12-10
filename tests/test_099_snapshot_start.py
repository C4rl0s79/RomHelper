"""0.6.99: start bez liczenia (model RomVaulta) — plik stanu kolekcji, gry DAT-ów
z lokalnego cache, indeks liczb, stan gier leniwie per DAT, start okna bez
`discover` i bez NAS."""
from __future__ import annotations

import os
from pathlib import Path
from types import SimpleNamespace

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest  # noqa: E402

import chd_buddy.core.datcache as dc  # noqa: E402
from chd_buddy.core import snapshot as snap  # noqa: E402
from chd_buddy.core.datstore import DatStore  # noqa: E402
from chd_buddy.core.fileindex import FileIndex  # noqa: E402
from chd_buddy.core.matcher import match_store  # noqa: E402
from chd_buddy.core.viewdata import dat_key, prepare_view  # noqa: E402
from tests.test_view_in_worker import _write_dat  # noqa: E402


@pytest.fixture
def app_dir(tmp_path, monkeypatch):
    d = tmp_path / "app"
    monkeypatch.setattr(dc, "report_cache_path", lambda: d / "report_states")
    monkeypatch.setattr(snap, "snapshot_path", lambda: d / "collection_state.pkl")
    cache = dc.DatParseCache(path=d / "dat_parse_cache")
    monkeypatch.setattr(dc, "_SHARED_PARSE_CACHE", cache)
    monkeypatch.setattr(dc, "cache_dir", lambda: d / "dat_parse_cache")
    return d


def _collection(tmp_path: Path):
    dat_root = tmp_path / "dats"
    rom_root = tmp_path / "roms"
    have = b"MAM" * 40
    _write_dat(dat_root / "a.dat", "System A",
               {"Gra 1": {"Gra 1.iso": have},
                "Gra 2": {"Gra 2.iso": b"NIE-MAM" * 40}})
    _write_dat(dat_root / "sub" / "b.dat", "System B",
               {"Gra B": {"Gra B.bin": b"B" * 64}})
    (rom_root / "System A").mkdir(parents=True)
    (rom_root / "System A" / "Gra 1.iso").write_bytes(have)
    idx = FileIndex(tmp_path / "idx.sqlite3")
    idx.scan(rom_root)
    entries = DatStore(dat_root, rom_root).discover()     # cache → app_dir
    for e in entries:
        e.arcade_format = "merged"
        e._fmt_applied = True
        e.store_format = "zip"
    return dat_root, rom_root, entries, match_store(entries, idx)


def test_snapshot_roundtrip_and_other_roots(tmp_path, app_dir):
    dat_root, rom_root, entries, _ = _collection(tmp_path)
    assert snap.save_snapshot(entries, dat_root, rom_root,
                              skip={dat_key(entries[0]): True},
                              tosort=[("T", True, "3")], order={"": ["sub"]},
                              failed=[dat_root / "x.dat"])
    s = snap.load_snapshot(dat_root, rom_root)
    assert [e.name for e in s.entries] == [e.name for e in entries]
    for a, b in zip(s.entries, entries):
        assert (a.dat_path, a.target_dir, a.store_format, a.subdir_per_game,
                a.meta, a.arcade_format, a._fmt_applied) == \
            (b.dat_path, b.target_dir, b.store_format, b.subdir_per_game,
             b.meta, b.arcade_format, b._fmt_applied)
        assert a.games == [] and a.game_count == len(b.games)
        assert a.rom_count == b.rom_count and a.cache_sig == b.cache_sig
    assert s.skip == {dat_key(entries[0]): True} and s.order == {"": ["sub"]}
    assert s.failed == [str(dat_root / "x.dat")]
    assert snap.load_snapshot(tmp_path / "inne", rom_root) is None
    snap.update_snapshot(skip={dat_key(entries[1]): True})
    assert snap.load_snapshot(dat_root, rom_root).skip == {
        dat_key(entries[0]): True, dat_key(entries[1]): True}


def test_entry_load_from_cache_without_dat_file(tmp_path, app_dir, monkeypatch):
    dat_root, rom_root, entries, _ = _collection(tmp_path)
    snap.save_snapshot(entries, dat_root, rom_root)
    s = snap.load_snapshot(dat_root, rom_root)
    import chd_buddy.core.datstore as ds

    def _no_parse(*a, **k):
        raise AssertionError("parse_dat (NAS) przy starcie z pliku stanu")
    monkeypatch.setattr(ds, "parse_dat", _no_parse)
    for e in s.entries:
        e.dat_path.unlink()            # NAS „niedostępny" — cache wystarcza
    for a, b in zip(s.entries, entries):
        assert [g.name for g in a.load().games] == [g.name for g in b.games]


def test_counts_index_and_lazy_states(tmp_path, app_dir, monkeypatch):
    dat_root, rom_root, entries, reports = _collection(tmp_path)
    dc.save_report_states(reports)
    keys = [dat_key(e) for e in entries]
    _, full = dc.load_report_states(known_keys=set(keys))
    _, counts = dc.load_counts(keys, build_missing=False)
    from chd_buddy.core.viewdata import counts_from_states
    assert counts == {k: counts_from_states(v) for k, v in full.items()}
    # filtrowanie po podzbiorze kluczy w SQLite bez pełnego odczytu payloadów
    assert dc.load_counts([keys[0]], build_missing=False)[1] == {keys[0]: counts[keys[0]]}
    assert dc.load_counts([], build_missing=False)[1] == {}
    assert dc.load_counts(keys)[1] == counts
    # LazyStates: wczytuje TYLKO pytany DAT
    seen: list = []
    real = dc.load_report_state
    monkeypatch.setattr(dc, "load_report_state",
                        lambda k, p=None: seen.append(k) or real(k, p))
    ls = dc.LazyStates(any_saved=True)
    assert ls.get(keys[0]) and seen == [keys[0]]
    ls.get(keys[0])
    assert seen == [keys[0]]                # drugi raz z pamięci
    assert bool(dc.LazyStates()) is False and bool(ls) is True


def test_prepare_view_writes_snapshot_and_no_full_state_load(tmp_path, app_dir,
                                                             monkeypatch):
    dat_root, rom_root, entries, reports = _collection(tmp_path)
    dc.save_report_states(reports)
    monkeypatch.setattr(dc, "load_report_states", lambda *a, **k: (_ for _ in ()).throw(
        AssertionError("pełny odczyt stanu wszystkich DAT-ów")))
    v = prepare_view(entries, dat_root=dat_root,
                     snapshot_roots=(dat_root, rom_root))
    a = [e for e in entries if e.dat_path.name == "a.dat"][0]
    assert v["counts"][dat_key(a)] == (2, 1, 0, 1)
    assert snap.load_snapshot(dat_root, rom_root) is not None


def test_window_starts_from_snapshot_without_discover(tmp_path, app_dir,
                                                      monkeypatch):
    pytest.importorskip("PySide6")
    from PySide6.QtWidgets import QApplication, QListWidget, QTreeWidget
    from chd_buddy.ui import suite_window as sw
    dat_root, rom_root, entries, reports = _collection(tmp_path)
    dc.save_report_states(reports)
    prepare_view(entries, dat_root=dat_root, snapshot_roots=(dat_root, rom_root))

    import chd_buddy.core.dirrules as dr
    import chd_buddy.core.folder_order as fo

    def _boom(name):
        def f(*a, **k):
            raise AssertionError(f"{name} przy starcie z pliku stanu")
        return f
    monkeypatch.setattr(DatStore, "discover", _boom("discover (NAS)"))
    monkeypatch.setattr(dr, "DirRules", _boom("DirRules (NAS)"))
    monkeypatch.setattr(fo, "load_order", _boom("_kolejnosc.json (NAS)"))
    monkeypatch.setattr(dc, "load_report_states", _boom("pełny stan"))
    app = QApplication.instance() or QApplication([])
    tree = QTreeWidget()
    tree.setColumnCount(5)
    logs: list = []
    w = SimpleNamespace(
        tree=tree, game_list=QListWidget(), rom_list=QListWidget(),
        row_dats=SimpleNamespace(path=str(dat_root)),
        row_roms=SimpleNamespace(path=str(rom_root)),
        settings=SimpleNamespace(tosort_dirs=[], ui_collapsed_groups=[]),
        _reports_by_id={}, _saved_states={}, _filling=False, _log=logs.append,
        _collection_load_dats=_boom("pełne wczytanie DAT-ów"))
    for name in ("_dat_key", "_group_parent", "_game_statuses_for",
                 "_game_states_for", "_fill_dats", "_start_games_loader",
                 "_wait_games"):
        setattr(w, name, getattr(sw.SuiteWindow, name).__get__(w))
    w._display_order = sw.SuiteWindow._display_order
    w._paint_dat_item = sw.SuiteWindow._paint_dat_item
    sw.SuiteWindow._startup_load(w)
    a = [e for e in w._entries if e.dat_path.name == "a.dat"][0]
    assert w._dat_counts[dat_key(a)] == [2, 1, 0, 1]
    assert any("Start z zapisanego stanu" in m for m in logs), logs
    w._wait_games()                          # gry doczytane w tle z cache
    assert all(e.games for e in w._entries)
