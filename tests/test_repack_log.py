"""0.6.93: przepakowanie ZIP widoczne — w logu cel, powód i „N z M plików",
a w trakcie pasek szczegółowy (strażnik ciszy nie zgłasza „bez postępu")."""
from __future__ import annotations

import zipfile
from pathlib import Path

from chd_buddy.core.convert import repack_zip
from chd_buddy.core.datstore import DatStore
from chd_buddy.core.fileindex import FileIndex
from chd_buddy.core.matcher import match_store
from chd_buddy.core.rebuilder import Rebuilder
from tests.test_rebuilder import _write_dat


def _rules(e):
    from chd_buddy.core.dirrules import DEFAULT_RULES
    r = dict(DEFAULT_RULES)
    r["format"] = "zip"
    return r


def _world(tmp_path, with_target: bool):
    dat_root = tmp_path / "dats"; rom_root = tmp_path / "roms"
    tosort = tmp_path / "ts"; tosort.mkdir()
    a1 = b"GRA-A-ROM-1" * 100; a2 = b"GRA-A-ROM-2" * 100
    _write_dat(dat_root / "sys" / "s.dat", "Sys",
               {"gra_a": {"a1.rom": a1, "a2.rom": a2}})
    with zipfile.ZipFile(tosort / "merged.zip", "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("a1.rom", a1); z.writestr("a2.rom", a2)
        z.writestr("clone/x1.rom", b"INNA" * 100)
    idx = FileIndex(tmp_path / "idx.sqlite3")
    if with_target:
        tdir = rom_root / "sys" / "Sys"; tdir.mkdir(parents=True)
        with zipfile.ZipFile(tdir / "gra_a.zip", "w") as z:
            z.writestr("a1.rom", a1)              # niekompletny cel
        idx.scan(rom_root)
    idx.scan(tosort, full=True)
    entries = DatStore(dat_root, rom_root).discover()
    for e in entries:
        e.store_format = "zip"
    return idx, entries, match_store(entries, idx)


def _repack_lines(logs):
    return [m for m in logs if m.startswith("PRZEPAKUJ")]


def test_log_says_target_reason_and_count_missing_game(tmp_path):
    idx, entries, reports = _world(tmp_path, with_target=False)
    dest = entries[0].target_dir / "gra_a.zip"
    for dry in (True, False):                     # podgląd i naprawa — ten sam tekst
        logs: list = []
        Rebuilder(idx, dry_run=dry, log=logs.append).run(reports, rules=_rules)
        (line,) = _repack_lines(logs)
        assert f"-> {dest} " in line, line        # PEŁNA ścieżka celu
        assert "2 z 3 plików źródła" in line, line
        assert f"gry brak w {dest.parent}" in line, line
    assert dest.is_file()


def test_log_says_replacing_incomplete_target(tmp_path):
    idx, entries, reports = _world(tmp_path, with_target=True)
    logs: list = []
    Rebuilder(idx, dry_run=False, log=logs.append).run(reports, rules=_rules)
    (line,) = _repack_lines(logs)
    assert "plik w celu niekompletny/zły — zastępuję" in line, line
    assert "2 z 3 plików źródła" in line, line


def test_rebuild_zip_reports_progress_per_member(tmp_path):
    idx, entries, reports = _world(tmp_path, with_target=False)
    seen: list = []
    Rebuilder(idx, dry_run=False, log=lambda m: None,
              detail=lambda d, t, lab: seen.append((d, t, lab))).run(
        reports, rules=_rules)
    labels = [lab for _, _, lab in seen]
    assert any(lab.startswith("przepakowuję gra_a.zip: a1.rom (1/2)") for lab in labels)
    assert any(lab.startswith("przepakowuję gra_a.zip: a2.rom (2/2)") for lab in labels)
    assert any(lab.startswith("indeksuję gra_a.zip") for lab in labels)
    # postęp bajtowy dochodzi do rozmiaru ROM-u
    assert (1100, 1100, "przepakowuję gra_a.zip: a1.rom (1/2)") in seen


def test_rebuild_zip_bad_content_leaves_no_target(tmp_path):
    from types import SimpleNamespace
    src = tmp_path / "src.zip"
    with zipfile.ZipFile(src, "w") as z:
        z.writestr("a.rom", b"DANE" * 50)
    with FileIndex(tmp_path / "i.sqlite3") as idx:
        idx.scan(tmp_path, full=True)
        rb = Rebuilder(idx, dry_run=False, log=lambda m: None)
        import zlib
        rom = SimpleNamespace(name="a.rom", sha1="1" * 40,
                              crc=f"{zlib.crc32(b'DANE' * 50):08x}", size=200)
        dest = tmp_path / "out" / "g.zip"
        assert rb._rebuild_zip(str(src), src, dest, [rom]) is False
        assert not dest.exists()
        assert not list((tmp_path / "out").glob("*tmp*"))


def test_repack_zip_reports_progress(tmp_path):
    p = tmp_path / "g.zip"
    with zipfile.ZipFile(p, "w", zipfile.ZIP_LZMA) as z:   # zła metoda
        z.writestr("a.rom", b"A" * 100); z.writestr("b.rom", b"B" * 100)
    seen: list = []
    r = repack_zip(p, method="deflate", on_progress=lambda d, t, lab: seen.append(lab))
    assert r.ok
    for stage in ("sumy", "przepakowuję"):          # TorrentZip (0.6.95)
        assert f"{stage} g.zip: b.rom (2/2)" in seen, seen
    with zipfile.ZipFile(p) as z:
        assert z.read("a.rom") == b"A" * 100
