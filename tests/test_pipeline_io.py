"""Potok konwersji/odbudowy bez zbędnego I/O na NAS: sumy ze scratchu (RAM)
przed wysyłką, kopia CHD lokalnie przed ekstrakcją, SHA-1 obrazu w locie."""
from __future__ import annotations

import hashlib
import types
from pathlib import Path

from chd_buddy.core import chdrebuild, convert, imageops


def test_bin_to_iso_2352_chunked_with_hash(tmp_path):
    # 5 pełnych ramek + niepełna końcówka; chunk 2 → granice paczek w środku
    frames = [bytes([i]) * 16 + bytes([100 + i]) * 2048 + bytes([200]) * 288
              for i in range(5)]
    b = tmp_path / "a.bin"
    b.write_bytes(b"".join(frames) + b"x" * 100)
    iso = tmp_path / "a.iso"
    h = hashlib.sha1()
    imageops.bin_to_iso(b, 2352, iso, chunk_sectors=2, hasher=h)
    want = b"".join(bytes([100 + i]) * 2048 for i in range(5))
    assert iso.read_bytes() == want
    assert h.hexdigest() == hashlib.sha1(want).hexdigest()


def test_bin_to_iso_2048_hash(tmp_path):
    b = tmp_path / "a.bin"
    b.write_bytes(b"q" * 2048 * 3)
    h = hashlib.sha1()
    imageops.bin_to_iso(b, 2048, tmp_path / "a.iso", chunk_sectors=2, hasher=h)
    assert h.hexdigest() == hashlib.sha1(b"q" * 2048 * 3).hexdigest()


def test_hash_then_place_hashes_ram_copy_not_target(tmp_path, monkeypatch):
    built = tmp_path / "ram" / "g.chd"
    built.parent.mkdir()
    built.write_bytes(b"DATA" * 1000)
    final = tmp_path / "nas" / "g.chd"
    final.parent.mkdir()
    seen = []
    real = convert.hash_file

    def spy(p):
        seen.append(Path(p))
        return real(p)
    monkeypatch.setattr(convert, "hash_file", spy)
    sums = convert._hash_then_place(built, final)
    assert seen == [built]                          # NIE czytamy finału z NAS
    assert final.read_bytes() == b"DATA" * 1000
    assert sums[2] == hashlib.sha1(b"DATA" * 1000).hexdigest()


def test_hash_then_place_size_mismatch_is_unconfirmed(tmp_path, monkeypatch):
    built = tmp_path / "g.chd"
    built.write_bytes(b"x" * 100)
    final = tmp_path / "out" / "g.chd"
    final.parent.mkdir()

    def short_place(new, dst, detail=None, label=""):
        dst.write_bytes(b"x" * 50)                  # „urwana" wysyłka
        Path(new).unlink()
    monkeypatch.setattr(convert, "_place_cross", short_place)
    assert convert._hash_then_place(built, final) == ("", "", "")


def test_local_source_copies_and_drop(tmp_path):
    nas = tmp_path / "nas" / "g.chd"
    nas.parent.mkdir()
    nas.write_bytes(b"CHD" * 100)
    tmp = tmp_path / "ram"
    tmp.mkdir()
    src = chdrebuild._local_source(nas, tmp, None, lambda m: None)
    assert src.parent == tmp and src.read_bytes() == b"CHD" * 100
    chdrebuild._drop_local(src, nas)
    assert not src.exists() and nas.exists()       # oryginał NIETKNIĘTY


def test_prep_dvd_extracts_from_local_copy_and_frees_raw(tmp_path):
    nas = tmp_path / "nas" / "Gra.chd"
    nas.parent.mkdir()
    nas.write_bytes(b"chd")
    tmp = tmp_path / "ram"
    tmp.mkdir()
    payload = b"z" * 2048 * 4
    used = []

    class FakeChd:
        def extract(self, cmd, src, raw, cancel_event=None, on_progress=None,
                    extra_args=None):
            used.append(Path(src))
            (raw.parent / "Gra.bin").write_bytes(payload)
            raw.write_text('FILE "Gra.bin" BINARY\n  TRACK 01 MODE1/2048\n')
            return types.SimpleNamespace(ok=True)

    rom = types.SimpleNamespace(name="Gra.iso",
                                sha1=hashlib.sha1(payload).hexdigest())
    iso, oc = chdrebuild._prep_dvd(nas, "Gra", rom, tmp, FakeChd(),
                                   lambda m: None, None)
    assert oc == "" and iso.read_bytes() == payload
    assert used and used[0].parent == tmp            # chdman czytał KOPIĘ lokalną
    assert not used[0].exists()                      # kopia usunięta po ekstrakcji
    assert not (tmp / "Gra.bin").exists()            # surowy bin zwolniony
    assert nas.exists()


def test_slot_dp_uses_chdman_signature():
    # chdman woła on_progress(pct, msg) — pasek dostaje LICZBY, nie tekst
    calls = []
    dp = chdrebuild._mk_slot_dp(lambda *a: calls.append(a), 5, "g.chd", "CHD")
    dp(42.7, "Compressing, 42.7% complete...")
    dp(-1.0, "Verifying")
    assert calls[0][:3] == (5, 42, 100) and "g.chd" in calls[0][3]
    assert calls[1][:3] == (5, 0, 0)
    assert all(isinstance(c[1], int) and isinstance(c[2], int) for c in calls)


def test_gather_slots_follow_build_slots():
    import threading as _t
    from chd_buddy.core.convert_pipeline import StagePipeline
    seen = []
    lock = _t.Lock()

    def gather(p):
        with lock:
            seen.append(p["_gather_slot"])
        return "g"

    pipe = StagePipeline(gather=gather, build=lambda p, g: "b",
                         upload=lambda p, b: "u", finalize=lambda p, r: None,
                         ordered=False, build_workers=4, gather_workers=3)
    for i in range(9):
        pipe.feed({"i": i}, cost=0)
    pipe.drain()
    pipe.close()
    assert seen and all(4 <= s < 7 for s in seen)   # za paskami kompresji 0..3


def test_gather_track_reports_progress(tmp_path):
    src = tmp_path / "t.bin"
    src.write_bytes(b"a" * 5000)
    rom = types.SimpleNamespace(name="t.bin", size=5000, crc="", md5="",
                                sha1=hashlib.sha1(b"a" * 5000).hexdigest())
    st = types.SimpleNamespace(rom=rom, source_path=str(src), member="")
    ram = tmp_path / "ram"
    ram.mkdir()
    prog = []
    got = convert._gather_track_to_ram(st, ram, lambda m: None,
                                       progress=lambda d, t, l: prog.append((d, t)))
    assert got is not None and prog and prog[-1] == (5000, 5000)


def test_prune_only_vacated_dirs(tmp_path):
    """Sprzątanie pustych katalogów rusza TYLKO katalogi opuszczone w tym
    przebiegu (bez os.walk całego drzewa) i idzie w górę, gdy się opróżniają."""
    from chd_buddy.core.fileindex import FileIndex
    from chd_buddy.core.rebuilder import Rebuilder
    root = tmp_path / "wii"
    (root / "Gra A" / "sub").mkdir(parents=True)
    (root / "Gra B").mkdir()                       # pusty, ale NIE ruszany
    (root / "Gra C").mkdir()
    (root / "Gra C" / "c.rvz").write_bytes(b"x")    # niepusty
    f = root / "Gra A" / "sub" / "a.rvz"
    f.write_bytes(b"a")
    idx = FileIndex(tmp_path / "i.sqlite3")
    f.unlink()
    idx.remove_path(f)                              # opuszczony: Gra A/sub
    idx.remove_path(root / "Gra C" / "gone.rvz")    # opuszczony, ale niepusty
    rb = Rebuilder.__new__(Rebuilder)
    rb.index, rb.dry_run, rb._cancel = idx, False, None
    rb._log = lambda m: None
    rb._phase = lambda *a: None
    rb._prune_empty_dirs(root)
    assert not (root / "Gra A").exists()           # sub i Gra A usunięte (w górę)
    assert (root / "Gra B").exists()               # nietknięty (nie opuszczony)
    assert (root / "Gra C" / "c.rvz").exists()
    assert root.exists()                           # korzeń nigdy
    assert idx.take_vacated_under(root) == []      # zapomniane po sprzątaniu


def test_pipeline_reports_active_builds():
    """Faza build dostaje liczbę kompresji trwających NAPRAWDĘ w chwili jej
    startu (z nią): sama → 1, startująca w trakcie innej → 2."""
    import threading as _t
    from chd_buddy.core.convert_pipeline import StagePipeline
    seen = {}
    both = _t.Barrier(2, timeout=5)

    def build(p, g):
        if p["i"] in (1, 2):
            both.wait()                         # 1 i 2 trwają RÓWNOCZEŚNIE
        seen[p["i"]] = p["_pipe_active"]
        return "b"

    pipe = StagePipeline(gather=lambda p: "g", build=build,
                         upload=lambda p, b: "u", finalize=lambda p, r: None,
                         ordered=False, build_workers=4)
    pipe.feed({"i": 0}, cost=0)
    pipe.drain()                                 # 0 — sama
    pipe.feed({"i": 1}, cost=0)
    pipe.feed({"i": 2}, cost=0)
    pipe.drain()
    pipe.close()
    assert seen[0] == 1
    # liczba ustalana przy STARCIE: pierwsza z pary rusza sama (1), druga
    # startuje w trakcie pierwszej (2) — działającemu chdman wątków nie zmienimy
    assert sorted((seen[1], seen[2])) == [1, 2]


def test_rb_build_threads_from_active(tmp_path, monkeypatch):
    """Przebudowa CHD: wątki chdman = pula // trwające kompresje."""
    import dataclasses
    from chd_buddy.core import fixer
    got = []

    def fake_create(chd, src, media, split, settings, **k):
        got.append(settings.threads)
        (split / (Path(src).stem + ".chd")).write_bytes(b"c")
        return types.SimpleNamespace(ok=True, message="")
    monkeypatch.setattr(fixer, "create_from_source", fake_create)

    @dataclasses.dataclass
    class S:
        threads: int = 2
    src = tmp_path / "g.iso"; src.write_bytes(b"i")
    for active, want in ((1, 8), (2, 4), (3, 2)):
        payload = {"kind": "dvd", "chd": object(), "split": tmp_path,
                   "settings": S(), "comp": None, "log": lambda m: None,
                   "detail": None, "chd_path": tmp_path / "g.chd",
                   "threads_pool": 8, "_pipe_active": active}
        chdrebuild._rb_build(payload, src)
    assert got == [8, 4, 2]


def test_copy_parallel_exact_and_progress(tmp_path):
    import os as _os
    from chd_buddy.core.fileops import copy_parallel
    data = _os.urandom(1000 * 1024 + 123)          # nieregularny rozmiar
    src = tmp_path / "s.bin"; src.write_bytes(data)
    dst = tmp_path / "d.bin"
    prog = []
    n = copy_parallel(src, dst, lambda d, t, l: prog.append((d, t)), "x",
                      workers=4, chunk=64 * 1024)
    assert n == len(data) and dst.read_bytes() == data
    assert max(d for d, _ in prog) == len(data)
    assert all(t == len(data) for _, t in prog)


def test_copy_parallel_short_read_raises(tmp_path, monkeypatch):
    """Urwany odczyt (NAS zniknął w połowie) = błąd, nie „udana" kopia."""
    import builtins
    import pytest
    from chd_buddy.core.fileops import copy_parallel
    src = tmp_path / "s.bin"; src.write_bytes(b"x" * 300_000)
    real_open = builtins.open

    class Short:
        def __init__(self, f): self.f = f
        def __enter__(self): return self
        def __exit__(self, *a): self.f.close()
        def seek(self, o): self.f.seek(o)
        def read(self, n): return self.f.read(n)[: n // 2]    # połowa danych

    def fake_open(p, mode="r", *a, **k):
        f = real_open(p, mode, *a, **k)
        return Short(f) if str(p) == str(src) and "r" in mode and "+" not in mode else f
    monkeypatch.setattr(builtins, "open", fake_open)
    with pytest.raises(OSError):
        copy_parallel(src, tmp_path / "d.bin", workers=3, chunk=50_000)


def test_copy_parallel_small_file_plain_copy(tmp_path):
    from chd_buddy.core.fileops import copy_parallel
    src = tmp_path / "s.bin"; src.write_bytes(b"abc")
    assert copy_parallel(src, tmp_path / "d.bin") == 3
    assert (tmp_path / "d.bin").read_bytes() == b"abc"


def test_rb_gather_only_copies_build_extracts(tmp_path, monkeypatch):
    """Etap POBIERANIA przebudowy tylko kopiuje CHD na RAM (łącze wolne od
    razu dla następnej gry); rozpakowanie robi etap PRZERÓBKI."""
    from chd_buddy.core import fixer
    nas = tmp_path / "nas" / "Gra.chd"; nas.parent.mkdir(); nas.write_bytes(b"chd")
    scr = tmp_path / "scr"; scr.mkdir()
    monkeypatch.setattr(chdrebuild, "_scratch_tmp", lambda *a, **k: scr)
    calls = []
    payload_iso = b"q" * 2048 * 2

    class FakeChd:
        def extract(self, cmd, src, raw, cancel_event=None, on_progress=None,
                    extra_args=None):
            calls.append("extract")
            (raw.parent / "Gra.bin").write_bytes(payload_iso)
            raw.write_text('FILE "Gra.bin" BINARY\n  TRACK 01 MODE1/2048\n')
            return types.SimpleNamespace(ok=True)

    def fake_create(chd, src, media, split, settings, **k):
        calls.append("create")
        (split / (Path(src).stem + ".chd")).write_bytes(b"new")
        return types.SimpleNamespace(ok=True, message="")
    monkeypatch.setattr(fixer, "create_from_source", fake_create)
    rom = types.SimpleNamespace(name="Gra.iso",
                                sha1=hashlib.sha1(payload_iso).hexdigest())
    p = {"kind": "dvd", "chd": FakeChd(), "chd_path": nas, "game_name": "Gra",
         "iso_rom": rom, "need": 1, "fallback": None, "log": lambda m: None,
         "detail": None, "settings": types.SimpleNamespace(threads=0),
         "comp": None}
    got = chdrebuild._rb_gather(p)
    assert got is not None and got.parent == scr and calls == []   # tylko kopia
    built = chdrebuild._rb_build(p, got)
    assert calls == ["extract", "create"] and built.read_bytes() == b"new"


def test_upload_is_sequential_not_parallel(tmp_path, monkeypatch):
    """Wysyłka (move między dyskami) — JEDEN strumień; równoległy zapis na NAS
    był ~50× wolniejszy (0,1 vs 5,4 MB/s)."""
    import os as _os
    from chd_buddy.core import fileops

    def boom(*a, **k):
        raise AssertionError("wysyłka nie może używać copy_parallel")
    monkeypatch.setattr(fileops, "copy_parallel", boom)
    real_replace = _os.replace
    first = {"done": False}

    def cross_device_once(s, d):
        if not first["done"]:
            first["done"] = True
            raise OSError(18, "cross-device")      # wymuś ścieżkę kopii
        return real_replace(s, d)
    monkeypatch.setattr(fileops.os, "replace", cross_device_once)
    src = tmp_path / "a.chd"; src.write_bytes(b"N" * 50_000)
    dst = tmp_path / "out" / "a.chd"
    fileops.move_with_progress(src, dst)
    assert dst.read_bytes() == b"N" * 50_000 and not src.exists()


def test_place_final_keeps_original_until_upload_completes(tmp_path, monkeypatch):
    """Nieudana wysyłka NIE może zostawić gry bez pliku — stary CHD zostaje."""
    import pytest
    from chd_buddy.core import fileops
    old = tmp_path / "nas" / "g.chd"; old.parent.mkdir(); old.write_bytes(b"OLD")
    new = tmp_path / "ram" / "g.chd"; new.parent.mkdir(); new.write_bytes(b"NEW")

    def failing(*a, **k):
        raise OSError(5, "zerwana wysyłka")
    monkeypatch.setattr(fileops, "move_with_progress", failing)
    import chd_buddy.core.netguard as ng
    monkeypatch.setattr(ng, "call", lambda fn, *a, **k: fn())
    with pytest.raises(OSError):
        chdrebuild._place_final(new, old)
    assert old.read_bytes() == b"OLD"               # oryginał nietknięty
    assert new.exists()


def _cross_device_once(monkeypatch, fileops):
    import os as _os
    real_replace = _os.replace
    first = {"done": False}

    def fake(s, d):
        if not first["done"]:
            first["done"] = True
            raise OSError(18, "cross-device")
        return real_replace(s, d)
    monkeypatch.setattr(fileops.os, "replace", fake)


def test_upload_uses_robocopy_for_big_files(tmp_path, monkeypatch):
    """Duży plik między dyskami → robocopy (najszybsza wysyłka na NAS: 12–13 vs
    ~11 MB/s w Pythonie). Źródło nietknięte do końca, katalog pomocniczy
    sprzątnięty, postęp dochodzi do 100%."""
    import os as _os
    import pytest
    from chd_buddy.core import fileops
    if fileops._robocopy_exe() is None:
        pytest.skip("brak robocopy (nie Windows)")
    monkeypatch.setattr(fileops, "ROBOCOPY_MIN", 1024)
    used = {"n": 0}
    real = fileops.robocopy_upload

    def spy(*a, **k):
        used["n"] += 1
        return real(*a, **k)
    monkeypatch.setattr(fileops, "robocopy_upload", spy)
    _cross_device_once(monkeypatch, fileops)
    data = _os.urandom(3 * 1024 * 1024 + 7)
    src = tmp_path / "ram" / "Gra (Europe).chd"; src.parent.mkdir()
    src.write_bytes(data)
    dst = tmp_path / "nas" / "psx" / "Gra (Europe).chd"
    calls = []
    fileops.move_with_progress(src, dst, on_progress=lambda d, t, s: calls.append((d, t)))
    assert used["n"] == 1
    assert dst.read_bytes() == data and not src.exists()
    assert list(src.parent.iterdir()) == []                 # bez .rh_upload_*
    assert [p.name for p in dst.parent.iterdir()] == [dst.name]   # bez tmp
    assert calls[-1] == (len(data), len(data))


def test_upload_falls_back_to_python_when_robocopy_fails(tmp_path, monkeypatch):
    from chd_buddy.core import fileops
    monkeypatch.setattr(fileops, "ROBOCOPY_MIN", 1024)
    monkeypatch.setattr(fileops, "_robocopy_exe", lambda: "robocopy.exe")

    def fail(src, tmp, *a, **k):
        from pathlib import Path
        Path(tmp).write_bytes(b"polowa")            # niepełny tmp po błędzie
        raise OSError("robocopy kod 16")
    monkeypatch.setattr(fileops, "robocopy_upload", fail)
    chunks = []
    real_copy = fileops.copy_with_progress

    def spy_copy(*a, **k):
        chunks.append(k.get("chunk"))
        return real_copy(*a, **k)
    monkeypatch.setattr(fileops, "copy_with_progress", spy_copy)
    _cross_device_once(monkeypatch, fileops)
    src = tmp_path / "a.chd"; src.write_bytes(b"Z" * 5000)
    dst = tmp_path / "out" / "a.chd"
    fileops.move_with_progress(src, dst)
    assert dst.read_bytes() == b"Z" * 5000 and not src.exists()
    assert chunks == [fileops.UPLOAD_CHUNK]         # 1 strumień, blok 64 MB
