"""0.7.02 (zasada usera): treść obecna fizycznie w katalogach DAT-ów → kopie
w ToSort zbędne; treść spoza wszystkich DAT-ów → ToSort\\nieznane; zip
mieszany → w nieznane tylko nieznani członkowie."""
from __future__ import annotations

import os
import zipfile
from pathlib import Path

from chd_buddy.core.datstore import DatEntry
from chd_buddy.core.fileindex import FileIndex
from chd_buddy.core.paths import dir_prefixes
from chd_buddy.core.rebuilder import Rebuilder

KNOWN = b"ZNANA-GRA-" * 300
UNKNOWN = b"OBCA-TRESC-" * 300


def _zip(path: Path, members: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        for n, d in members.items():
            z.writestr(n, d)


def _world(tmp_path):
    dat_dir = tmp_path / "roms" / "nes"
    _zip(dat_dir / "Gra.zip", {"Gra.nes": KNOWN})          # w katalogu DAT-u
    tosort = tmp_path / "ToSort"
    tosort.mkdir()
    entry = DatEntry(dat_path=tmp_path / "dats" / "nes.dat", name="NES",
                     target_dir=dat_dir)
    return dat_dir, tosort, entry


def _rb(tmp_path, tosort, entry, dry=False):
    idx = FileIndex(tmp_path / "idx.sqlite3")
    idx.scan(tmp_path / "roms", full=True)
    idx.scan(tosort, full=True)
    logs: list = []
    rb = Rebuilder(idx, tosort=tosort, dry_run=dry, log=logs.append)
    rb.set_hierarchy([entry])
    rb._del_prefixes = dir_prefixes([tosort])
    return idx, rb, logs


def test_unknown_in_tosort_goes_to_nieznane(tmp_path):
    dat_dir, tosort, entry = _world(tmp_path)
    (tosort / "x" / "obcy.bin").parent.mkdir(parents=True)
    (tosort / "x" / "obcy.bin").write_bytes(UNKNOWN)
    idx, rb, logs = _rb(tmp_path, tosort, entry)
    assert rb.sort_tosort_unknown([tosort]) == 1
    assert (tosort / "nieznane" / "x" / "obcy.bin").read_bytes() == UNKNOWN
    assert not (tosort / "x" / "obcy.bin").exists()


def test_source_of_incomplete_game_stays(tmp_path):
    dat_dir, tosort, entry = _world(tmp_path)
    src = tosort / "czesc_gry.bin"
    src.write_bytes(UNKNOWN)
    idx, rb, logs = _rb(tmp_path, tosort, entry)
    rb._known_sources.add(os.path.normcase(os.path.abspath(str(src))))
    assert rb.sort_tosort_unknown([tosort]) == 0
    assert src.is_file()


def test_copy_only_in_orphan_is_not_in_collection(tmp_path):
    dat_dir, tosort, entry = _world(tmp_path)
    _zip(tmp_path / "roms" / "sierota" / "Obca.zip", {"Obca.nes": UNKNOWN})
    (tosort / "Obca.nes").write_bytes(UNKNOWN)
    (tosort / "Gra.nes").write_bytes(KNOWN)
    idx, rb, logs = _rb(tmp_path, tosort, entry)
    rb._purge_redundant_tosort_archives([tosort])
    assert (tosort / "Obca.nes").is_file()       # kopia tylko w sierocie
    assert not (tosort / "Gra.nes").exists()     # kopia w katalogu DAT-u


def test_mixed_zip_repacked_with_unknown_only(tmp_path):
    dat_dir, tosort, entry = _world(tmp_path)
    mixed = tosort / "paczka.zip"
    _zip(mixed, {"Gra.nes": KNOWN, "obcy.bin": UNKNOWN})
    idx, rb, logs = _rb(tmp_path, tosort, entry)
    assert rb.sort_tosort_unknown([tosort]) == 1
    out = tosort / "nieznane" / "paczka.zip"
    with zipfile.ZipFile(out) as z:
        assert z.namelist() == ["obcy.bin"]
        assert z.read("obcy.bin") == UNKNOWN
    assert not mixed.exists()
    assert any(m.startswith("PRZEPAKUJ (tylko nieznane") for m in logs), logs


def test_fully_known_zip_not_moved_to_nieznane(tmp_path):
    dat_dir, tosort, entry = _world(tmp_path)
    dup = tosort / "kopia.zip"
    _zip(dup, {"Gra.nes": KNOWN})
    idx, rb, logs = _rb(tmp_path, tosort, entry)
    assert rb.sort_tosort_unknown([tosort]) == 0
    assert dup.is_file()                           # duplikat — kasuje purge


def test_dat_known_content_never_goes_to_nieznane(tmp_path):
    """0.7.05: tor gry znany DAT-owi (w kolekcji tylko wewnątrz CHD — indeks
    go osobno nie zna) NIE jest „nieznany"; plik nieznany żadnemu DAT-owi —
    jest. Zip z członkiem znanym DAT-owi + nieznanym → zostaje w ToSort."""
    import zlib
    from chd_buddy.core.datfile import DatGame, DatRom
    track = b"TOR-AUDIO-02-" * 200
    dat_dir, tosort, entry = _world(tmp_path)
    entry.games = [DatGame(name="Sonic R (Europe)", roms=[DatRom(
        name="Sonic R (Europe) (Track 02).bin", size=len(track),
        crc=f"{zlib.crc32(track) & 0xFFFFFFFF:08x}")])]
    (tosort / "saturn").mkdir()
    (tosort / "saturn" / "Sonic R (Europe) (Track 02).bin").write_bytes(track)
    (tosort / "saturn" / "obcy.bin").write_bytes(UNKNOWN)
    _zip(tosort / "mix.zip", {"t2.bin": track, "obcy2.bin": UNKNOWN + b"x"})
    idx, rb, logs = _rb(tmp_path, tosort, entry)
    assert rb.sort_tosort_unknown([tosort]) == 1
    assert (tosort / "saturn" / "Sonic R (Europe) (Track 02).bin").is_file()
    assert (tosort / "nieznane" / "saturn" / "obcy.bin").is_file()
    assert (tosort / "mix.zip").is_file()                 # część znana DAT-owi


def test_chd_track_purge_keeps_archive_with_unknown_member(tmp_path):
    """0.7.05: sprzątanie torów gier już na CHD nie kasuje archiwum, w którym
    jest plik NIEZNANY żadnemu DAT-owi (trafi do nieznane w finale)."""
    import zlib
    from chd_buddy.core.convert import _purge_redundant_tosort_tracks
    from chd_buddy.core.datfile import DatGame, DatRom
    track = b"TOR-01-" * 300
    crc = f"{zlib.crc32(track) & 0xFFFFFFFF:08x}"
    game = DatGame(name="Gra (USA)", roms=[DatRom(name="Gra (USA) (Track 1).bin",
                                                  size=len(track), crc=crc)])
    tosort = tmp_path / "ToSort"
    _zip(tosort / "gra.zip", {"Gra (USA) (Track 1).bin": track,
                              "skan okladki.jpg": UNKNOWN})
    _zip(tosort / "czysta.zip", {"Gra (USA) (Track 1).bin": track})
    with FileIndex(tmp_path / "idx.sqlite3") as idx:
        idx.scan(tosort, full=True)
        known = {(crc, len(track))}
        n = _purge_redundant_tosort_tracks(
            game, idx, dir_prefixes([tosort]), set(), lambda m: None,
            dat_known=lambda c, s: ((c or "").lower(), s) in known)
    assert (tosort / "gra.zip").is_file()          # nieznany członek — zostaje
    assert not (tosort / "czysta.zip").exists()    # sama treść gry — skasowane
    assert n == 1


def test_disc_in_tosort_by_content_fingerprint(tmp_path):
    """0.7.08: CHD w ToSort rozpoznawany po odcisku TREŚCI (`data_sha1`), nie
    po sumie pliku: ta sama płyta co w kolekcji (inna kompresja) → KASUJ;
    płyta gry DAT-u spoza kolekcji → zostaje; nieznana → nieznane."""
    import hashlib
    from chd_buddy.core.datfile import DatGame, DatRom
    dat_dir, tosort, entry = _world(tmp_path)
    track_a = hashlib.sha1(b"PLYTA-A").hexdigest()
    track_b = hashlib.sha1(b"PLYTA-B").hexdigest()
    entry.games = [DatGame(name="Plyta A", roms=[DatRom(name="Plyta A.iso", size=10, sha1=track_a)]),
                   DatGame(name="Plyta B", roms=[DatRom(name="Plyta B.iso", size=10, sha1=track_b)])]
    (dat_dir / "Plyta A.chd").write_bytes(b"CHD-KOLEKCJA" * 50)
    (tosort / "Plyta A.chd").write_bytes(b"CHD-INNA-KOMPRESJA" * 50)
    (tosort / "Plyta B.chd").write_bytes(b"CHD-B" * 50)
    (tosort / "Obca.chd").write_bytes(b"CHD-OBCA" * 50)
    idx, rb, logs = _rb(tmp_path, tosort, entry)
    idx.set_data_sha1(dat_dir / "Plyta A.chd", track_a)
    idx.set_data_sha1(tosort / "Plyta A.chd", track_a)
    idx.set_data_sha1(tosort / "Plyta B.chd", track_b)
    idx.set_data_sha1(tosort / "Obca.chd", hashlib.sha1(b"x").hexdigest())
    rb._all_entries = [entry]
    rb._purge_redundant_tosort_archives([tosort])
    assert not (tosort / "Plyta A.chd").exists(), logs        # zbędna kopia
    assert rb.sort_tosort_unknown([tosort]) == 1
    assert (tosort / "Plyta B.chd").is_file()                 # gra DAT-u — zostaje
    assert (tosort / "nieznane" / "Obca.chd").is_file()


def test_dry_run_only_logs(tmp_path):
    dat_dir, tosort, entry = _world(tmp_path)
    (tosort / "obcy.bin").write_bytes(UNKNOWN)
    idx, rb, logs = _rb(tmp_path, tosort, entry, dry=True)
    rb.sort_tosort_unknown([tosort])
    assert (tosort / "obcy.bin").is_file()
    assert any("NIEZNANE w ToSort → nieznane" in m for m in logs), logs
