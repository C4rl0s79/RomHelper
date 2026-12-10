"""Sprzątanie: treść już ułożona w kolekcji (także jako członek archiwum —
gra MSU-1 spakowana w <gra>.zip) NIE ląduje w ToSort, tylko jest kasowana,
gdy włączone jest kasowanie ułożonych kopii z ToSort."""
from __future__ import annotations

import os
import zipfile
from pathlib import Path

from chd_buddy.core.fileindex import FileIndex
from chd_buddy.core.paths import dir_prefixes
from chd_buddy.core.rebuilder import Rebuilder

PCM = b"PCM-TOR" * 400
SFC = b"SFC-ROM" * 300


def _setup(tmp_path):
    target = tmp_path / "roms" / "snesmsu1"
    target.mkdir(parents=True)
    tosort = tmp_path / "ToSort"
    tosort.mkdir()
    zpath = target / "Gra.zip"
    with zipfile.ZipFile(zpath, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("Gra-1.pcm", PCM)
        z.writestr("Gra.sfc", SFC)
    (target / "Gra-1.pcm").write_bytes(PCM)       # luźna kopia obok zipa
    (target / "Obcy.bin").write_bytes(b"NIEZNANE" * 50)
    idx = FileIndex(tmp_path / "idx.sqlite3")
    idx.scan(tmp_path / "roms", full=True)
    return target, tosort, zpath, idx


def _rb(idx, tosort, dry, delete=True):
    logs: list = []
    rb = Rebuilder(idx, tosort=tosort, dry_run=dry, log=logs.append,
                   make_links=True)
    rb._del_prefixes = dir_prefixes([tosort]) if delete else []
    return rb, logs


def test_clean_deletes_loose_copy_of_archived_content(tmp_path):
    target, tosort, zpath, idx = _setup(tmp_path)
    rb, logs = _rb(idx, tosort, dry=False)
    rb._canonical.add(os.path.normcase(str(zpath)))
    rb._clean_dir(target)
    assert zpath.is_file()                                   # kanoniczny zip
    assert not (target / "Gra-1.pcm").exists()               # skasowany…
    assert not (tosort / "snesmsu1" / "Gra-1.pcm").exists()  # …a nie w ToSort
    assert (tosort / "nieznane" / "snesmsu1" / "Obcy.bin").is_file()  # nieznane → ToSort\nieznane (0.7.02)
    assert idx.lookup(target / "Gra-1.pcm") is None
    assert any("KASUJ zbędną kopię" in m for m in logs)


def test_clean_without_delete_option_moves_to_tosort(tmp_path):
    target, tosort, zpath, idx = _setup(tmp_path)
    rb, _ = _rb(idx, tosort, dry=False, delete=False)
    rb._canonical.add(os.path.normcase(str(zpath)))
    rb._clean_dir(target)
    assert (tosort / "snesmsu1" / "Gra-1.pcm").is_file()


def test_clean_needs_canonical_keeper(tmp_path):
    """Kopia w NIE-kanonicznym archiwum (inna sierota) nie uzasadnia kasowania."""
    target, tosort, zpath, idx = _setup(tmp_path)
    rb, _ = _rb(idx, tosort, dry=False)
    rb._clean_dir(target)                        # zip NIE jest kanoniczny
    assert (tosort / "snesmsu1" / "Gra-1.pcm").is_file()


def test_clean_preview_touches_nothing(tmp_path):
    target, tosort, zpath, idx = _setup(tmp_path)
    rb, logs = _rb(idx, tosort, dry=True)
    rb._canonical.add(os.path.normcase(str(zpath)))
    rb._clean_dir(target)
    assert (target / "Gra-1.pcm").is_file()
    assert any("(podgląd) KASUJ zbędną kopię" in m for m in logs)
    assert any("TOSORT" in m and "Obcy.bin" in m for m in logs)


def test_rebuild_zip_creates_empty_msu_and_fails_fast(tmp_path):
    """Przepakowanie zipa MSU-1: pusty .msu (0 B, bez sum w DAT-cie) jest
    TWORZONY, a nie „brak … w zip”; prawdziwy brak wykryty przed zapisem."""
    import hashlib
    import types
    import zlib
    src = tmp_path / "Gra.zip"
    with zipfile.ZipFile(src, "w") as z:
        z.writestr("zla_nazwa.pcm", PCM)
    idx = FileIndex(tmp_path / "idx.sqlite3")
    idx.scan(tmp_path, full=True)

    def rom(name, data):
        return types.SimpleNamespace(
            name=name, size=len(data),
            sha1=hashlib.sha1(data).hexdigest() if data else "",
            crc=f"{zlib.crc32(data) & 0xFFFFFFFF:08x}" if data else "")
    rb, logs = _rb(idx, tmp_path / "ts", dry=False, delete=False)
    dest = tmp_path / "out" / "Gra.zip"
    ok = rb._rebuild_zip(str(src), src, dest,
                         [rom("Gra-1.pcm", PCM), rom("Gra.msu", b"")])
    assert ok, logs
    with zipfile.ZipFile(dest) as z:
        assert sorted(z.namelist()) == ["Gra-1.pcm", "Gra.msu"]
        assert z.read("Gra.msu") == b""
    # prawdziwy brak (niepusty ROM) → błąd, nic nie powstaje
    dest2 = tmp_path / "out" / "Gra2.zip"
    assert not rb._rebuild_zip(str(src), src, dest2,
                               [rom("Gra-1.pcm", PCM), rom("Gra.sfc", SFC)])
    assert not dest2.exists()
    assert any("brak Gra.sfc" in m for m in logs)


def test_purge_loose_tosort_file_placed_as_member(tmp_path):
    """Luźny .pcm w ToSort, którego treść jest członkiem zipa w kolekcji,
    jest kasowany; nieznany luźny plik zostaje."""
    target, tosort, zpath, idx = _setup(tmp_path)
    (target / "Gra-1.pcm").unlink()
    (target / "Obcy.bin").unlink()
    (tosort / "Gra-1.pcm").write_bytes(PCM)
    (tosort / "Inny.bin").write_bytes(b"INNY" * 90)
    idx.scan(tmp_path / "roms", full=True)
    idx.scan(tosort, full=True)
    rb, logs = _rb(idx, tosort, dry=False)
    rb._purge_redundant_tosort_archives([tosort])
    assert not (tosort / "Gra-1.pcm").exists()
    assert (tosort / "Inny.bin").is_file()
    assert zpath.is_file()


def test_dedup_finale_preview_never_touches_disk(tmp_path, monkeypatch):
    """Finał (dedup/porządki ToSort) w PODGLĄDZIE: kandydaci wyłącznie z
    indeksu — ani `is_file` pliku kanonicznego, ani `lstat` kopii (dawniej
    `is_file` na NAS dla KAŻDEGO pliku kanonicznego kolekcji = ~50 min ciszy)."""
    from pathlib import Path as _P
    target, tosort, zpath, idx = _setup(tmp_path)
    (tosort / "stara_kopia.zip").write_bytes(zpath.read_bytes())
    idx.scan(tosort, full=True)
    rb, logs = _rb(idx, tosort, dry=True)
    rb._claims["k"] = zpath                     # kanoniczny z kopią w ToSort
    rb._claims["k2"] = target / "Obcy.bin"      # kanoniczny BEZ kopii

    def boom(*a, **k):
        raise AssertionError("podgląd dotknął dysku")
    monkeypatch.setattr(_P, "is_file", boom)
    monkeypatch.setattr(os, "lstat", boom)
    rb._dedup_confirmed([tosort], delete_roots=[tosort])
    assert any("KASUJ z ToSort" in m and "stara_kopia.zip" in m for m in logs)
