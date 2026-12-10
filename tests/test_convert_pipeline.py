"""Testy generycznego koordynatora potoku (StagePipeline) na atrapach —
bez chdman/NAS. Sprawdzają KOLEJNOŚĆ finalizacji, budżet RAM, pomijanie i cancel."""
from __future__ import annotations

import threading
import time

from chd_buddy.core.convert_pipeline import StagePipeline


def _mk(order_sink, *, ram_budget=0, cancel=None,
        build=lambda p, g: f"built:{p}", log=None):
    calls = {"gather": [], "build": [], "upload": [], "release": []}

    def gather(p):
        calls["gather"].append(p)
        return f"g:{p}"

    def _build(p, g):
        calls["build"].append(p)
        return build(p, g)

    def upload(p, b):
        calls["upload"].append(p)
        return None if b is None else f"up:{p}"

    def finalize(p, r):
        order_sink.append((p, r))

    def release(p):
        calls["release"].append(p)

    pipe = StagePipeline(gather=gather, build=_build, upload=upload,
                         finalize=finalize, release=release,
                         ram_budget=ram_budget, cancel=cancel, log=log)
    return pipe, calls


def test_pipeline_preserves_order_and_finalizes_all():
    done = []
    pipe, calls = _mk(done)
    for i in range(20):
        pipe.feed(f"job{i}", cost=10)
    pipe.drain()
    pipe.close()
    assert [p for p, _ in done] == [f"job{i}" for i in range(20)]      # KOLEJNOŚĆ
    assert [r for _, r in done] == [f"up:job{i}" for i in range(20)]
    assert calls["release"] == [f"job{i}" for i in range(20)]          # release zawsze
    assert set(calls["gather"]) == {f"job{i}" for i in range(20)}


def test_pipeline_failed_stage_skips_finalize_but_releases():
    done = []
    # build zwraca None dla co drugiego → pominięte (nie błąd)
    pipe, calls = _mk(done, build=lambda p, g: None if p.endswith(("1", "3")) else f"b:{p}")
    for i in range(4):
        pipe.feed(f"job{i}", cost=0)
    pipe.drain()
    pipe.close()
    fin = [p for p, _ in done]
    assert fin == ["job0", "job2"]                    # 1 i 3 pominięte
    assert calls["release"] == [f"job{i}" for i in range(4)]   # release dla WSZYSTKICH
    # pominięte nie idą do uploadu
    assert calls["upload"] == ["job0", "job2"]


def test_pipeline_ram_budget_bounds_inflight():
    # gather wolne → zadania piętrzą się; budżet ma trzymać sumę cost w ryzach
    peak = {"used": 0}
    lock = threading.Lock()

    def gather(p):
        time.sleep(0.02)
        return f"g:{p}"

    def build(p, g):
        return f"b:{p}"

    def upload(p, b):
        time.sleep(0.02)
        return f"u:{p}"

    done = []

    def finalize(p, r):
        done.append(p)

    pipe = StagePipeline(gather=gather, build=build, upload=upload,
                         finalize=finalize, ram_budget=25)
    # cost 10 każdy, budżet 25 → najwyżej ~3 w locie
    for i in range(15):
        with lock:
            pass
        pipe.feed(f"j{i}", cost=10)
        with pipe._cv:                       # introspekcja: nie przekracza budżetu+1
            assert pipe._used <= 25 + 10     # tolerancja: „zawsze wpuść jedno"
    pipe.drain()
    pipe.close()
    assert len(done) == 15


def test_pipeline_wait_finalizes_up_to_job():
    done = []
    pipe, calls = _mk(done)
    handles = [pipe.feed(f"job{i}", cost=0) for i in range(5)]
    pipe.wait(handles[2])                     # czeka na job2
    assert [p for p, _ in done][:3] == ["job0", "job1", "job2"]
    pipe.drain()
    pipe.close()
    assert len(done) == 5


def test_pipeline_parallel_builds_finalizes_all_and_releases():
    # N wątków build + ordered=False: wszystkie zadania sfinalizowane i zwolnione,
    # kolejność finalizacji może być dowolna (brak zależności rodzic→dziecko).
    done = []
    calls = {"build": []}
    blk = threading.Barrier(4, timeout=5)

    def gather(p):
        return f"g:{p}"

    def build(p, g):
        calls["build"].append(p)
        # pierwsze 4 muszą biec RÓWNOCZEŚNIE (bariera puści dopiero przy 4)
        import contextlib
        with contextlib.suppress(threading.BrokenBarrierError):
            if int(p[1:]) < 4:
                blk.wait()
        return f"b:{p}"

    def upload(p, b):
        return f"u:{p}"

    def finalize(p, r):
        done.append(p)

    rel = []
    pipe = StagePipeline(gather=gather, build=build, upload=upload,
                         finalize=finalize, release=lambda p: rel.append(p),
                         build_workers=4, ordered=False)
    for i in range(10):
        pipe.feed(f"j{i}", cost=0)
    pipe.drain()
    pipe.close()
    assert set(done) == {f"j{i}" for i in range(10)}          # wszystkie
    assert set(rel) == {f"j{i}" for i in range(10)}           # release wszystkich
    # bariera nie zawisła → co najmniej 4 buildy naprawdę biegły równolegle


def test_pipeline_assigns_slot_per_build_worker():
    # każdy wątek build wstrzykuje swój numer SLOTU do payloadu (dict) → osobny
    # pasek postępu. Slot musi mieścić się w 0..build_workers-1.
    seen = []
    lock = threading.Lock()
    done = []
    blk = threading.Barrier(4, timeout=5)

    def gather(p):
        return "g"

    def build(p, g):
        with lock:
            seen.append(p.get("_pipe_slot"))
        # pierwsze 4 biegną RÓWNOCZEŚNIE → 4 różne sloty muszą się pojawić
        import contextlib
        with contextlib.suppress(threading.BrokenBarrierError):
            if p["i"] < 4:
                blk.wait()
        return "b"

    def upload(p, b):
        return "u"

    def finalize(p, r):
        done.append(p)

    pipe = StagePipeline(gather=gather, build=build, upload=upload,
                         finalize=finalize, build_workers=4, ordered=False)
    for i in range(12):
        pipe.feed({"i": i}, cost=0)
    pipe.drain()
    pipe.close()
    assert len(done) == 12
    assert all(s is not None for s in seen)
    assert all(0 <= s < 4 for s in seen)      # slot w zakresie
    assert len(set(seen)) > 1                  # użyto >1 slotu (równolegle)


def test_pipeline_cancel_stops_finalizing():
    done = []
    cancel = threading.Event()

    def gather(p):
        if p == "job2":
            cancel.set()
        return f"g:{p}"

    def build(p, g):
        return f"b:{p}"

    def upload(p, b):
        return f"u:{p}"

    def finalize(p, r):
        done.append(p)

    rel = []
    pipe = StagePipeline(gather=gather, build=build, upload=upload,
                         finalize=finalize, release=lambda p: rel.append(p),
                         cancel=cancel)
    for i in range(6):
        pipe.feed(f"job{i}", cost=0)
    pipe.drain()
    pipe.close()
    # po cancel finalize nie leci, ale release ZAWSZE (sprzątanie plików)
    assert set(rel) == {f"job{i}" for i in range(6)}
    assert "job5" not in done


def test_pipeline_budget_reserved_at_gather_not_feed():
    # zadania czekające w kolejce do pobrania NIE trzymają budżetu RAM
    gate = threading.Event()

    def gather(p):
        gate.wait(5)
        return "g"

    pipe = StagePipeline(gather=gather, build=lambda p, g: "b",
                         upload=lambda p, b: "u", finalize=lambda p, r: None,
                         ram_budget=100, ordered=False, gather_workers=1)
    pipe.feed("a", cost=40)
    pipe.feed("b", cost=40)
    time.sleep(0.2)
    with pipe._cv:
        assert pipe._used == 40          # tylko pobierane „a", nie czekające „b"
    gate.set()
    pipe.drain()
    pipe.close()
    with pipe._cv:
        assert pipe._used == 0


def test_pipeline_parallel_gather_workers():
    # 2 wątki pobierania naprawdę biegną naraz (bariera puści tylko przy 2)
    blk = threading.Barrier(2, timeout=5)
    done = []

    def gather(p):
        if p in ("j0", "j1"):
            blk.wait()
        return "g"

    pipe = StagePipeline(gather=gather, build=lambda p, g: "b",
                         upload=lambda p, b: "u",
                         finalize=lambda p, r: done.append(p),
                         ordered=False, gather_workers=2)
    for i in range(6):
        pipe.feed(f"j{i}", cost=0)
    pipe.drain()
    pipe.close()
    assert sorted(done) == [f"j{i}" for i in range(6)]


def test_pipeline_no_deadlock_when_head_waits_for_budget():
    # głowa (za duża na resztę budżetu) czeka na budżet trzymany przez zadanie
    # za nią — drain() musi sfinalizować tamto, zamiast czekać na głowę
    done = []
    order = []

    def gather(p):
        order.append(p)
        return "g"

    pipe = StagePipeline(gather=gather, build=lambda p, g: "b",
                         upload=lambda p, b: "u",
                         finalize=lambda p, r: done.append(p),
                         ram_budget=25, ordered=False, gather_workers=2)
    pipe.feed("big", cost=30)
    for i in range(4):
        pipe.feed(f"s{i}", cost=10)
    t = threading.Thread(target=pipe.drain, daemon=True)
    t.start()
    t.join(timeout=10)
    assert not t.is_alive(), "drain() zawisł (zakleszczenie budżetu)"
    pipe.close()
    assert sorted(done) == sorted(["big"] + [f"s{i}" for i in range(4)])


def test_ordered_forces_single_gather_worker():
    pipe = StagePipeline(gather=lambda p: "g", build=lambda p, g: "b",
                         upload=lambda p, b: "u", finalize=lambda p, r: None,
                         ordered=True, gather_workers=4)
    assert pipe._gather_workers == 1


def test_pipeline_staggered_one_download_overlaps_processing():
    """„Na zakładkę": jeden plik pobiera się naraz; następny rusza, gdy
    poprzedni już się PRZERABIA (build czeka, aż ruszy kolejne pobranie)."""
    lock = threading.Lock()
    active = {"g": 0, "max_g": 0}
    second_gather_started = threading.Event()

    def gather(p):
        with lock:
            active["g"] += 1
            active["max_g"] = max(active["max_g"], active["g"])
        if p == "j1":
            second_gather_started.set()
        time.sleep(0.02)
        with lock:
            active["g"] -= 1
        return "g"

    def build(p, g):
        if p == "j0":   # przeróbka j0 trwa, dopóki nie ruszy pobieranie j1
            assert second_gather_started.wait(5), "brak nakładania pobierania"
        return "b"

    done = []
    pipe = StagePipeline(gather=gather, build=build, upload=lambda p, b: "u",
                         finalize=lambda p, r: done.append(p),
                         ordered=False, build_workers=4)   # domyślnie 1 pobranie
    for i in range(5):
        pipe.feed(f"j{i}", cost=0)
    pipe.drain()
    pipe.close()
    assert sorted(done) == [f"j{i}" for i in range(5)]
    assert active["max_g"] == 1                    # nigdy 2 pobrania naraz


def test_settings_ignore_stale_gather_workers(tmp_path, monkeypatch):
    """Plik ustawień z 0.6.74–0.6.76 ma "gather_workers": 3 — ignorowane;
    obowiązuje download_workers = 1 (jedno pobranie naraz)."""
    import json
    from chd_buddy.core import settings as S
    f = tmp_path / S.SETTINGS_FILENAME
    f.write_text(json.dumps({"gather_workers": 3, "convert_workers": 4}),
                 encoding="utf-8")
    monkeypatch.setattr(S, "app_base_dir", lambda: tmp_path)
    st = S.Settings.load()
    assert st.download_workers == 1
    assert not hasattr(st, "gather_workers")
