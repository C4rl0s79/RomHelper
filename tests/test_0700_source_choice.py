"""0.7.00: dokładny zip gry przed wypakowaniem z większego zipa; plik innego
DAT-u jako hardlink zamiast kopii przez NAS; przepakowanie z innego miejsca
w etapie 2; koniec operacji bez pełnego GC."""
from __future__ import annotations

import gc
import zipfile
from pathlib import Path
from types import SimpleNamespace

from chd_buddy.core.datstore import DatStore
from chd_buddy.core.fileindex import FileIndex
from chd_buddy.core.linker import same_file
from chd_buddy.core.matcher import match_store
from chd_buddy.core.rebuilder import Rebuilder
from tests.test_rebuilder import _write_dat

GAME = b"DSI-GRA-00000000-" * 200


def _rules(e):
    from chd_buddy.core.dirrules import DEFAULT_RULES
    r = dict(DEFAULT_RULES)
    r["format"] = "zip"
    return r


def _zip(path: Path, members: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        for n, d in members.items():
            z.writestr(n, d)


def _world(tmp_path, exact: bool = True):
    """DAT „DSi (Digital)" chce zipa z jednym plikiem `00000000`; gra leży
    w zipie CDN (4 pliki — nadzbiór) i — opcjonalnie — dokładnie w 1G1R."""
    dat_root = tmp_path / "dats"; rom_root = tmp_path / "roms"
    _write_dat(dat_root / "noi" / "dsi.dat", "DSi Digital",
               {"Shapo (USA)": {"00000000": GAME}})
    _zip(rom_root / "other" / "DSi (CDN) (Decrypted)" / "Shapo (USA).zip",
         {"00000000": GAME, "titleKey.bin": b"K" * 16,
          "titlePass.txt": b"P" * 8, "tmd.1": b"T" * 300})
    if exact:
        _zip(rom_root / "other" / "DSi (Retool)" / "Shapo (USA).zip",
             {"00000000": GAME})
    idx = FileIndex(tmp_path / "idx.sqlite3")
    idx.scan(rom_root, full=True)
    entries = DatStore(dat_root, rom_root, use_cache=False).discover()
    for e in entries:
        e.store_format = "zip"
    return idx, entries, match_store(entries, idx)


def test_exact_zip_chosen_before_superset(tmp_path):
    idx, entries, reports = _world(tmp_path)
    (s,) = reports[0].statuses
    assert "DSi (Retool)" in s.source_path, s.source_path   # nie „(CDN)"
    assert not s.archive_superset


def test_superset_used_only_without_exact_copy(tmp_path):
    idx, entries, reports = _world(tmp_path, exact=False)
    (s,) = reports[0].statuses
    assert "(CDN)" in s.source_path and s.archive_superset


def test_other_dat_file_becomes_hardlink_not_copy(tmp_path):
    src = tmp_path / "a" / "g.zip"
    _zip(src, {"00000000": GAME})
    dest = tmp_path / "b" / "g.zip"
    with FileIndex(tmp_path / "idx.sqlite3") as idx:
        idx.scan(tmp_path, full=True)
        logs: list = []
        rb = Rebuilder(idx, dry_run=False, log=logs.append)
        assert rb._copy_keep(src, dest)
        assert same_file(src, dest) and rb.stats.linked == 1
        assert rb.stats.copied == 0
        assert any(m.startswith("LINK (hardlink") for m in logs), logs
        # DAT z wymuszeniem kopii fizycznych (dedup_copies=false) → kopia
        dest2 = tmp_path / "c" / "g.zip"
        rb._hier.node = lambda e: SimpleNamespace(physical_only=True)
        assert rb._copy_keep(src, dest2, entry=object())
        assert dest2.is_file() and not same_file(src, dest2)
        assert rb.stats.copied == 1


def test_stage1_defers_repack_from_other_place(tmp_path):
    idx, entries, reports = _world(tmp_path, exact=False)   # tylko nadzbiór
    logs: list = []
    rb = Rebuilder(idx, dry_run=True, log=logs.append)
    rb.defer_slow = True
    rb.run(reports, rules=_rules)
    assert not [m for m in logs if m.startswith("PRZEPAKUJ")], logs
    rb.defer_slow = False                    # etap 2 — ten sam przepis
    rb.run(reports, rules=_rules)
    assert [m for m in logs if m.startswith("PRZEPAKUJ")], logs


def test_long_operation_end_without_full_collect(monkeypatch):
    from chd_buddy.core import gcpause
    calls: list = []
    real = gc.collect

    def _rec(*a, **k):
        calls.append(a)
        return real(*a, **k)
    monkeypatch.setattr(gc, "collect", _rec)
    unfrozen: list = []
    monkeypatch.setattr(gc, "unfreeze", lambda: unfrozen.append(1))
    with gcpause.long_operation():
        _junk = [object() for _ in range(1000)]
    assert calls == [(1,)], calls                 # tylko młode pokolenia
    assert not unfrozen
    assert gc.get_freeze_count() > 0
