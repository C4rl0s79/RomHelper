"""Drzewo DAT-ów: reguła `skip` zapisywana TYLKO po kliknięciu pola DAT-u.

Regresja 0.6.82: „liczby na żywo" zmieniały tekst/kolor wiersza przy każdej
naprawionej grze → `itemChanged` → zapis `_reguly.json` na NAS w wątku okna
(zawieszenia; 29.09 przerwany zapis wyzerował plik)."""
from __future__ import annotations

import os
from types import SimpleNamespace

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

pytest.importorskip("PySide6")

from PySide6.QtCore import Qt  # noqa: E402
from PySide6.QtWidgets import QApplication, QTreeWidget, QTreeWidgetItem  # noqa: E402

from chd_buddy.core.datstore import DatEntry  # noqa: E402
from chd_buddy.core.matcher import RomState  # noqa: E402
from chd_buddy.ui import suite_window as sw  # noqa: E402


def _window(tmp_path, monkeypatch):
    app = QApplication.instance() or QApplication([])
    saves: list = []
    monkeypatch.setattr("chd_buddy.core.dirrules.save_rule",
                        lambda root, key, upd, **k: saves.append((key, upd)))
    entry = DatEntry(dat_path=tmp_path / "ps2.dat", name="Sony - PlayStation 2",
                     target_dir=tmp_path / "ps2")
    tree = QTreeWidget()
    tree.setColumnCount(5)
    item = QTreeWidgetItem([entry.name, "2", "1", "1", "0"])
    tree.addTopLevelItem(item)
    w = SimpleNamespace(tree=tree, _filling=True, _log=lambda m: None,
                        row_dats=SimpleNamespace(path=str(tmp_path)))
    w._dat_key = lambda e: sw.SuiteWindow._dat_key(w, e)
    w._paint_dat_item = sw.SuiteWindow._paint_dat_item
    handler = lambda it, col: sw.SuiteWindow._on_tree_item_changed(w, it, col)
    tree.itemChanged.connect(handler)
    item.setData(0, Qt.ItemDataRole.UserRole, entry)
    item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
    item.setCheckState(0, Qt.CheckState.Checked)
    key = w._dat_key(entry)
    w._dat_checked = {key: True}
    w._dat_items = {key: (item, False)}
    w._dat_counts = {key: [2, 1, 1, 0]}
    w._saved_states = {key: {"G": {"g.iso": SimpleNamespace(
        state=RomState.ELSEWHERE)}}}
    w._filling = False                     # koniec „wypełniania" drzewa
    return app, w, item, key, saves


def test_live_counts_do_not_write_rules(tmp_path, monkeypatch):
    _app, w, item, key, saves = _window(tmp_path, monkeypatch)
    sw.SuiteWindow._on_live_game(w, key, "G", {"g.iso": RomState.HAVE})
    assert item.text(2) == "2" and item.text(3) == "0"    # liczby na żywo działają
    item.setText(1, "99")                                  # dowolna zmiana tekstu
    assert saves == []


def test_checkbox_click_writes_rule_once(tmp_path, monkeypatch):
    _app, w, item, key, saves = _window(tmp_path, monkeypatch)
    item.setCheckState(0, Qt.CheckState.Unchecked)         # „kliknięcie"
    assert saves == [("Sony - PlayStation 2", {"skip": True})]
    item.setCheckState(0, Qt.CheckState.Checked)
    assert saves[-1] == ("Sony - PlayStation 2", {"skip": False})
    assert len(saves) == 2                                 # bez podwójnego zapisu
