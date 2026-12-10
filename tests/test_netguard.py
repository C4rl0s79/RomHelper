"""Straż NAS: po zniknięciu dysku sieciowego praca CZEKA i wznawia się sama;
skan nie oznacza plików jako brakujące, gdy wolumin zniknął."""
from __future__ import annotations

import threading

import pytest

from chd_buddy.core import fileindex, netguard


@pytest.fixture(autouse=True)
def _fast(monkeypatch):
    monkeypatch.setattr(netguard, "POLL", 0.01)
    netguard.reset()
    yield
    netguard.reset()


def _flaky_alive(monkeypatch, down_checks: int):
    """alive() = False przez `down_checks` pierwszych zapytań, potem True."""
    calls = {"n": 0}

    def fake(path):
        calls["n"] += 1
        return calls["n"] > down_checks
    monkeypatch.setattr(netguard, "alive", fake)
    return calls


def test_call_waits_for_nas_and_retries(monkeypatch, tmp_path):
    logs: list = []
    netguard.configure([], log=logs.append)
    _flaky_alive(monkeypatch, down_checks=3)
    tries = {"n": 0}

    def op():
        tries["n"] += 1
        if tries["n"] == 1:
            raise OSError(0, "zerwane połączenie", None, 64)
        return "ok"
    assert netguard.call(op, tmp_path / "x") == "ok"
    assert tries["n"] == 2
    assert any("NAS niedostępny" in m for m in logs)
    assert any("znowu dostępny" in m for m in logs)


def test_call_cancelled_wait_raises(monkeypatch, tmp_path):
    monkeypatch.setattr(netguard, "alive", lambda p: False)
    cancel = threading.Event()
    cancel.set()

    def op():
        raise OSError(0, "brak sieci", None, 53)
    with pytest.raises(netguard.NasOffline):
        netguard.call(op, tmp_path / "x", cancel=cancel)


def test_non_network_error_passes_through(tmp_path):
    def op():
        raise FileNotFoundError("nie ma")
    with pytest.raises(FileNotFoundError):
        netguard.call(op, tmp_path / "x")


def test_dead_at_start_volume_not_watched(monkeypatch):
    """Wolumin martwy już przy starcie nie wstrzymuje checkpointów."""
    monkeypatch.setattr(netguard, "alive", lambda p: False)
    netguard.configure([r"Q:\nie_ma"])
    monkeypatch.setattr(netguard, "CHECK_EVERY", 0.0)
    assert netguard.checkpoint() is True


def test_scan_keeps_files_when_volume_gone(monkeypatch, tmp_path):
    root = tmp_path / "roms"
    (root / "sub").mkdir(parents=True)
    (root / "sub" / "a.bin").write_bytes(b"A" * 10)
    (root / "b.bin").write_bytes(b"B" * 10)
    idx = fileindex.FileIndex(tmp_path / "idx.sqlite3")
    idx.scan(root, full=True)
    assert len(idx.all_under(root)) == 2
    # NAS „znika": scandir podkatalogu pada, wolumin nie odpowiada, user
    # przerywa czekanie → skan przerwany, NIC nie oznaczone jako brak
    real_scandir = fileindex.os.scandir

    def dead_scandir(d):
        if str(d).endswith("sub"):
            raise OSError(0, "sieć", None, 64)
        return real_scandir(d)
    monkeypatch.setattr(fileindex.os, "scandir", dead_scandir)
    monkeypatch.setattr(netguard, "alive", lambda p: False)
    logs: list = []
    cancel = threading.Event()
    threading.Timer(0.3, cancel.set).start()      # user przerywa W TRAKCIE czekania
    st = idx.scan(root, cancel=cancel, log=logs.append)
    assert st.cancelled
    assert len(idx.all_under(root)) == 2          # a.bin nadal „jest"
    assert idx.lookup(root / "sub" / "a.bin")["missing"] == 0


def test_find_dats_single_walk(tmp_path):
    """Wyszukiwanie DAT-ów: rekurencyjnie, tylko pliki *.dat (bez katalogów
    o nazwie *.dat), posortowane — jak dawne rglob+is_file."""
    from chd_buddy.core.datstore import _find_dats
    (tmp_path / "a" / "b").mkdir(parents=True)
    (tmp_path / "a" / "x.dat").write_text("x")
    (tmp_path / "a" / "b" / "Y.DAT").write_text("y")
    (tmp_path / "a" / "b" / "z.txt").write_text("z")
    (tmp_path / "katalog.dat").mkdir()
    got = [p.relative_to(tmp_path).as_posix() for p in _find_dats(tmp_path)]
    assert got == ["a/b/Y.DAT", "a/x.dat"]


def test_watchdog_names_function_in_worker_thread(monkeypatch):
    """Strażnik ciszy pokazuje funkcję programu, w której stoi wątek roboczy
    (także gdy ścieżka modułu jest względna, jak w exe)."""
    import time
    from chd_buddy.core import watchdog
    monkeypatch.setattr(netguard, "alive", lambda p: False)
    cancel = threading.Event()
    t = threading.Thread(target=netguard.wait_until_back,
                         args=([r"Q:\nas"],), kwargs={"cancel": cancel})
    t.start()
    time.sleep(0.3)
    try:
        where = watchdog.describe_threads()
    finally:
        cancel.set()
        t.join()
    assert any("wait_until_back" in w and "netguard.py" in w for w in where)


def test_dir_exists_lists_parent_once(tmp_path, monkeypatch):
    """Istnienie kandydatów z jednego listingu rodzica (cache), wielkość liter
    bez znaczenia, brak rodzica = brak dziecka."""
    from chd_buddy.core import dirrules
    (tmp_path / "ps2").mkdir()
    (tmp_path / "psx").mkdir()
    (tmp_path / "plik.txt").write_text("x")
    calls = {"n": 0}
    real = dirrules.os.scandir

    def counting(p):
        calls["n"] += 1
        return real(p)
    monkeypatch.setattr(dirrules.os, "scandir", counting)
    d = dirrules.DirExists()
    assert d.is_dir(tmp_path / "PS2") and d.is_dir(tmp_path / "psx")
    assert not d.is_dir(tmp_path / "plik.txt")       # plik, nie katalog
    assert not d.is_dir(tmp_path / "gc")
    assert not d.is_dir(tmp_path / "brak" / "x")
    assert calls["n"] == 2                            # tmp_path + „brak"


def test_count_under_from_index(tmp_path):
    from chd_buddy.core.fileindex import FileIndex
    root = tmp_path / "r"
    (root / "a").mkdir(parents=True)
    (root / "b").mkdir()
    for n in ("a/1", "a/2", "b/3"):
        (root / n).write_bytes(b"x")
    idx = FileIndex(tmp_path / "idx.sqlite3")
    idx.scan(root)
    assert idx.count_under(root) == 3
    assert idx.count_under(root, skip=[root / "a"]) == 1
    assert idx.count_under(tmp_path / "inny") == 0
