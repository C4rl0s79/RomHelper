"""Testy izolacji puli wątków QThreadPool w klasycznym oknie CHD (MainWindow).

Regresja BUG-02: MainWindow wywoływało `QThreadPool.globalInstance().setMaxThreadCount(1)`,
co trwale ograniczało globalną pulę współdzieloną z `SuiteWindow` i `IconPickDialog`.
"""
from __future__ import annotations

import os
import threading
import time

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

pytest.importorskip("PySide6")

from PySide6.QtCore import QRunnable, QThreadPool  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from chd_buddy.core.settings import Settings  # noqa: E402
from chd_buddy.ui.main_window import MainWindow  # noqa: E402


def _ensure_app() -> QApplication:
    return QApplication.instance() or QApplication([])


class _SleepRunnable(QRunnable):
    def __init__(self, delay: float, results: list[int], item: int) -> None:
        super().__init__()
        self._delay = delay
        self._results = results
        self._item = item

    def run(self) -> None:
        time.sleep(self._delay)
        self._results.append(self._item)


def test_main_window_does_not_clamp_global_pool():
    _ensure_app()
    global_pool = QThreadPool.globalInstance()
    if global_pool.maxThreadCount() < 2:
        global_pool.setMaxThreadCount(2)
    before = global_pool.maxThreadCount()

    win = MainWindow(Settings(chdman_path=""))
    try:
        assert win.pool is not global_pool
        assert win.pool.maxThreadCount() == 1
        assert global_pool.maxThreadCount() == before
    finally:
        win.close()


def test_global_pool_runs_parallel_after_main_window():
    _ensure_app()
    global_pool = QThreadPool.globalInstance()
    if global_pool.maxThreadCount() < 2:
        global_pool.setMaxThreadCount(2)

    win = MainWindow(Settings(chdman_path=""))
    try:
        results: list[int] = []
        t0 = time.perf_counter()
        global_pool.start(_SleepRunnable(0.15, results, 1))
        global_pool.start(_SleepRunnable(0.15, results, 2))
        assert global_pool.waitForDone(5000)
        elapsed = time.perf_counter() - t0
        assert sorted(results) == [1, 2]
        # Równoległe wykonanie zajmuje ~0,15 s (szeregowe zajęłoby >=0,30 s).
        assert elapsed < 0.27, f"Globalna pula wykonała zadania szeregowo ({elapsed:.3f}s)"
    finally:
        win.close()


def test_main_window_pool_is_sequential():
    _ensure_app()
    win = MainWindow(Settings(chdman_path=""))
    active = 0
    peak = 0
    lock = threading.Lock()
    order: list[int] = []

    class _Probe(QRunnable):
        def __init__(self, idx: int) -> None:
            super().__init__()
            self._idx = idx

        def run(self) -> None:
            nonlocal active, peak
            with lock:
                active += 1
                if active > peak:
                    peak = active
            time.sleep(0.05)
            with lock:
                order.append(self._idx)
                active -= 1

    try:
        win.pool.start(_Probe(1))
        win.pool.start(_Probe(2))
        assert win.pool.waitForDone(5000)
        assert peak == 1
        assert order == [1, 2]
    finally:
        win.close()


def test_main_window_missing_chdman_logs_warning_and_isolates_pool(tmp_path):
    _ensure_app()
    bad_bin = str(tmp_path / "nieistniejacy_chdman.exe")
    before = QThreadPool.globalInstance().maxThreadCount()
    win = MainWindow(Settings(chdman_path=bad_bin))
    try:
        assert win.chd is None
        assert "UWAGA:" in win.log.toPlainText()
        assert win.pool is not QThreadPool.globalInstance()
        assert QThreadPool.globalInstance().maxThreadCount() == before
    finally:
        win.close()


def test_repeated_open_close_and_cancel_active_worker():
    _ensure_app()
    global_pool = QThreadPool.globalInstance()
    before = global_pool.maxThreadCount()

    for _ in range(5):
        win = MainWindow(Settings(chdman_path=""))
        assert win.pool is not global_pool
        win.close()
        assert win.pool.activeThreadCount() == 0

    assert global_pool.maxThreadCount() == before

    win = MainWindow(Settings(chdman_path=""))
    started = threading.Event()
    saw_cancel = threading.Event()

    class _Cancellable(QRunnable):
        def run(self) -> None:
            started.set()
            if win.cancel_event.wait(timeout=2.0):
                saw_cancel.set()

    win.pool.start(_Cancellable())
    assert started.wait(timeout=2.0)
    win.close()
    assert win.cancel_event.is_set()
    assert saw_cancel.is_set()
    assert win.pool.activeThreadCount() == 0
