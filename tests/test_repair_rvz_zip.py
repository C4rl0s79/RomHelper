"""Pełny przebieg NAPRAWY (repair_collection, jak przycisk „Napraw") dla RVZ
GameCube: plik .rvz spakowany w ZIP w ToSort ma zostać WYPAKOWANY i położony
PŁASKO pod nazwą z DAT-u, zip z ToSort skasowany; gra już w kolekcji, ale w
podfolderze — spłaszczona."""
from __future__ import annotations

import zipfile
from pathlib import Path

import pytest

from chd_buddy.core.datstore import DatStore
from chd_buddy.core.dirrules import DirRules, resolve_format
from chd_buddy.core.fileindex import FileIndex
from chd_buddy.core.repair import RepairOptions, repair_collection
from chd_buddy.core.settings import Settings
from tests.test_rebuilder import _write_dat

DAT_NAME = "Nintendo - GameCube - NKit RVZ [zstd-19-128k]"
D1, D2 = "Gra (USA) (Disc 1)", "Gra (USA) (Disc 2)"


@pytest.mark.parametrize("member_name,full_scan,kind", [
    (f"{D2}.rvz", True, "zip"),          # nazwa jak w DAT-cie
    ("zupelnie_inna.rvz", True, "zip"),  # zła nazwa w zipie — liczy się treść
    (f"{D2}.rvz", False, "zip"),         # szybki skan: członkowie po CRC+rozmiar
    (f"{D2}.rvz", True, "7z"),           # archiwum 7z
])
def test_rvz_in_tosort_zip_extracted_flat(tmp_path: Path, member_name, full_scan,
                                          kind):
    dats = tmp_path / "dats"; roms = tmp_path / "roms"; tosort = tmp_path / "ToSort"
    tosort.mkdir()
    d1 = b"GC-DISC-1-" * 5000
    d2 = b"GC-DISC-2-" * 5000
    _write_dat(dats / "ROMS" / "gc.dat", DAT_NAME,
               {D1: {f"{D1}.rvz": d1}, D2: {f"{D2}.rvz": d2}})
    import json
    (dats / "_reguly.json").write_text(json.dumps({"ROMS": {"format": "auto"}}),
                                      encoding="utf-8")   # jak u usera
    ents = DatStore(dats, roms, use_cache=False).discover()
    assert resolve_format(DirRules(dats).for_entry(ents[0])["format"], ents[0]) == "rvz"
    tdir = ents[0].target_dir

    # Disc 1 już w kolekcji, ale w podfolderze (układ z paczki)
    old1 = tdir / D1 / f"{D1}.rvz"
    old1.parent.mkdir(parents=True); old1.write_bytes(d1)
    # Disc 2 tylko w zipie w ToSort
    z = tosort / f"pobrane.{kind}"
    if kind == "zip":
        with zipfile.ZipFile(z, "w", zipfile.ZIP_DEFLATED) as zf:
            zf.writestr(member_name, d2)
    else:
        py7zr = pytest.importorskip("py7zr")
        with py7zr.SevenZipFile(z, "w") as zf:
            zf.writestr(d2, member_name)

    st = Settings(dat_root=str(dats), rom_root=str(roms), tosort_dir=str(tosort),
                  ramdisk_enabled=False)
    logs: list = []
    with FileIndex(tmp_path / "idx.sqlite3") as idx:
        idx.scan(roms)
        idx.scan(tosort, full=full_scan)
        opts = RepairOptions(dats=str(dats), roms=str(roms), tosort=str(tosort),
                             tosorts=[str(tosort)], dry=False)
        stats = repair_collection(opts, st, None, idx, log=logs.append)
        assert stats is not None and stats.errors == 0, logs

        flat1, flat2 = tdir / f"{D1}.rvz", tdir / f"{D2}.rvz"
        assert flat1.read_bytes() == d1, logs          # Disc 1 spłaszczony
        assert not old1.parent.exists(), logs          # pusty podfolder skasowany
        assert flat2.read_bytes() == d2, logs          # Disc 2 wypakowany PŁASKO
        assert not z.exists(), logs                    # zip z ToSort skasowany
        assert not any("KONWERSJA" in m for m in logs), logs
        # indeks zna obie gry pod nowymi ścieżkami
        assert idx.lookup(flat1) is not None and idx.lookup(flat2) is not None
