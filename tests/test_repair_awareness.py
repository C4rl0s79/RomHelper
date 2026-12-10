"""ŚWIADOMOŚĆ NAPRAWY: to, co naprawa zrobiła (także PRZERWANA), jest w indeksie
i stan „do naprawy" liczy się z indeksu BEZ skanu plików. Po restarcie
wystarczy „Napraw" — ani skan, ani „Znajdź naprawy" nie są potrzebne."""
from __future__ import annotations

import json
import threading
from pathlib import Path

from chd_buddy.core import datcache
from chd_buddy.core.datstore import DatStore
from chd_buddy.core.fileindex import FileIndex
from chd_buddy.core.matcher import RomState, match_reports
from chd_buddy.core.repair import RepairOptions, repair_collection
from chd_buddy.core.settings import Settings
from tests.test_rebuilder import _write_dat

GAMES = [f"Gra {i} (USA)" for i in range(4)]


def _world(tmp_path: Path):
    dats = tmp_path / "dats"; roms = tmp_path / "roms"; tosort = tmp_path / "ToSort"
    tosort.mkdir()
    data = {g: (g.encode() + b"-RVZ-") * 3000 for g in GAMES}
    _write_dat(dats / "ROMS" / "gc.dat", "Nintendo - GameCube - NKit RVZ",
               {g: {f"{g}.rvz": data[g]} for g in GAMES})
    (dats / "_reguly.json").write_text(json.dumps({"ROMS": {"format": "auto"}}),
                                      encoding="utf-8")
    ents = DatStore(dats, roms, use_cache=False).discover()
    tdir = ents[0].target_dir
    for g in GAMES:                          # wszystkie w podfolderach → do naprawy
        f = tdir / g / f"{g}.rvz"
        f.parent.mkdir(parents=True); f.write_bytes(data[g])
    st = Settings(dat_root=str(dats), rom_root=str(roms), tosort_dir=str(tosort),
                  ramdisk_enabled=False)
    opts = dict(dats=str(dats), roms=str(roms), tosort=str(tosort),
                tosorts=[str(tosort)])
    return dats, roms, st, opts, tdir


def _to_fix(dats, roms, idx) -> int:
    """Liczba gier „do naprawy" policzona WYŁĄCZNIE z indeksu (jak GUI po
    naprawie i po starcie ze znacznikiem nieaktualnego stanu)."""
    ents = DatStore(dats, roms, use_cache=False).discover()
    from chd_buddy.core.dirrules import DirRules, apply_rule_targets
    apply_rule_targets(ents, DirRules(dats), roms)
    reps = match_reports(ents, idx, build_cache=True, drop_cache=True)
    return sum(r.game_stats()[2] for r in reps)


def test_stale_marker_set_by_repair_start_cleared_by_saved_state(tmp_path):
    d = tmp_path / "report_states"
    assert not datcache.report_states_stale(d)
    datcache.mark_report_states_stale(d)
    assert datcache.report_states_stale(d)
    datcache.save_report_states([], path=d)          # stan przeliczony z indeksu
    assert not datcache.report_states_stale(d)


def test_cancelled_repair_is_remembered_without_scan(tmp_path, monkeypatch):
    """Przerwana naprawa: zrobione gry są w indeksie → stan z indeksu (bez
    skanu) ich NIE liczy do naprawy; kolejne „Napraw" robi tylko resztę."""
    dats, roms, st, opts, tdir = _world(tmp_path)
    cancel = threading.Event()
    done = []

    def log(m):                        # przerwij po PIERWSZEJ naprawionej grze
        if m.startswith("NAZWA"):
            done.append(m)
            cancel.set()

    with FileIndex(tmp_path / "idx.sqlite3") as idx:
        idx.scan(roms)
        assert _to_fix(dats, roms, idx) == len(GAMES)
        stats = repair_collection(RepairOptions(**opts, dry=False), st, None, idx,
                                  log=log, cancel=cancel)
        assert stats.cancelled and 1 <= stats.renamed < len(GAMES)
        fixed = stats.renamed
        # BEZ skanu: indeks już wie, co naprawiono
        assert _to_fix(dats, roms, idx) == len(GAMES) - fixed

    # „restart programu": nowy uchwyt indeksu, nadal bez skanu
    with FileIndex(tmp_path / "idx.sqlite3") as idx:
        assert _to_fix(dats, roms, idx) == len(GAMES) - fixed
        logs: list = []
        stats2 = repair_collection(RepairOptions(**opts, dry=False), st, None, idx,
                                   log=logs.append)
        assert not stats2.cancelled
        assert stats2.renamed == len(GAMES) - fixed     # TYLKO reszta
        assert _to_fix(dats, roms, idx) == 0
    for g in GAMES:
        assert (tdir / f"{g}.rvz").is_file()


def test_preview_returns_current_state_for_gui(tmp_path):
    """„Znajdź naprawy" (podgląd) oddaje raporty = aktualny stan (GUI odświeża
    nimi liczby); prawdziwa naprawa nie (GUI przelicza stan z indeksu PO niej)."""
    dats, roms, st, opts, _ = _world(tmp_path)
    with FileIndex(tmp_path / "idx.sqlite3") as idx:
        idx.scan(roms)
        prev = repair_collection(RepairOptions(**opts, dry=True), st, None, idx)
        assert prev.reports is not None
        assert sum(r.game_stats()[2] for r in prev.reports) == len(GAMES)
        real = repair_collection(RepairOptions(**opts, dry=False), st, None, idx)
        assert real.reports is None


def test_mark_game_fixed_live_event_without_rematch():
    """Stan NA ŻYWO (jak RomVault): po udanej operacji ROM-y gry → HAVE,
    zdarzenie do okna; braki (MISSING) zostają; inne gry nietknięte."""
    import pytest
    pytest.importorskip("PySide6")
    from types import SimpleNamespace
    from chd_buddy.core.matcher import RomState
    from chd_buddy.core.rebuilder import Rebuilder
    from chd_buddy.ui.suite_window import _game_cat

    def st(game, name, state, via_chd=False):
        return SimpleNamespace(game=game, rom=SimpleNamespace(name=name),
                               state=state, via_chd=via_chd,
                               canonical_path=f"R/{game}.chd",
                               bad_container=False)
    rep = SimpleNamespace(entry=object(), statuses=[
        st("A", "a.bin", RomState.ELSEWHERE, True),
        st("A", "a.cue", RomState.WRONG_NAME, True),
        st("B", "b.bin", RomState.ELSEWHERE),
        st("C", "c.bin", RomState.MISSING)])
    rb = object.__new__(Rebuilder)
    rb.dry_run = False
    got = []
    rb.on_game_fixed = lambda e, g: got.append(g)
    rb.mark_game_fixed(rep, "A")
    rb.mark_game_fixed(rep, "C")
    assert got == ["A"]
    assert [x.state for x in rep.statuses] == [
        RomState.HAVE_CHD, RomState.HAVE_CHD, RomState.ELSEWHERE,
        RomState.MISSING]
    assert _game_cat([RomState.HAVE_CHD, RomState.HAVE]) == "c"
    assert _game_cat([RomState.HAVE, RomState.ELSEWHERE]) == "f"
    assert _game_cat([RomState.HAVE, RomState.MISSING]) == "m"
    rb.dry_run = True                       # podgląd niczego nie przestawia
    rb.mark_game_fixed(rep, "B")
    assert rep.statuses[2].state == RomState.ELSEWHERE
