"""0.7.10: po pełnej naprawie „Znajdź naprawy" nie znajduje nic — pusta
treść bez tożsamości, zip położony przez naprawę od razu w formacie
katalogu, sierota z treścią na swoim miejscu kasowana."""
from __future__ import annotations

import os
import zipfile
from pathlib import Path

import pytest

from chd_buddy.core.fileindex import FileIndex
from chd_buddy.core.linker import same_file
from chd_buddy.core.paths import dir_prefixes
from chd_buddy.core.rebuilder import Rebuilder
from chd_buddy.core.repair import repair_collection
from chd_buddy.core.torrentzip import torrentzip_status, write_torrentzip
from tests.test_0702_tosort_unknown import _rb, _world, _zip


def test_empty_content_has_no_identity(tmp_path):
    """Pusty plik w ToSort i pusty znacznik w kolekcji (MSU-1 `.msu`,
    TeknoParrot) to NIE ta sama treść; zip z samymi pustymi członkami nie
    jest „zawartością w kolekcji"."""
    dat_dir, tosort, entry = _world(tmp_path)
    (dat_dir / "Gra.msu").write_bytes(b"")                 # potrzebny znacznik
    (tosort / "Gra (Disc 2).zip").write_bytes(b"")         # pusty, uszkodzony
    _zip(tosort / "anarch.zip", {"anarch.libretro": b""})
    idx, rb, logs = _rb(tmp_path, tosort, entry)
    assert not rb._content_placed_outside(
        "da39a3ee5e6b4b0d3255bfef95601890afd80709", "00000000", 0,
        dir_prefixes([tosort]))
    rb._purge_redundant_tosort_archives([tosort])
    assert (tosort / "anarch.zip").is_file(), logs
    assert (tosort / "Gra (Disc 2).zip").is_file(), logs
    assert (dat_dir / "Gra.msu").is_file()


@pytest.mark.tz_real
def test_zip_moved_in_by_repair_is_torrentzipped_same_run(tmp_path):
    """Zip nie-TorrentZip przeniesiony przez naprawę na miejsce (z ToSort)
    jest przepakowany W TEJ naprawie; kolejny podgląd — nic."""
    from tests.test_torrentzip import _world as _tz_world
    roms, z, rom, st, opts = _tz_world(tmp_path)
    ts = Path(opts.tosort)
    src = ts / "Gra (USA).zip"
    os.replace(z, src)                                     # gra leży w ToSort
    logs: list = []
    with FileIndex(tmp_path / "idx.sqlite3") as idx:
        idx.scan(roms, full=True); idx.scan(ts, full=True)
        repair_collection(opts, st, None, idx, log=logs.append)
    assert torrentzip_status(z) == 1, logs
    from dataclasses import replace
    logs2: list = []
    with FileIndex(tmp_path / "idx.sqlite3") as idx:
        repair_collection(replace(opts, dry=True), st, None, idx,
                          log=logs2.append)
    assert not [m for m in logs2 if "REPACK" in m or "PRZENIEŚ" in m], logs2


def test_orphan_chosen_as_source_but_content_placed_is_deleted(tmp_path):
    """Sierota wybrana przez matcher jako źródło (alfabetycznie), a treść gry
    leży na swoim miejscu w kolekcji → KASUJ zbędną kopię (sierota)."""
    dat_dir, tosort, entry = _world(tmp_path)
    orphan_dir = tmp_path / "roms" / "Sierota DAT-u"
    _zip(orphan_dir / "Gra.zip", {"Gra.nes": (dat_dir / "Gra.zip").read_bytes()})
    # ta sama TREŚĆ pliku co w kolekcji — kopia bajt w bajt
    (orphan_dir / "Gra.zip").write_bytes((dat_dir / "Gra.zip").read_bytes())
    idx, rb, logs = _rb(tmp_path, tosort, entry)
    idx.scan(tmp_path / "roms", full=True)
    keeper = os.path.normcase(str(dat_dir / "Gra.zip"))
    rb._canonical.add(keeper)
    rb._placed_sources.add(os.path.normcase(os.path.abspath(
        str(orphan_dir / "Gra.zip"))))
    rb.sweep_orphans([orphan_dir], [tmp_path / "roms"])
    assert not (orphan_dir / "Gra.zip").exists(), logs
    assert any("KASUJ zbędną kopię (sierota)" in m for m in logs), logs
    assert (dat_dir / "Gra.zip").is_file()
