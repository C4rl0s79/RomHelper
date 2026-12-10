"""Testy konwersji formatów (ZIP end-to-end; CHD/RVZ wymagają narzędzi)."""
from __future__ import annotations

import pytest
import hashlib
import os
import zipfile
from pathlib import Path

from chd_buddy.core.convert import (
    ConvertStats,
    convert_reports,
    current_format,
    pack_zip,
)
from chd_buddy.core.datstore import DatStore
from chd_buddy.core.fileindex import FileIndex
from chd_buddy.core.matcher import match_store
from tests.test_datcache import _write_dat


def _make_game(bin_data: bytes, cue_data: bytes = b"CUE\n"):
    """DatGame płyty: 1 tor danych (.bin) + opis (.cue) — jak 3DO/PS1."""
    from chd_buddy.core.datfile import parse_dat
    import tempfile
    d = Path(tempfile.mkdtemp())
    _write_dat(d / "g.dat", "Panasonic - 3DO",
               {"Test Game (USA)": {"Test Game (USA).cue": cue_data,
                                    "Test Game (USA).bin": bin_data}})
    return list(parse_dat(d / "g.dat"))[0]


def test_purge_redundant_target_archive_when_on_chd(tmp_path: Path):
    """Gra jest na ZWERYFIKOWANYM CHD, a obok leży `<gra>.zip` tej samej treści →
    archiwum KASOWANE (bug: 3DO miało zip+chd tej samej gry)."""
    from chd_buddy.core.convert import _purge_redundant_target_archives
    from chd_buddy.core.datfile import game_profile
    from chd_buddy.core.fileindex import FileIndex, hash_file
    tgt = tmp_path / "3do"; tgt.mkdir()
    bin_data = b"DISC-DATA-3DO" * 500
    game = _make_game(bin_data)
    prof = game_profile(game.data_roms)
    # <gra>.zip w katalogu docelowym (tor danych = ta gra)
    zpath = tgt / "Test Game (USA).zip"
    with zipfile.ZipFile(zpath, "w") as z:
        z.writestr("Test Game (USA).cue", b"CUE\n")
        z.writestr("Test Game (USA).bin", bin_data)
    # <gra>.chd — zweryfikowany (data_sha1 == game_profile)
    chd = tgt / "Test Game (USA).chd"; chd.write_bytes(b"FAKE-CHD" * 100)
    idx = FileIndex(tmp_path / "idx.sqlite3")
    idx.scan(tgt)                                   # zapisze też członków zip-a
    crc, md5, sha1 = hash_file(chd)
    idx.record_file(chd, crc, md5, sha1)
    idx.set_data_sha1(chd, prof)

    log: list = []
    n = _purge_redundant_target_archives(game, tgt, idx, log.append,
                                         dry_run=False)
    assert n == 1
    assert not zpath.exists()                       # redundantne archiwum skasowane
    assert chd.exists()                             # CHD nietknięty

    # ponowne wywołanie: nic już nie ma → 0
    assert _purge_redundant_target_archives(game, tgt, idx, log.append,
                                            dry_run=False) == 0


def test_purge_redundant_archive_safeguards(tmp_path: Path):
    """Bezpieczniki: (a) dry_run nic nie kasuje; (b) gdy CHD NIE zweryfikowany
    (brak data_sha1) — nie ruszamy; (c) archiwum z OBCYM torem — nie ruszamy."""
    from chd_buddy.core.convert import _purge_redundant_target_archives
    from chd_buddy.core.datfile import game_profile
    from chd_buddy.core.fileindex import FileIndex, hash_file
    tgt = tmp_path / "3do"; tgt.mkdir()
    bin_data = b"DISC" * 400
    game = _make_game(bin_data)
    prof = game_profile(game.data_roms)
    zpath = tgt / "Test Game (USA).zip"
    with zipfile.ZipFile(zpath, "w") as z:
        z.writestr("Test Game (USA).bin", bin_data)
    chd = tgt / "Test Game (USA).chd"; chd.write_bytes(b"CHD" * 100)
    idx = FileIndex(tmp_path / "idx.sqlite3"); idx.scan(tgt)
    crc, md5, sha1 = hash_file(chd); idx.record_file(chd, crc, md5, sha1)

    # (b) CHD bez data_sha1 → nie kasuj
    assert _purge_redundant_target_archives(game, tgt, idx, lambda m: None,
                                            dry_run=False) == 0
    assert zpath.exists()
    # ustaw data_sha1 (zweryfikowany)
    idx.set_data_sha1(chd, prof)
    # (a) dry_run → tylko podgląd, nic nie kasuje
    logs: list = []
    assert _purge_redundant_target_archives(game, tgt, idx, logs.append,
                                            dry_run=True) == 1
    assert zpath.exists() and any("podgląd" in m for m in logs)
    # (c) tor jeszcze potrzebny (needed_sha1) → nie kasuj
    need = {r.sha1.lower() for r in game.data_roms if r.sha1}
    assert _purge_redundant_target_archives(game, tgt, idx, lambda m: None,
                                            dry_run=False, needed_sha1=need) == 0
    assert zpath.exists()


def test_pack_zip_verifies(tmp_path: Path):
    a = tmp_path / "a.nes"; a.write_bytes(b"KARTRIDZ-A" * 100)
    b = tmp_path / "b.nes"; b.write_bytes(b"KARTRIDZ-B" * 100)
    dst = tmp_path / "gra.zip"
    r = pack_zip([a, b], dst)
    assert r.ok and dst.is_file()
    with zipfile.ZipFile(dst) as z:
        assert hashlib.sha1(z.read("a.nes")).hexdigest() == \
            hashlib.sha1(a.read_bytes()).hexdigest()
    assert not dst.with_name(dst.name + ".chdbuddy_tmp.zip").exists()


def test_pack_zip_writes_empty_markers(tmp_path: Path):
    """Puste znaczniki (size=0, np. .msu MSU-1) trafiają do zip jako PUSTE wpisy
    — bez tego <gra>.zip byłby niekompletny wg DAT-u i naprawa mieliłaby go
    w kółko. Regresja MSU1."""
    a = tmp_path / "game-0.pcm"; a.write_bytes(b"PCM" * 100)
    dst = tmp_path / "gra.zip"
    r = pack_zip([a], dst, empty_entries=["game.msu"])
    assert r.ok and dst.is_file()
    with zipfile.ZipFile(dst) as z:
        names = set(z.namelist())
        assert "game.msu" in names and "game-0.pcm" in names
        assert z.read("game.msu") == b""          # pusty wpis
        # sha1 pustego = da39a3… (matcher rozpozna po nazwie/rozmiarze)
        assert z.getinfo("game.msu").file_size == 0



@pytest.mark.tz_real
def test_pack_zip_deflate_is_torrentzip_regardless_of_level(tmp_path: Path):
    """0.6.95: deflate = TorrentZip (deflate 9, stała postać) — poziom z
    ustawień nie zmienia bajtów; ten sam plik = ten sam zip (dedup)."""
    from chd_buddy.core.torrentzip import torrentzip_status
    data = (b"KOMPRESOWALNE-DANE-" * 5000)      # dobrze ściśliwe
    a = tmp_path / "a.bin"; a.write_bytes(data)
    z0 = tmp_path / "store.zip"
    z9 = tmp_path / "max.zip"
    assert pack_zip([a], z0, level=0).ok
    assert pack_zip([a], z9, level=9).ok
    assert z0.read_bytes() == z9.read_bytes()
    assert torrentzip_status(z9) == 1
    with zipfile.ZipFile(z9) as z:
        assert z.read("a.bin") == data


def test_compression_settings_persist(tmp_path, monkeypatch):
    from chd_buddy.core.settings import Settings
    monkeypatch.setattr(Settings, "path", classmethod(
        lambda cls: tmp_path / "settings.json"))
    s = Settings()
    assert s.zip_level == 6 and s.rvz_level == 5 and s.rvz_block_kb == 128
    s.zip_level = 9; s.rvz_level = 19; s.rvz_block_kb = 256
    s.compression_preset = "max"
    s.save()
    s2 = Settings.load()
    assert s2.zip_level == 9 and s2.rvz_level == 19 and s2.rvz_block_kb == 256
    assert s2.compression_preset == "max"


def test_current_format():
    assert current_format([Path("x.chd")]) == "chd"
    assert current_format([Path("x.zip")]) == "zip"
    assert current_format([Path("x.rvz")]) == "rvz"
    assert current_format([Path("a.bin"), Path("a.cue")]) == "loose"


def test_convert_reports_loose_to_zip(tmp_path: Path):
    """Kartridż luzem → ZIP przy regule format=zip; źródło skasowane,
    plik wpisany do indeksu, weryfikacja SHA-1."""
    dat_root = tmp_path / "dats"
    rom_root = tmp_path / "roms"
    data = b"SUPER-MARIO" * 100
    _write_dat(dat_root / "nes.dat",
               "Nintendo - Nintendo Entertainment System",
               {"Super Mario Bros (USA)": {"Super Mario Bros (USA).nes": data}})
    # plik luzem w katalogu docelowym
    game_dir = rom_root / "Nintendo - Nintendo Entertainment System"
    game_dir.mkdir(parents=True)
    loose = game_dir / "Super Mario Bros (USA).nes"
    loose.write_bytes(data)

    idx = FileIndex(tmp_path / "idx.sqlite3")
    idx.scan(rom_root)
    entries = DatStore(dat_root, rom_root).discover()
    reports = match_store(entries, idx)

    def rules_fn(entry):
        from chd_buddy.core.dirrules import DEFAULT_RULES
        r = dict(DEFAULT_RULES)
        r["format"] = "zip"
        return r

    st = convert_reports(reports, rules_fn, {"settings": None}, index=idx)
    assert st.converted == 1 and st.errors == 0
    zip_path = game_dir / "Super Mario Bros (USA).zip"
    assert zip_path.is_file()
    assert not loose.exists()                  # źródło skasowane
    with zipfile.ZipFile(zip_path) as z:
        assert z.read("Super Mario Bros (USA).nes") == data
    assert idx.lookup(zip_path) is not None     # w indeksie
    assert idx.lookup(loose) is None


def test_convert_reports_calls_on_converted(tmp_path: Path):
    """Konwersja ZGŁASZA utworzony plik przez on_converted — rebuilder
    rejestruje go jako kanoniczny, więc faza sprzątania NIE wrzuci świeżego
    CHD/ZIP do ToSort (raportowany błąd: „skonwertowano do CHD → ToSort")."""
    dat_root = tmp_path / "dats"
    rom_root = tmp_path / "roms"
    data = b"MARIO" * 100
    _write_dat(dat_root / "nes.dat", "Nintendo - Nintendo Entertainment System",
               {"Mario (USA)": {"Mario (USA).nes": data}})
    d = rom_root / "Nintendo - Nintendo Entertainment System"
    d.mkdir(parents=True)
    (d / "Mario (USA).nes").write_bytes(data)
    idx = FileIndex(tmp_path / "idx.sqlite3"); idx.scan(rom_root)
    entries = DatStore(dat_root, rom_root).discover()
    reports = match_store(entries, idx)

    def rules_fn(e):
        from chd_buddy.core.dirrules import DEFAULT_RULES
        r = dict(DEFAULT_RULES); r["format"] = "zip"; return r

    produced: list = []
    st = convert_reports(reports, rules_fn, {"settings": None}, index=idx,
                         on_converted=produced.append)
    assert st.converted == 1
    zip_path = d / "Mario (USA).zip"
    assert produced == [zip_path]                 # zgłoszony jako kanoniczny
    assert zip_path.is_file()


def test_convert_defers_source_deletion_until_all_done(tmp_path: Path):
    """Źródła kasowane DOPIERO po przerobieniu WSZYSTKICH gier — w trakcie
    konwersji zostają (współdzielone ścieżki gier wielopłytowych muszą być
    dostępne dla kolejnych płyt). Po całości znikają."""
    dat_root = tmp_path / "dats"
    rom_root = tmp_path / "roms"
    g1 = b"CART-ONE" * 200
    g2 = b"CART-TWO" * 200
    # kartridż (0.7.07: obraz płyty nigdy nie trafia do zipa)
    _write_dat(dat_root / "nes.dat", "Nintendo - Nintendo Entertainment System",
               {"Gra 1": {"Gra 1.nes": g1}, "Gra 2": {"Gra 2.nes": g2}})
    d = rom_root / "Nintendo - Nintendo Entertainment System"
    d.mkdir(parents=True)
    (d / "Gra 1.nes").write_bytes(g1)
    (d / "Gra 2.nes").write_bytes(g2)
    idx = FileIndex(tmp_path / "idx.sqlite3"); idx.scan(rom_root)
    entries = DatStore(dat_root, rom_root).discover()
    reports = match_store(entries, idx)

    def rules_fn(e):
        from chd_buddy.core.dirrules import DEFAULT_RULES
        r = dict(DEFAULT_RULES); r["format"] = "zip"; return r

    src1 = d / "Gra 1.nes"
    src2 = d / "Gra 2.nes"
    seen_when_converted: list = []

    def on_conv(final):
        # w chwili zgłoszenia gotowego pliku ŹRÓDŁA jeszcze istnieją (odroczone)
        seen_when_converted.append((src1.exists(), src2.exists()))

    st = convert_reports(reports, rules_fn, {"settings": None}, index=idx,
                         on_converted=on_conv)
    assert st.converted == 2
    # podczas KAŻDej konwersji oba źródła jeszcze były (nic nie skasowane w locie)
    assert seen_when_converted == [(True, True), (True, True)]
    # po CAŁOŚCI — źródła skasowane
    assert not src1.exists() and not src2.exists()
    assert (d / "Gra 1.zip").is_file() and (d / "Gra 2.zip").is_file()


def test_convert_from_source_loose_to_zip(tmp_path: Path, monkeypatch):
    """Konwersja PROSTO ZE ŹRÓDŁA: plik w ToSort → ZIP w docelowym. Docelowy
    NIGDY nie dostaje luźnego pliku; źródło z ToSort skasowane po całości."""
    import chd_buddy.core.convert as cv
    import chd_buddy.core.scratch as sc
    from chd_buddy.core.convert import convert_from_source
    dat_root = tmp_path / "dats"
    rom_root = tmp_path / "roms"
    tosort = tmp_path / "tosort"
    scratch = tmp_path / "ram"; scratch.mkdir()
    monkeypatch.setattr(sc, "pick_scratch_root",
                        lambda need, prefer=None, log=None, fallback=None: scratch)
    data = b"KARTRIDZ" * 200
    _write_dat(dat_root / "nes.dat",
               "Nintendo - Nintendo Entertainment System",
               {"Gra (USA)": {"Gra (USA).nes": data}})
    tosort.mkdir()
    src = tosort / "Gra (USA).nes"
    src.write_bytes(data)                       # ŹRÓDŁO w ToSort, nie w docelowym
    idx = FileIndex(tmp_path / "idx.sqlite3"); idx.scan(tosort)
    entries = DatStore(dat_root, rom_root).discover()
    reports = match_store(entries, idx)

    def rules_fn(e):
        from chd_buddy.core.dirrules import DEFAULT_RULES
        r = dict(DEFAULT_RULES); r["format"] = "zip"; return r

    target = rom_root / "Nintendo - Nintendo Entertainment System"
    st, done, to_purge = convert_from_source(reports, rules_fn,
                                             {"settings": None}, index=idx)
    assert st.converted == 1
    zip_path = target / "Gra (USA).zip"
    assert zip_path.is_file()                    # FINAŁ w docelowym
    with zipfile.ZipFile(zip_path) as z:
        assert z.read("Gra (USA).nes") == data
    assert not (target / "Gra (USA).nes").exists()   # docelowy NIE dostał luźnego
    assert done                                      # gra oznaczona (placement pominie)
    # źródło UNIKALNE (jednopłytowe) → skasowane OD RAZU, nie odroczone
    assert not src.exists()
    assert src not in to_purge and not to_purge
    assert not any(scratch.iterdir())                # nic nie zostało na scratchu


def test_convert_from_source_pipeline_many_games(tmp_path: Path, monkeypatch):
    """POTOK: wiele gier (unikalne odciski) → wszystkie skonwertowane, źródła
    skasowane, scratch pusty. Sprawdza, że pełny potok (pobierz→konwertuj→wyślij)
    daje ten sam wynik co serial i finalizuje każdą grę."""
    import chd_buddy.core.scratch as sc
    from chd_buddy.core.convert import convert_from_source
    dat_root = tmp_path / "dats"
    rom_root = tmp_path / "roms"
    tosort = tmp_path / "tosort"
    scratch = tmp_path / "ram"
    scratch.mkdir()
    tosort.mkdir()
    monkeypatch.setattr(sc, "pick_scratch_root",
                        lambda need, prefer=None, log=None, fallback=None: scratch)
    attrs = {}
    for i in range(6):
        data = bytes([i]) * 300 + b"GRA%d" % i     # UNIKALNA treść → unikalny odcisk
        attrs[f"Gra {i} (USA)"] = {f"Gra {i} (USA).nes": data}
        (tosort / f"Gra {i} (USA).nes").write_bytes(data)
    _write_dat(dat_root / "nes.dat",
               "Nintendo - Nintendo Entertainment System", attrs)
    idx = FileIndex(tmp_path / "idx.sqlite3")
    idx.scan(tosort)
    entries = DatStore(dat_root, rom_root).discover()
    reports = match_store(entries, idx)

    def rules_fn(e):
        from chd_buddy.core.dirrules import DEFAULT_RULES
        r = dict(DEFAULT_RULES)
        r["format"] = "zip"
        return r

    target = rom_root / "Nintendo - Nintendo Entertainment System"
    st, done, to_purge = convert_from_source(reports, rules_fn,
                                             {"settings": None}, index=idx)
    assert st.converted == 6
    for i in range(6):
        assert (target / f"Gra {i} (USA).zip").is_file()
        assert not (tosort / f"Gra {i} (USA).nes").exists()   # źródło skasowane
    assert len(done) == 6
    assert not any(scratch.iterdir())                          # scratch posprzątany


def _can_symlink(tmp_path: Path) -> bool:
    t = tmp_path / "_t"; t.write_text("x")
    l = tmp_path / "_l"
    try:
        os.symlink(t, l); return True
    except OSError:
        return False
    finally:
        l.unlink(missing_ok=True); t.unlink(missing_ok=True)


def test_convert_from_source_child_links_not_copies(tmp_path, monkeypatch):
    """Ta sama gra w DAT-cie RODZICA i DZIECKA (1G1R, inna nazwa) — rodzic robi
    plik fizyczny (konwersja), a dziecko idzie ścieżką SYMLINKA (nie druga
    kopia). Sprawdzamy logikę bez uprawnień do symlinków (mock link-helpera)."""
    import chd_buddy.core.scratch as sc
    import chd_buddy.core.convert as cv
    from chd_buddy.core.convert import convert_from_source
    from chd_buddy.core.matcher import match_entry
    dat_root = tmp_path / "dats"
    rom_root = tmp_path / "roms"
    tosort = tmp_path / "ts"
    scratch = tmp_path / "ram"; scratch.mkdir()
    monkeypatch.setattr(sc, "pick_scratch_root",
                        lambda need, prefer=None, log=None, fallback=None: scratch)
    data = b"WSPOLNA-TRESC" * 200
    _write_dat(dat_root / "Full" / "ps.dat", "Sony - PlayStation",
               {"The Game (USA)": {"The Game (USA).bin": data}})
    _write_dat(dat_root / "1G1R" / "ps.dat", "Sony - PlayStation",
               {"The Game": {"The Game.bin": data}})
    tosort.mkdir()
    src = tosort / "The Game (USA).bin"
    src.write_bytes(data)
    idx = FileIndex(tmp_path / "idx.sqlite3"); idx.scan(tosort)
    entries = DatStore(dat_root, rom_root).discover()
    parent = next(e for e in entries if "Full" in str(e.dat_path))
    child = next(e for e in entries if "1G1R" in str(e.dat_path))
    reports = [match_entry(parent, idx), match_entry(child, idx)]  # rodzic pierwszy

    links: list = []
    monkeypatch.setattr(cv, "_link_child_to_parent",
                        lambda cf, pf, *a, **k: (links.append((cf, pf)), True)[1])

    def rules_fn(e):
        from chd_buddy.core.dirrules import DEFAULT_RULES
        r = dict(DEFAULT_RULES); r["format"] = "zip"; return r

    st, done, to_purge = convert_from_source(reports, rules_fn,
                                             {"settings": None}, index=idx,
                                             make_links=True)
    p_zip = parent.target_dir / "The Game (USA).zip"
    assert p_zip.is_file()                                # rodzic FIZYCZNIE zrobiony
    assert st.converted == 1                             # tylko RODZIC konwertowany
    assert len(done) == 2                                # obie gry obsłużone
    # dziecko poszło przez LINK z własną nazwą → do pliku rodzica
    assert len(links) == 1
    child_final, parent_final = links[0]
    assert child_final == child.target_dir / "The Game.zip"   # WŁASNA nazwa
    assert parent_final == p_zip                              # do pliku rodzica


def test_convert_from_source_dedup_copies_false_makes_physical(tmp_path, monkeypatch):
    """dedup_copies=false na DZIECKU → NIE link do rodzica, tylko WŁASNA kopia
    fizyczna (spójne z rebuilderem, który chroni takie katalogi przed dedupem).
    Regresja audytu ustawień: convert musi honorować dedup_copies, nie tylko
    rebuilder."""
    import chd_buddy.core.scratch as sc
    import chd_buddy.core.convert as cv
    from chd_buddy.core.convert import convert_from_source
    from chd_buddy.core.matcher import match_entry
    dat_root = tmp_path / "dats"
    rom_root = tmp_path / "roms"
    tosort = tmp_path / "ts"
    scratch = tmp_path / "ram"; scratch.mkdir()
    monkeypatch.setattr(sc, "pick_scratch_root",
                        lambda need, prefer=None, log=None, fallback=None: scratch)
    data = b"WSPOLNA-TRESC" * 200
    _write_dat(dat_root / "Full" / "ps.dat", "Sony - PlayStation",
               {"The Game (USA)": {"The Game (USA).bin": data}})
    _write_dat(dat_root / "1G1R" / "ps.dat", "Sony - PlayStation",
               {"The Game": {"The Game.bin": data}})
    tosort.mkdir()
    (tosort / "The Game (USA).bin").write_bytes(data)
    (tosort / "The Game.bin").write_bytes(data)
    idx = FileIndex(tmp_path / "idx.sqlite3"); idx.scan(tosort)
    entries = DatStore(dat_root, rom_root).discover()
    parent = next(e for e in entries if "Full" in str(e.dat_path))
    child = next(e for e in entries if "1G1R" in str(e.dat_path))
    reports = [match_entry(parent, idx), match_entry(child, idx)]  # rodzic pierwszy

    links: list = []
    monkeypatch.setattr(cv, "_link_child_to_parent",
                        lambda cf, pf, *a, **k: (links.append((cf, pf)), True)[1])

    def rules_fn(e):
        from chd_buddy.core.dirrules import DEFAULT_RULES
        r = dict(DEFAULT_RULES); r["format"] = "zip"
        if "1G1R" in str(e.dat_path):
            r["dedup_copies"] = False           # dziecko: bez dedupu → kopia
        return r

    st, done, to_purge = convert_from_source(reports, rules_fn,
                                             {"settings": None}, index=idx,
                                             make_links=True)
    assert not links                                     # ŻADNEGO linku
    assert (parent.target_dir / "The Game (USA).zip").is_file()
    assert (child.target_dir / "The Game.zip").is_file()  # WŁASNA kopia fizyczna
    assert st.converted == 2                              # obie konwertowane fizycznie


def test_convert_from_source_defers_only_shared(tmp_path: Path, monkeypatch):
    """Źródło WSPÓŁDZIELONE przez 2 gry (ta sama ścieżka audio) → odroczone
    (w to_purge, kasowane dopiero purge); UNIKALNE ścieżki → kasowane od razu."""
    import chd_buddy.core.scratch as sc
    from chd_buddy.core.convert import convert_from_source, purge_source_files
    dat_root = tmp_path / "dats"; rom_root = tmp_path / "roms"; tosort = tmp_path / "ts"
    scratch = tmp_path / "ram"; scratch.mkdir()
    monkeypatch.setattr(sc, "pick_scratch_root",
                        lambda need, prefer=None, log=None, fallback=None: scratch)
    shared = b"WSPOLNE-AUDIO" * 300        # identyczna ścieżka w obu grach
    uniq1 = b"DANE-DISC-1" * 300
    uniq2 = b"DANE-DISC-2" * 300
    _write_dat(dat_root / "ps.dat", "Sony - PlayStation",
               {"Gra (Disc 1)": {"Gra (Disc 1) (Track 1).bin": uniq1,
                                 "Gra (Track 2).bin": shared},
                "Gra (Disc 2)": {"Gra (Disc 2) (Track 1).bin": uniq2,
                                 "Gra (Track 2).bin": shared}})
    tosort.mkdir()
    (tosort / "Gra (Disc 1) (Track 1).bin").write_bytes(uniq1)
    (tosort / "Gra (Disc 2) (Track 1).bin").write_bytes(uniq2)
    shared_src = tosort / "Gra (Track 2).bin"
    shared_src.write_bytes(shared)         # JEDEN plik, dopasowany przez obie gry
    idx = FileIndex(tmp_path / "idx.sqlite3"); idx.scan(tosort)
    entries = DatStore(dat_root, rom_root).discover()
    reports = match_store(entries, idx)

    def rules_fn(e):
        from chd_buddy.core.dirrules import DEFAULT_RULES
        r = dict(DEFAULT_RULES); r["format"] = "zip"; return r

    st, done, to_purge = convert_from_source(reports, rules_fn,
                                             {"settings": None}, index=idx)
    assert st.converted == 2
    # unikalne ścieżki obu dysków skasowane od razu
    assert not (tosort / "Gra (Disc 1) (Track 1).bin").exists()
    assert not (tosort / "Gra (Disc 2) (Track 1).bin").exists()
    # WSPÓŁDZIELONA ścieżka JESZCZE istnieje (odroczona) i jest w to_purge
    assert shared_src.exists()
    assert any(os.path.normcase(str(p)) == os.path.normcase(str(shared_src))
               for p in to_purge)
    purge_source_files(to_purge, index=idx)
    assert not shared_src.exists()          # skasowana dopiero na końcu


def test_convert_from_source_verifies_and_skips_on_mismatch(tmp_path, monkeypatch):
    """Gdy zawartość źródła NIE zgadza się z DAT-em → gra pominięta (fallback),
    finał NIE powstaje, źródło nietknięte."""
    import chd_buddy.core.scratch as sc
    from chd_buddy.core.convert import convert_from_source
    dat_root = tmp_path / "dats"; rom_root = tmp_path / "roms"; tosort = tmp_path / "ts"
    scratch = tmp_path / "ram"; scratch.mkdir()
    monkeypatch.setattr(sc, "pick_scratch_root",
                        lambda need, prefer=None, log=None, fallback=None: scratch)
    good = b"DOBRE" * 100
    _write_dat(dat_root / "nes.dat", "Nintendo - Nintendo Entertainment System",
               {"Gra (USA)": {"Gra (USA).nes": good}})
    tosort.mkdir()
    src = tosort / "Gra (USA).nes"
    src.write_bytes(good)
    idx = FileIndex(tmp_path / "idx.sqlite3"); idx.scan(tosort)
    entries = DatStore(dat_root, rom_root).discover()
    reports = match_store(entries, idx)
    # zepsuj plik PO skanie (indeks ma stare sumy, ale gather liczy na nowo)
    src.write_bytes(b"ZLE" * 100)

    def rules_fn(e):
        from chd_buddy.core.dirrules import DEFAULT_RULES
        r = dict(DEFAULT_RULES); r["format"] = "zip"; return r

    st, done, to_purge = convert_from_source(reports, rules_fn,
                                             {"settings": None}, index=idx)
    assert st.converted == 0 and not done and not to_purge
    assert not (rom_root / "Nintendo - Nintendo Entertainment System"
                / "Gra (USA).zip").exists()
    assert src.exists()                          # źródło nietknięte (fallback)


def test_purge_redundant_tosort_tracks(tmp_path: Path):
    """Gra JUŻ zrobiona na CHD (w docelowym) — jej luźne ścieżki wciąż w ToSort
    są kasowane; ale SHA-1 potrzebne NIEzaspokojonej grze są chronione."""
    from chd_buddy.core.convert import _purge_redundant_tosort_tracks
    dat_root = tmp_path / "dats"
    tosort = tmp_path / "ts"
    data = b"SCIEZKA-DANE" * 100
    _write_dat(dat_root / "ps.dat", "Sony - PlayStation",
               {"Gra": {"Gra.bin": data}})
    tosort.mkdir()
    loose = tosort / "Gra.bin"
    loose.write_bytes(data)                       # luźna kopia w ToSort
    idx = FileIndex(tmp_path / "idx.sqlite3"); idx.scan(tosort)
    game = DatStore(dat_root, tmp_path / "roms").discover()[0].load().games[0]
    del_pref = [os.path.normcase(str(tosort)).rstrip("\\/") + os.sep]
    sha1 = game.roms[0].sha1.lower()

    # CHRONIONE: SHA-1 potrzebne niezaspokojonej grze → nie kasuj
    n = _purge_redundant_tosort_tracks(game, idx, del_pref, {sha1},
                                       lambda m: None)
    assert n == 0 and loose.exists()

    # bez ochrony → skasowane z ToSort
    n = _purge_redundant_tosort_tracks(game, idx, del_pref, set(),
                                       lambda m: None)
    assert n == 1 and not loose.exists()

    # plik POZA ToSort (inny prefix) — nietykalny
    other = tmp_path / "gdzie_indziej"
    other.mkdir()
    (other / "Gra.bin").write_bytes(data)
    idx.scan(other)
    n = _purge_redundant_tosort_tracks(game, idx, del_pref, set(),
                                       lambda m: None)
    assert n == 0 and (other / "Gra.bin").exists()


def test_match_flags_bad_container_chd(tmp_path: Path):
    """CHD o ZŁYM kontenerze (gra DVD zrobiona jako CD) — mimo zgodnej treści
    (data_sha1==profil) NIE jest „komplet", tylko „do naprawy" (regresja: skan
    nie wykrywał DVD-jako-CD). Flaga bad_container z indeksu degraduje HAVE_CHD."""
    import hashlib
    from chd_buddy.core.datstore import DatStore
    from chd_buddy.core.matcher import match_game, RomState
    from chd_buddy.core.datfile import game_profile
    dat_root = tmp_path / "dats"; rom_root = tmp_path / "roms"
    _write_dat(dat_root / "ps2.dat", "Sony - PlayStation 2",
               {"Gra DVD": {"Gra DVD.iso": b"X" * 4096}})
    e = DatStore(dat_root, rom_root).discover()[0]; e.load()
    e.store_format = "chd"
    game = e.games[0]
    prof = game_profile(game.data_roms)
    canon = e.target_dir / f"{game.name}.chd"
    canon.parent.mkdir(parents=True, exist_ok=True); canon.write_bytes(b"CHD")
    idx = FileIndex(tmp_path / "i.sqlite3")
    h = hashlib.sha1(b"CHD").hexdigest()
    idx.record_file(canon, "00000000", "d41d8cd98f00b204e9800998ecf8427e", h)
    idx.set_data_sha1(canon, prof)

    idx.set_bad_container(canon, 1)              # gra DVD spakowana jako CD
    sts = match_game(e, game, idx)
    assert sts and sts[0].state == RomState.WRONG_NAME and sts[0].bad_container

    idx.set_bad_container(canon, 0)              # kontener poprawny
    sts = match_game(e, game, idx)
    assert sts[0].state == RomState.HAVE_CHD and not sts[0].bad_container


def test_purge_shared_track_reduced_to_single_copy(tmp_path: Path):
    """WSPÓLNY tor (chroniony, np. filler GD-ROM w wielu grach) NIE zostaje w
    dziesiątkach kopii — redukujemy do JEDNEJ w przebiegu; opróżnione podkatalogi
    kasujemy; kolejne gry ze wspólnym torem nie ruszają tej jednej kopii."""
    from chd_buddy.core.convert import _purge_redundant_tosort_tracks
    dat_root = tmp_path / "dats"; tosort = tmp_path / "ts"
    shared = b"SHARED-FILLER" * 100
    _write_dat(dat_root / "dc.dat", "Sega - Dreamcast",
               {"GameA": {"GameA (Track 2).bin": shared}})
    tosort.mkdir()
    d1 = tosort / "GameA"; d1.mkdir()
    (d1 / "GameA (Track 2).bin").write_bytes(shared)
    d2 = tosort / "GameB"; d2.mkdir()
    (d2 / "GameB (Track 2).bin").write_bytes(shared)     # ten sam SHA-1
    idx = FileIndex(tmp_path / "idx.sqlite3"); idx.scan(tosort, full=True)
    game = DatStore(dat_root, tmp_path / "roms").discover()[0].load().games[0]
    del_pref = [os.path.normcase(str(tosort)).rstrip("\\/") + os.sep]
    sha1 = game.roms[0].sha1.lower()
    kept: set = set()

    n = _purge_redundant_tosort_tracks(game, idx, del_pref, {sha1},
                                       lambda m: None, kept_shared=kept)
    remaining = list(tosort.rglob("*.bin"))
    assert n == 1 and len(remaining) == 1        # dokładnie 1 kopia została
    assert kept                                   # klucz wspólnego toru zapamiętany
    # jeden z podkatalogów (ten, którego kopię skasowano) zniknął
    assert not (d1.exists() and d2.exists())

    # druga gra ze wspólnym torem — NIE rusza tej jedynej kopii
    n2 = _purge_redundant_tosort_tracks(game, idx, del_pref, {sha1},
                                        lambda m: None, kept_shared=kept)
    assert n2 == 0 and len(list(tosort.rglob("*.bin"))) == 1


def test_purge_redundant_tosort_archive(tmp_path: Path):
    """ZIP w ToSort zawierający grę JUŻ zrobioną na CHD jest kasowany; ale ZIP,
    którego członek jest potrzebny NIEzaspokojonej grze — chroniony."""
    from chd_buddy.core.convert import _purge_redundant_tosort_tracks
    dat_root = tmp_path / "dats"
    tosort = tmp_path / "ts"; tosort.mkdir()
    data = b"BIN-DANE" * 100
    _write_dat(dat_root / "ps.dat", "Sony - PlayStation",
               {"Gra": {"Gra.bin": data}})
    # źródło jako ZIP w ToSort
    zpath = tosort / "Gra.zip"
    with zipfile.ZipFile(zpath, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("Gra.bin", data)
    idx = FileIndex(tmp_path / "idx.sqlite3"); idx.scan(tosort, full=True)
    game = DatStore(dat_root, tmp_path / "roms").discover()[0].load().games[0]
    del_pref = [os.path.normcase(str(tosort)).rstrip("\\/") + os.sep]
    sha1 = game.roms[0].sha1.lower()

    # CHRONIONE: sha1 potrzebne niezaspokojonej grze → ZIP zostaje
    assert _purge_redundant_tosort_tracks(game, idx, del_pref, {sha1},
                                          lambda m: None) == 0
    assert zpath.exists()
    # bez ochrony → ZIP skasowany
    assert _purge_redundant_tosort_tracks(game, idx, del_pref, set(),
                                          lambda m: None) == 1
    assert not zpath.exists()


def test_relink_verified_duplicate_replaces_physical_with_link(tmp_path, monkeypatch):
    """DZIECKO z WŁASNYM fizycznym CHD identycznym z rodzicem → fizyczna kopia
    skasowana, w jej miejscu LINK do rodzica (hardlink na tym samym woluminie,
    bez wymogu uprawnień); dziecko dzieli treść z rodzicem."""
    from chd_buddy.core.convert import _relink_verified_duplicate
    from chd_buddy.core.linker import same_file, is_link as _islink
    from chd_buddy.core.datfile import game_profile
    dat_root = tmp_path / "dats"
    data = b"TRESC-GRY" * 500
    _write_dat(dat_root / "ps.dat", "Sony - PlayStation",
               {"Gra": {"Gra.bin": data}})
    game = DatStore(dat_root, tmp_path / "roms").discover()[0].load().games[0]
    prof = game_profile(game.data_roms)

    pdir = tmp_path / "Full" / "Sony - PlayStation"; pdir.mkdir(parents=True)
    cdir = tmp_path / "1G1R" / "Sony - PlayStation"; cdir.mkdir(parents=True)
    parent = pdir / "Gra.chd"; parent.write_bytes(b"CHD-RODZICA" * 100)
    child = cdir / "Gra.chd"; child.write_bytes(b"CHD-DZIECKA-BLAD" * 100)
    idx = FileIndex(tmp_path / "idx.sqlite3")
    idx.scan(tmp_path / "Full"); idx.scan(tmp_path / "1G1R")
    idx.set_data_sha1(parent, prof)            # rodzic zweryfikowany po zawartości
    idx.set_data_sha1(child, prof)

    ok = _relink_verified_duplicate(child, parent, prof, idx, True, [False],
                                    False, lambda m: None)
    assert ok is True
    assert same_file(child, parent)                    # dziecko dzieli treść
    assert parent.is_file() and not os.path.islink(parent)   # rodzic nietknięty
    row = idx.lookup(child)
    # hardlink = zwykły plik w indeksie; is_link=1 tylko dla realnego symlinku
    assert row is not None and row["is_link"] == (1 if _islink(child) else 0)


def test_relink_verified_duplicate_safe_without_links(tmp_path):
    """Gdy symlinków NIE można zrobić (albo dry_run) → fizyczna kopia dziecka
    NIE jest kasowana (żadnych strat)."""
    from chd_buddy.core.convert import _relink_verified_duplicate
    parent = tmp_path / "parent.chd"; parent.write_bytes(b"P" * 100)
    child = tmp_path / "child.chd"; child.write_bytes(b"C" * 100)
    # brak uprawnień/wyłączone → nic nie kasujemy, zwraca False
    assert _relink_verified_duplicate(child, parent, None, None, False,
                                      [False], False, lambda m: None) is False
    assert child.is_file() and not os.path.islink(child)
    # dry_run → też nic nie ruszamy, ale zwraca True (podgląd)
    assert _relink_verified_duplicate(child, parent, None, None, True,
                                      [False], True, lambda m: None) is True
    assert child.is_file() and not os.path.islink(child)
    # rodzic NIE istnieje → pomiń (nie skasuj jedynej kopii)
    gone = tmp_path / "nie_ma.chd"
    assert _relink_verified_duplicate(child, gone, None, None, True,
                                      [False], False, lambda m: None) is False
    assert child.is_file()


def test_purge_child_loose_duplicates(tmp_path):
    """Luźne tory gry w katalogu DOCELOWYM (błędnie wypakowane) są kasowane, bo
    gra jest na CHD; plik .chd i sha1 chronione (needed) zostają."""
    from chd_buddy.core.convert import _purge_child_loose_duplicates
    dat_root = tmp_path / "dats"
    b1 = b"TOR-JEDEN" * 100
    b2 = b"TOR-DWA" * 100
    _write_dat(dat_root / "ps.dat", "Sony - PlayStation",
               {"Gra": {"Gra.bin": b1, "Gra.cue": b2}})
    game = DatStore(dat_root, tmp_path / "roms").discover()[0].load().games[0]
    tdir = tmp_path / "1G1R" / "Sony - PlayStation"; tdir.mkdir(parents=True)
    (tdir / "Gra.bin").write_bytes(b1)          # błędnie wypakowany tor
    (tdir / "Gra.cue").write_bytes(b2)
    (tdir / "Gra.chd").write_bytes(b"CHD" * 50)  # właściwy plik — NIE ruszać
    idx = FileIndex(tmp_path / "idx.sqlite3"); idx.scan(tmp_path / "1G1R")

    def _map():
        # mapa sha1→[ścieżki] luźnych plików (jak cache w convert_from_source);
        # budowana świeżo, bo między wywołaniami kasujemy pliki z indeksu
        m: dict = {}
        for row in idx.all_under(tdir, physical_only=True):
            p = row["path"]
            if p.lower().endswith(".chd") or row["missing"]:
                continue
            s = (row["sha1"] or "").lower()
            if s:
                m.setdefault(s, []).append(p)
        return m

    # dry_run: liczy, nic nie kasuje
    n = _purge_child_loose_duplicates(game, _map(), set(), idx, lambda m: None,
                                      dry_run=True)
    assert n == 2 and (tdir / "Gra.bin").exists()

    # chroniony sha1 jednego toru → skasowany tylko drugi
    sha1_bin = next(r.sha1.lower() for r in game.roms if r.name.endswith(".bin"))
    n = _purge_child_loose_duplicates(game, _map(), {sha1_bin}, idx,
                                      lambda m: None, dry_run=False)
    assert n == 1
    assert (tdir / "Gra.bin").exists()          # chroniony — został
    assert not (tdir / "Gra.cue").exists()      # skasowany
    assert (tdir / "Gra.chd").is_file()         # .chd nietknięty

    # bez ochrony → reszta luźnych skasowana, .chd zostaje
    n = _purge_child_loose_duplicates(game, _map(), set(), idx, lambda m: None,
                                      dry_run=False)
    assert n == 1 and not (tdir / "Gra.bin").exists()
    assert (tdir / "Gra.chd").is_file()


def test_purge_redundant_tosort_archive_crc_only(tmp_path: Path):
    """ZIP w ToSort z członkami BEZ SHA-1 (skan SZYBKI — tylko CRC32) jest i
    tak kasowany, gdy gra jest już na CHD. Regresja: kasowanie szukało wyłącznie
    po SHA-1, więc ZIP-y wciągnięte skanem szybkim nigdy nie znikały."""
    from chd_buddy.core.convert import _purge_redundant_tosort_tracks
    dat_root = tmp_path / "dats"
    tosort = tmp_path / "ts"; tosort.mkdir()
    data = b"BIN-DANE-3DO" * 100
    _write_dat(dat_root / "3do.dat", "Panasonic - 3DO Interactive Multiplayer",
               {"Gra": {"Gra.bin": data}})
    zpath = tosort / "Gra.zip"
    with zipfile.ZipFile(zpath, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("Gra.bin", data)
    idx = FileIndex(tmp_path / "idx.sqlite3"); idx.scan(tosort, full=False)
    game = DatStore(dat_root, tmp_path / "roms").discover()[0].load().games[0]
    # SYMULACJA STAREJ bazy „tylko CRC" (sprzed zmiany: nowe archiwa skanujemy
    # teraz PEŁNIE). Zerujemy SHA-1/MD5 członka, by sprawdzić fallback po CRC.
    idx._db.execute("UPDATE members SET sha1='', md5='' WHERE archive=?",
                    (str(zpath),))
    idx._db.commit()
    mem = idx._db.execute("SELECT sha1, crc32 FROM members WHERE archive=?",
                          (str(zpath),)).fetchone()
    assert (mem["sha1"] or "") == "" and mem["crc32"], "człon powinien mieć sam CRC"
    del_pref = [os.path.normcase(str(tosort)).rstrip("\\/") + os.sep]
    crc = game.roms[0].crc.lower().zfill(8); size = game.roms[0].size

    # CHRONIONE po CRC+rozmiar (potrzebne niezaspokojonej grze) → ZIP zostaje
    assert _purge_redundant_tosort_tracks(
        game, idx, del_pref, set(), lambda m: None,
        needed_crc={(crc, size)}) == 0
    assert zpath.exists()
    # bez ochrony → ZIP skasowany mimo braku SHA-1 u członka
    assert _purge_redundant_tosort_tracks(
        game, idx, del_pref, set(), lambda m: None) == 1
    assert not zpath.exists()


def test_convert_reports_auto_format(tmp_path: Path):
    """format=auto: kartridż→zip (bez narzędzi CHD/RVZ)."""
    dat_root = tmp_path / "dats"
    rom_root = tmp_path / "roms"
    data = b"ZELDA" * 100
    _write_dat(dat_root / "snes.dat",
               "Nintendo - Super Nintendo Entertainment System",
               {"Zelda (USA)": {"Zelda (USA).sfc": data}})
    d = rom_root / "Nintendo - Super Nintendo Entertainment System"
    d.mkdir(parents=True)
    (d / "Zelda (USA).sfc").write_bytes(data)
    idx = FileIndex(tmp_path / "idx.sqlite3")
    idx.scan(rom_root)
    entries = DatStore(dat_root, rom_root).discover()
    reports = match_store(entries, idx)

    def rules_fn(entry):
        from chd_buddy.core.dirrules import DEFAULT_RULES
        r = dict(DEFAULT_RULES); r["format"] = "auto"
        return r

    st = convert_reports(reports, rules_fn, {"settings": None}, index=idx)
    assert st.converted == 1
    assert (d / "Zelda (USA).zip").is_file()


def test_convert_reports_dry_run(tmp_path: Path):
    dat_root = tmp_path / "dats"
    rom_root = tmp_path / "roms"
    data = b"X" * 100
    _write_dat(dat_root / "nes.dat", "Nintendo - Nintendo Entertainment System",
               {"G": {"G.nes": data}})
    d = rom_root / "Nintendo - Nintendo Entertainment System"
    d.mkdir(parents=True); (d / "G.nes").write_bytes(data)
    idx = FileIndex(tmp_path / "idx.sqlite3"); idx.scan(rom_root)
    entries = DatStore(dat_root, rom_root).discover()
    reports = match_store(entries, idx)

    def rules_fn(e):
        from chd_buddy.core.dirrules import DEFAULT_RULES
        r = dict(DEFAULT_RULES); r["format"] = "zip"; return r

    st = convert_reports(reports, rules_fn, {"settings": None}, index=idx,
                         dry_run=True)
    assert st.converted == 1
    assert (d / "G.nes").exists()               # nic nie zmienione
    assert not (d / "G.zip").exists()


def test_purge_temp_artifacts(tmp_path):
    """Śmieci po przerwanej konwersji (chdbuddy_*, *.rtcheck.*) są kasowane —
    skaner je ignoruje, więc bez tego zostawały na dysku na zawsze."""
    from chd_buddy.core.convert import purge_temp_artifacts
    d = tmp_path / "ps2"
    (d / "chdbuddy_abc123").mkdir(parents=True)
    (d / "chdbuddy_abc123" / "Gra.chd.rtcheck.img").write_bytes(b"x" * 4096)
    (d / "Gra.chd.rtcheck.img").write_bytes(b"y" * 2048)
    (d / "Gra.chd").write_bytes(b"z" * 1024)          # prawdziwy plik
    n, size = purge_temp_artifacts([d])
    assert n >= 2 and size >= 2048
    assert (d / "Gra.chd").is_file()                  # nie ruszamy prawdziwych
    assert not (d / "Gra.chd.rtcheck.img").exists()
    assert not (d / "chdbuddy_abc123").exists()


def test_convert_skips_when_not_enough_free_space(tmp_path, monkeypatch):
    """Konwersja NIE startuje, gdy brakuje miejsca — inaczej pada w połowie
    i zostawia wypakowany obraz zapychający dysk."""
    import chd_buddy.core.convert as cv
    import chd_buddy.core.scratch as sc
    src = tmp_path / "Gra.iso"
    src.write_bytes(b"x" * (1 << 20))
    st = cv.ConvertStats()
    # NIGDZIE nie ma miejsca (RAM ani dysk) => scratch None => pomiń
    monkeypatch.setattr(sc, "pick_scratch_root", lambda need, prefer=None, log=None, fallback=None: None)
    called = {"n": 0}
    monkeypatch.setattr(cv, "disc_to_chd",
                        lambda *a, **k: called.__setitem__("n", 1))
    ok = cv._convert_one([src], tmp_path, "Gra", "chd", False, 1,
                         {"settings": None}, None, False, lambda m: None, st)
    assert ok is False and st.skipped == 1
    assert called["n"] == 0                # konwersja nawet nie ruszyła
    assert src.is_file()                   # źródło nietknięte


def test_convert_builds_on_scratch_deletes_source_then_moves(tmp_path, monkeypatch):
    """Konwersja buduje na SCRATCH, KASUJE źródło (zwalnia dysk docelowy),
    dopiero potem przenosi gotowy plik na miejsce — zajętość D: nie rośnie."""
    import chd_buddy.core.convert as cv
    import chd_buddy.core.scratch as sc
    target = tmp_path / "rom1" / "psx"
    target.mkdir(parents=True)
    scratch = tmp_path / "ram"
    scratch.mkdir()
    src = target / "Gra.iso"
    src.write_bytes(b"ORYGINAL" * 1000)
    order = []
    monkeypatch.setattr(sc, "pick_scratch_root", lambda need, prefer=None, log=None, fallback=None: scratch)

    def fake_pack(files, dst, log=lambda m: None, level=6, **kw):
        # zapisuje wyjscie na SCRATCH; zrodlo musi jeszcze istniec
        assert str(scratch) in str(dst)
        assert all(Path(f).exists() for f in files), "zrodlo skasowane za wczesnie!"
        Path(dst).write_bytes(b"SKONWERTOWANE")
        order.append("build")
        return cv.ConvertResult(True, dst=Path(dst))

    monkeypatch.setattr(cv, "pack_zip", fake_pack)
    st = cv.ConvertStats()
    ok = cv._convert_one([src], target, "Gra", "zip", False, 1,
                         {"settings": None}, None, False,
                         lambda m: order.append(f"log:{m}") if False else None, st)
    assert ok is True
    # zrodlo skasowane, finalny plik na MIEJSCU (nie na scratch)
    assert not src.exists()
    final = target / "Gra.zip"
    assert final.is_file() and final.read_bytes() == b"SKONWERTOWANE"
    # nic nie zostalo na scratch
    assert not any(scratch.iterdir())


def test_zip_incompatible_methods_detects(tmp_path: Path):
    """Wykrywanie niezgodnej kompresji ZIP (poza STORE/DEFLATE)."""
    from chd_buddy.core.convert import zip_incompatible_methods
    data = b"KOMPRESOWALNE" * 500
    ok = tmp_path / "ok.zip"
    with zipfile.ZipFile(ok, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("a.bin", data)
    assert zip_incompatible_methods(ok) == set()      # DEFLATE — zgodny
    bad = tmp_path / "bad.zip"
    with zipfile.ZipFile(bad, "w", zipfile.ZIP_BZIP2) as z:  # BZIP2 = niezgodny
        z.writestr("a.bin", data)
    assert zipfile.ZIP_BZIP2 in zip_incompatible_methods(bad)


def test_repack_zip_to_deflate_preserves_content(tmp_path: Path):
    """Repack niezgodnego ZIP-a (BZIP2) → DEFLATE: zawartość i nazwy zachowane,
    po repacku metoda zgodna."""
    from chd_buddy.core.convert import (repack_zip_to_deflate,
                                        zip_incompatible_methods)
    a = b"PLIK-A" * 1000; b = b"PLIK-B" * 800
    zp = tmp_path / "gra.zip"
    with zipfile.ZipFile(zp, "w", zipfile.ZIP_BZIP2) as z:
        z.writestr("gra.z64", a); z.writestr("gra.txt", b)
    assert zip_incompatible_methods(zp)               # przed: niezgodny
    r = repack_zip_to_deflate(zp, level=6)
    assert r.ok
    assert zip_incompatible_methods(zp) == set()      # po: zgodny (deflate)
    with zipfile.ZipFile(zp) as z:
        assert z.read("gra.z64") == a and z.read("gra.txt") == b
        assert all(i.compress_type in (0, 8) for i in z.infolist())


@pytest.mark.tz_real
def test_repack_zip_deflate_makes_torrentzip_then_noop(tmp_path: Path):
    """0.6.95: deflate, ale nie TorrentZip → przepakowany do TorrentZip;
    drugi raz — nietknięty (już w tej postaci)."""
    from chd_buddy.core.convert import repack_zip_to_deflate
    from chd_buddy.core.torrentzip import torrentzip_status
    zp = tmp_path / "d.zip"
    with zipfile.ZipFile(zp, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("x.bin", b"DANE" * 100)
    assert torrentzip_status(zp) == 0
    assert repack_zip_to_deflate(zp, level=6).ok
    assert torrentzip_status(zp) == 1
    before = zp.read_bytes()
    assert repack_zip_to_deflate(zp, level=6).ok and zp.read_bytes() == before
    with zipfile.ZipFile(zp) as z:
        assert z.read("x.bin") == b"DANE" * 100


def test_pack_zip_method_zstd_if_available(tmp_path: Path):
    """Gdy Python wspiera ZSTD w ZIP — pack_zip method='zstd' go użyje."""
    zst = getattr(zipfile, "ZIP_ZSTANDARD", None)
    if zst is None:
        import pytest
        pytest.skip("Python bez ZIP_ZSTANDARD (<3.14)")
    from chd_buddy.core.convert import pack_zip
    data = b"DANE-DO-ZSTD" * 500
    f = tmp_path / "a.bin"; f.write_bytes(data)
    dst = tmp_path / "z.zip"
    assert pack_zip([f], dst, method="zstd").ok
    with zipfile.ZipFile(dst) as z:
        assert z.infolist()[0].compress_type == zst
        assert z.read("a.bin") == data


def test_chd_synthesizes_cue_for_bare_bins(tmp_path, monkeypatch):
    """Gołe .bin bez cue → SYNTETYZUJEMY cue (tor 1 = dane, reszta AUDIO) i
    wołamy createcd na CUE, nigdy na gołym binie (anty-zawieszenie). Kolejność
    torów wg '(Track N)'."""
    import chd_buddy.core.convert as cv
    from chd_buddy.core.convert import _convert_one, ConvertStats
    target = tmp_path / "naomi2"; target.mkdir()
    b1 = target / "gra (Track 1).bin"; b1.write_bytes(b"BIN1" * 100)
    b2 = target / "gra (Track 2).bin"; b2.write_bytes(b"BIN2" * 100)
    seen = {}

    def fake_disc_to_chd(main, dst, chdman, settings, *, log=None,
                         on_progress=None):
        seen["main"] = Path(main).name
        seen["cue_text"] = Path(main).read_text(encoding="utf-8")
        Path(dst).write_bytes(b"CHD")
        return cv.ConvertResult(True, dst=Path(dst))
    monkeypatch.setattr(cv, "disc_to_chd", fake_disc_to_chd)
    import chd_buddy.core.scratch as sc
    scratch = tmp_path / "ram"; scratch.mkdir()
    monkeypatch.setattr(sc, "pick_scratch_root",
                        lambda need, prefer=None, log=None, fallback=None: scratch)
    tools = {"settings": None, "chdman": object()}
    st = ConvertStats()
    # game=None → strażnik treści pominięty; sprawdzamy samą syntezę cue
    ok = _convert_one([b1, b2], target, "gra", "chd", False, 2, tools, None,
                      False, lambda m: None, st)
    assert ok is True
    assert seen["main"].endswith(".cue")               # createcd z CUE, nie z binu
    assert "MODE1/2352" in seen["cue_text"]            # tor 1 = dane
    assert "AUDIO" in seen["cue_text"]                 # tor 2 = audio
    # kolejność: Track 1 przed Track 2
    assert (seen["cue_text"].index("gra (Track 1).bin")
            < seen["cue_text"].index("gra (Track 2).bin"))
    # tymczasowy cue posprzątany (nie zostaje w docelowym)
    assert not list(target.glob("*.chdbuddy_synth.cue"))


def _stub_deep_ok(monkeypatch, profile):
    """Podstawia deep_identify tak, by strażnik treści potwierdził tożsamość."""
    import chd_buddy.core.deepcheck as _dc
    monkeypatch.setattr(_dc, "deep_identify",
                        lambda *a, **k: _dc.DeepResult(ok=True, sha1=profile))


def test_disc_chd_assembled_from_scattered_tracks_without_cue(
        tmp_path, monkeypatch):
    """SKŁADANIE gry-płyty z ROZPROSZONYCH torów: jeden tor luźno, drugi w ZIP,
    BEZ cue nigdzie. Program zbiera oba po treści, SYNTETYZUJE cue i buduje CHD
    (createcd z cue). Kontener≠gra, gra rozproszona po plikach/archiwach."""
    import zipfile
    import chd_buddy.core.convert as cv
    import chd_buddy.core.scratch as sc
    from chd_buddy.core.convert import convert_from_source
    from chd_buddy.core.datstore import DatStore
    from chd_buddy.core.matcher import match_store
    from chd_buddy.core.datfile import game_profile
    dat_root = tmp_path / "dats"; rom_root = tmp_path / "roms"
    tosort = tmp_path / "ts"; tosort.mkdir()
    scratch = tmp_path / "ram"; scratch.mkdir()
    monkeypatch.setattr(sc, "pick_scratch_root",
                        lambda need, prefer=None, log=None, fallback=None: scratch)
    b1 = b"MAIN-DATA" * 500      # największy tor DANYCH (luźno)
    b2 = b"AUDIO-TRK" * 100      # drugi tor (w ZIP)
    cue_dat = b'FILE "gra (Track 1).bin" BINARY\n'    # cue jest w DAT…
    _write_dat(dat_root / "naomi2" / "n.dat", "Arcade - Sega - Naomi 2",
               {"gra": {"gra.cue": cue_dat, "gra (Track 1).bin": b1,
                        "gra (Track 2).bin": b2}})
    # …ale ŹRÓDŁA: Track 1 LUŹNO, Track 2 w ZIP, cue NIGDZIE
    (tosort / "gra (Track 1).bin").write_bytes(b1)
    with zipfile.ZipFile(tosort / "inne.zip", "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("gra (Track 2).bin", b2)
    idx = FileIndex(tmp_path / "idx.sqlite3"); idx.scan(tosort, full=True)
    entries = DatStore(dat_root, rom_root).discover()
    for e in entries:
        e.store_format = "chd"

    def rules_fn(e):
        from chd_buddy.core.dirrules import DEFAULT_RULES
        r = dict(DEFAULT_RULES); r["format"] = "chd"; return r

    seen = {}

    def fake_disc_to_chd(main, dst, chdman, settings, *, log=None,
                         on_progress=None):
        seen["main"] = Path(main).name
        seen["cue_text"] = Path(main).read_text(encoding="utf-8")
        seen["siblings"] = sorted(p.name for p in Path(main).parent.iterdir())
        Path(dst).write_bytes(b"CHD-OK")
        return cv.ConvertResult(True, dst=Path(dst))
    monkeypatch.setattr(cv, "disc_to_chd", fake_disc_to_chd)
    prof = game_profile(entries[0].games[0].data_roms)
    _stub_deep_ok(monkeypatch, prof)                # strażnik potwierdza treść
    reports = match_store(entries, idx)
    tools = {"settings": type("S", (), {"scratch_dir": "", "threads": 0})(),
             "chdman": object()}
    st, done, _ = convert_from_source(reports, rules_fn, tools, index=idx,
                                      dry_run=False)
    chd = entries[0].target_dir / "gra.chd"
    assert chd.is_file() and chd.read_bytes() == b"CHD-OK"
    assert st.converted == 1 and done
    assert seen["main"].endswith(".cue")            # cue ZSYNTETYZOWANY
    # oba tory zebrane obok cue (z ich DAT-owymi nazwami)
    assert "gra (Track 1).bin" in seen["siblings"]
    assert "gra (Track 2).bin" in seen["siblings"]


def test_disc_archive_to_chd_uses_internal_cue(tmp_path, monkeypatch):
    """CHD budowany WPROST z archiwum płyty: wypakowuje cue+biny (nazwy jak w
    środku) i woła createcd na CUE (nie na gołym binie), z binami obok."""
    import zipfile
    import chd_buddy.core.convert as cv
    from chd_buddy.core.convert import disc_archive_to_chd
    arch = tmp_path / "Gra (World).zip"
    with zipfile.ZipFile(arch, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("Gra (World).cue", 'FILE "Gra (World) (Track 1).bin" BINARY\n')
        z.writestr("Gra (World) (Track 1).bin", b"BIN1" * 100)
        z.writestr("Gra (World) (Track 2).bin", b"BIN2" * 100)
    seen = {}
    def fake_disc_to_chd(main, dst, chdman, settings, *, log=None, on_progress=None):
        # createcd dostaje CUE, a biny są obok (nazwy z cue)
        seen["main"] = main.name
        seen["siblings"] = sorted(p.name for p in main.parent.iterdir())
        Path(dst).write_bytes(b"CHD")
        return cv.ConvertResult(True, dst=Path(dst))
    monkeypatch.setattr(cv, "disc_to_chd", fake_disc_to_chd)
    scratch = tmp_path / "ram"; scratch.mkdir()
    (tmp_path / "out").mkdir()
    r = disc_archive_to_chd(arch, tmp_path / "out" / "Gra (World).chd",
                            object(), None, scratch=scratch, log=lambda m: None)
    assert r is not None and r.ok
    assert seen["main"] == "Gra (World).cue"                 # createcd z CUE
    assert "Gra (World) (Track 1).bin" in seen["siblings"]   # biny obok cue
    assert "Gra (World) (Track 2).bin" in seen["siblings"]


def test_disc_archive_to_chd_no_cue_returns_none(tmp_path, monkeypatch):
    """Archiwum bez cue/gdi/iso → None (nie próbujemy createcd na gołym binie)."""
    import zipfile
    import chd_buddy.core.convert as cv
    from chd_buddy.core.convert import disc_archive_to_chd
    arch = tmp_path / "golebiny.zip"
    with zipfile.ZipFile(arch, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("Track 1.bin", b"X" * 50); z.writestr("Track 2.bin", b"Y" * 50)
    monkeypatch.setattr(cv, "disc_to_chd",
                        lambda *a, **k: pytest_fail())
    scratch = tmp_path / "ram"; scratch.mkdir()
    r = disc_archive_to_chd(arch, tmp_path / "o.chd", object(), None,
                            scratch=scratch, log=lambda m: None)
    assert r is None


def pytest_fail():
    raise AssertionError("disc_to_chd nie powinno być wołane bez cue")


def test_convert_from_source_builds_chd_from_archive_when_dat_cue_mismatch(
        tmp_path, monkeypatch):
    """Gra-płyta→CHD: DAT-owy cue ma INNE nazwy niż cue w archiwum (→ cue wg DAT
    „MISSING"), ale program buduje CHD z cue, który JEST w archiwum. Bez gołego
    binu, bez zawieszenia."""
    import zipfile
    import chd_buddy.core.convert as cv
    import chd_buddy.core.scratch as sc
    from chd_buddy.core.convert import convert_from_source
    from chd_buddy.core.datstore import DatStore
    from chd_buddy.core.matcher import match_store
    dat_root = tmp_path / "dats"; rom_root = tmp_path / "roms"
    tosort = tmp_path / "ts"; tosort.mkdir()
    scratch = tmp_path / "ram"; scratch.mkdir()
    monkeypatch.setattr(sc, "pick_scratch_root",
                        lambda need, prefer=None, log=None, fallback=None: scratch)
    b1 = b"TRACK-ONE" * 100; b2 = b"TRACK-TWO" * 100
    cue_dat = 'FILE "gra - (Track 1).bin" BINARY\n'.encode()   # cue z DAT (dash)
    cue_src = 'FILE "gra (Track 1).bin" BINARY\n'.encode()     # cue w zipie (inny)
    _write_dat(dat_root / "naomi2" / "n.dat", "Arcade - Sega - Naomi 2",
               {"gra": {"gra.cue": cue_dat, "gra (Track 1).bin": b1,
                        "gra (Track 2).bin": b2}})
    # ToSort: archiwum z INNYM cue (nazwy pasujące do binów) + biny
    z = tosort / "gra.zip"
    with zipfile.ZipFile(z, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("gra.cue", cue_src)          # inny content → wg DAT „missing"
        zf.writestr("gra (Track 1).bin", b1)
        zf.writestr("gra (Track 2).bin", b2)
    idx = FileIndex(tmp_path / "idx.sqlite3"); idx.scan(tosort, full=True)
    entries = DatStore(dat_root, rom_root).discover()
    for e in entries:
        e.store_format = "chd"

    def rules_fn(e):
        from chd_buddy.core.dirrules import DEFAULT_RULES
        r = dict(DEFAULT_RULES); r["format"] = "chd"; return r

    def fake_disc_to_chd(main, dst, chdman, settings, *, log=None, on_progress=None):
        assert main.suffix.lower() == ".cue"     # createcd z CUE, nie z binu
        Path(dst).write_bytes(b"CHD-CONTENT")
        return cv.ConvertResult(True, dst=Path(dst))
    monkeypatch.setattr(cv, "disc_to_chd", fake_disc_to_chd)
    # STRAŻNIK TREŚCI: atrapa deep_identify potwierdza tożsamość zbudowanego CHD
    # z grą (w realu ekstrahuje i liczy game_profile).
    import chd_buddy.core.deepcheck as _dc
    from chd_buddy.core.datfile import game_profile as _gp
    _prof = _gp(entries[0].games[0].data_roms)
    monkeypatch.setattr(_dc, "deep_identify",
                        lambda *a, **k: _dc.DeepResult(ok=True, sha1=_prof))
    reports = match_store(entries, idx)
    tools = {"settings": type("S", (), {"scratch_dir": "", "threads": 0})(),
             "chdman": object()}
    st, done, _ = convert_from_source(reports, rules_fn, tools, index=idx,
                                      dry_run=False)
    chd = entries[0].target_dir / "gra.chd"
    assert chd.is_file() and chd.read_bytes() == b"CHD-CONTENT"   # CHD z archiwum
    assert st.converted == 1 and done


def test_disc_archive_chd_rejects_wrong_content(tmp_path, monkeypatch):
    """STRAŻNIK: gdy zbudowany CHD ma treść INNEJ gry (cudze archiwum trafione
    przez współdzielony tor), NIE umieszczamy pliku i NIE kasujemy źródła.
    Regresja: Virtua Striker 3 zapisywany jako „Dynamic Golf" itd."""
    import zipfile
    import chd_buddy.core.convert as cv
    import chd_buddy.core.scratch as sc
    import chd_buddy.core.deepcheck as _dc
    from chd_buddy.core.convert import convert_from_source
    from chd_buddy.core.datstore import DatStore
    from chd_buddy.core.matcher import match_store
    dat_root = tmp_path / "dats"; rom_root = tmp_path / "roms"
    tosort = tmp_path / "ts"; tosort.mkdir()
    scratch = tmp_path / "ram"; scratch.mkdir()
    monkeypatch.setattr(sc, "pick_scratch_root",
                        lambda need, prefer=None, log=None, fallback=None: scratch)
    b1 = b"MAIN-DATA-TRACK" * 100      # największy tor DANYCH — UNIKALNY dla gry
    shared = b"SHARED"                 # tor współdzielony (mały)
    cue_dat = 'FILE "gra - (Track 1).bin" BINARY\n'.encode()
    cue_src = 'FILE "gra (Track 1).bin" BINARY\n'.encode()
    _write_dat(dat_root / "naomi2" / "n.dat", "Arcade - Sega - Naomi 2",
               {"gra": {"gra.cue": cue_dat, "gra (Track 1).bin": b1,
                        "gra (Track 2).bin": shared}})
    # Archiwum ma NAJWIĘKSZY tor danych gry, ale zbudowany CHD to inna treść.
    z = tosort / "gra.zip"
    with zipfile.ZipFile(z, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("gra.cue", cue_src)
        zf.writestr("gra (Track 1).bin", b1)
        zf.writestr("gra (Track 2).bin", shared)
    idx = FileIndex(tmp_path / "idx.sqlite3"); idx.scan(tosort, full=True)
    entries = DatStore(dat_root, rom_root).discover()
    for e in entries:
        e.store_format = "chd"

    def rules_fn(e):
        from chd_buddy.core.dirrules import DEFAULT_RULES
        r = dict(DEFAULT_RULES); r["format"] = "chd"; return r

    def fake_disc_to_chd(main, dst, chdman, settings, *, log=None,
                         on_progress=None):
        Path(dst).write_bytes(b"WRONG-GAME-CONTENT")
        return cv.ConvertResult(True, dst=Path(dst))
    monkeypatch.setattr(cv, "disc_to_chd", fake_disc_to_chd)
    # deep_identify NIE potwierdza tożsamości (treść inna) → ok=False
    monkeypatch.setattr(_dc, "deep_identify",
                        lambda *a, **k: _dc.DeepResult(ok=False))
    reports = match_store(entries, idx)
    tools = {"settings": type("S", (), {"scratch_dir": "", "threads": 0})(),
             "chdman": object()}
    st, done, _ = convert_from_source(reports, rules_fn, tools, index=idx,
                                      dry_run=False)
    chd = entries[0].target_dir / "gra.chd"
    assert not chd.exists()             # NIE umieszczono złej treści
    assert st.converted == 0 and not done
    assert z.is_file()                  # źródło NIE skasowane


def test_conv_scratch_prefers_ramdisk_over_budget_disk(monkeypatch):
    """`scratch_override` (dysk z budżetu ×10) to FALLBACK, nie wymuszenie: mała
    gra idzie na RAM-dysk (pick_scratch_root go preferuje), a NIE na dysk budżetu
    (NAS Z:). Wcześniej override zwracany OD RAZU → nawet mała gra na NAS."""
    from types import SimpleNamespace
    import chd_buddy.core.convert as cv
    calls = {}

    def fake_pick(need, prefer=None, log=None, fallback=None):
        calls["need"] = need
        calls["fallback"] = fallback
        return Path("R:/chdbuddy_scratch")            # RAM-dysk się mieści

    monkeypatch.setattr("chd_buddy.core.scratch.pick_scratch_root", fake_pick)
    roms = [SimpleNamespace(size=2 * 1024**3, name="g.iso")]
    got = cv._conv_scratch_for(
        roms, "chd", Path("Z:/ROMS/ps2"), "Z:/chdbuddy_scratch",
        {"settings": SimpleNamespace(scratch_dir="")}, "Game", lambda m: None)
    assert str(got).upper().startswith("R:")           # RAM-dysk, nie Z:
    assert calls["fallback"] == "Z:/chdbuddy_scratch"  # override JAKO fallback
    assert calls["need"] < 10 * 1024**3                # need per-gra, NIE ×10


def test_conv_scratch_falls_back_to_budget_when_ram_too_small(monkeypatch):
    """Gdy nic się nie mieści na RAM-dysku (duża gra) — scratch spada na dysk
    budżetu (`scratch_override`), a nie zwraca None."""
    from types import SimpleNamespace
    import chd_buddy.core.convert as cv
    monkeypatch.setattr("chd_buddy.core.scratch.pick_scratch_root",
                        lambda *a, **k: None)          # RAM za mały, brak innego
    got = cv._conv_scratch_for(
        [SimpleNamespace(size=35 * 1024**3, name="g.iso")], "chd",
        Path("Z:/ROMS/ps2"), "Z:/scratch",
        {"settings": SimpleNamespace(scratch_dir="")}, "Big", lambda m: None)
    assert str(got) == str(Path("Z:/scratch"))         # fallback na dysk budżetu


def test_rmdir_if_empty_removes_only_empty(tmp_path: Path):
    """`_rmdir_if_empty`: pusty katalog znika, niepusty zostaje (cicho)."""
    from chd_buddy.core.convert import _rmdir_if_empty
    empty = tmp_path / "Gierka (USA)"
    empty.mkdir()
    _rmdir_if_empty(empty)
    assert not empty.exists(), "pusty katalog powinien zniknąć"

    full = tmp_path / "Inna (USA)"
    full.mkdir()
    (full / "x.bin").write_bytes(b"x")
    _rmdir_if_empty(full)
    assert full.exists(), "niepusty katalog musi zostać"

    # nieistniejący → bez wyjątku
    _rmdir_if_empty(tmp_path / "nie ma takiego")


def test_purge_child_loose_removes_emptied_subdir(tmp_path: Path):
    """Po skasowaniu luźnych torów gry-na-CHD znika też pusty podkatalog gry."""
    from chd_buddy.core.convert import _purge_child_loose_duplicates
    from chd_buddy.core.fileindex import FileIndex

    class _G:  # atrapa gry: dwa tory z sumami
        name = "Gierka (USA)"
        class _R:
            def __init__(self, sha1): self.sha1 = sha1
        roms = [_R("a"*40), _R("b"*40)]

    gdir = tmp_path / "gamecube" / "Gierka (USA)"
    gdir.mkdir(parents=True)
    p1 = gdir / "Gierka (USA) (Track 1).bin"; p1.write_bytes(b"1")
    p2 = gdir / "Gierka (USA) (Track 2).bin"; p2.write_bytes(b"2")
    idx = FileIndex(tmp_path / "idx.sqlite3")
    loose = {"a"*40: [str(p1)], "b"*40: [str(p2)]}
    n = _purge_child_loose_duplicates(_G(), loose, set(), idx, lambda m: None, False)
    assert n == 2
    assert not p1.exists() and not p2.exists()
    assert not gdir.exists(), "opustoszały podkatalog gry powinien zniknąć"


def test_purge_loose_on_verified_chd_standalone(tmp_path: Path):
    """Samodzielny, bezpieczny przebieg: gra na ZWERYFIKOWANYM CHD → kasuje luźne
    tory obok + pusty podkatalog; CHD zostaje. Nie wymaga pełnego obrazu (bezpieczny
    po Przerwaniu)."""
    from chd_buddy.core.convert import purge_loose_on_verified_chd
    from chd_buddy.core.datfile import game_profile
    dat_root = tmp_path / "dats"
    roms = tmp_path / "roms"
    bind = b"DANE-TORU" * 200
    cued = b"CUE-OPIS" * 8
    _write_dat(dat_root / "ps.dat", "Sony - PlayStation",
               {"Gra": {"Gra.cue": cued, "Gra (Track 1).bin": bind}})
    entry = DatStore(dat_root, roms).discover()[0].load()
    tdir = entry.target_dir
    game = entry.games[0]
    prof = game_profile(game.data_roms)
    assert prof

    tdir.mkdir(parents=True, exist_ok=True)
    chd = tdir / "Gra.chd"
    chd.write_bytes(b"CHD-TRESC" * 50)              # atrapa gotowego CHD
    gsub = tdir / "Gra"
    gsub.mkdir()
    lcue = gsub / "Gra.cue"; lcue.write_bytes(cued)
    lbin = gsub / "Gra (Track 1).bin"; lbin.write_bytes(bind)

    idx = FileIndex(tmp_path / "idx.sqlite3")
    idx.scan(tdir)                                  # zindeksuj chd + luźne
    idx.set_data_sha1(chd, prof)                    # CHD ZWERYFIKOWANY (treść gry)

    reports = match_store([entry], idx)
    n = purge_loose_on_verified_chd(reports, lambda e: {"format": "auto"}, idx,
                                    dry_run=False)
    assert n >= 2, f"powinno skasować luźne tory, skasowano {n}"
    assert not lbin.exists() and not lcue.exists(), "luźne tory zostały"
    assert not gsub.exists(), "pusty podkatalog gry powinien zniknąć"
    assert chd.exists(), "CHD musi zostać"


def test_purge_not_blocked_by_missing_game_sharing_track(tmp_path: Path):
    """Współdzielony tor gry-na-CHD NIE jest chroniony przez grę BRAKUJĄCĄ, która
    ten tor „potrzebuje" (nie powstanie — brak toru danych). Bez tego całe
    dreamcast zostawało nietknięte (każdy tor chroniła jakaś MISSING gra)."""
    from chd_buddy.core.convert import purge_loose_on_verified_chd
    from chd_buddy.core.datfile import game_profile
    dat_root = tmp_path / "dats"; roms = tmp_path / "roms"
    dataA = b"A-DANE" * 300
    aud = b"WSPOLNE-AUDIO" * 300          # tor współdzielony A i B
    dataB = b"B-DANE" * 300              # unikalny tor danych B (NIEobecny → B missing)
    _write_dat(dat_root / "ps.dat", "Sony - PlayStation", {
        "Gra A": {"Gra A.cue": b"cueA", "Gra A (Track 1).bin": dataA,
                  "Gra A (Track 2).bin": aud},
        "Gra B": {"Gra B.cue": b"cueB", "Gra B (Track 1).bin": dataB,
                  "Gra B (Track 2).bin": aud},
    })
    entry = DatStore(dat_root, roms).discover()[0].load()
    tdir = entry.target_dir; tdir.mkdir(parents=True, exist_ok=True)
    gА = next(g for g in entry.games if g.name == "Gra A")
    # A na ZWERYFIKOWANYM CHD + luźne tory A (w tym współdzielony audio) w podfolderze
    chdA = tdir / "Gra A.chd"; chdA.write_bytes(b"CHD" * 100)
    sub = tdir / "Gra A"; sub.mkdir()
    (sub / "Gra A.cue").write_bytes(b"cueA")
    (sub / "Gra A (Track 1).bin").write_bytes(dataA)
    (sub / "Gra A (Track 2).bin").write_bytes(aud)   # współdzielony — B go „potrzebuje"
    # B: brak toru DANYCH (Track 1) → B jest MISSING/unbuildable; audio ma przez A
    idx = FileIndex(tmp_path / "idx.sqlite3"); idx.scan(tdir)
    idx.set_data_sha1(chdA, game_profile(gА.data_roms))

    reports = match_store([entry], idx)
    n = purge_loose_on_verified_chd(reports, lambda e: {"format": "auto"}, idx,
                                    dry_run=False)
    assert not (sub / "Gra A (Track 2).bin").exists(), \
        "współdzielony tor A NIE został skasowany — chroni go MISSING gra B (bug)"
    assert not sub.exists(), "podkatalog A powinien zniknąć po skasowaniu torów"
    assert chdA.exists()
    assert n >= 3


# --- Regresje z recenzji (0.6.31) ---------------------------------------

def test_link_child_refuses_missing_parent(tmp_path):
    """Finding 3: nie tworzymy WISZĄCEGO symlinku do rodzica, którego (jeszcze)
    nie ma — potok zlecił go asynchronicznie albo build się nie powiódł."""
    import chd_buddy.core.convert as cv
    logs: list = []
    child = tmp_path / "child.chd"
    parent = tmp_path / "parent.chd"          # NIE istnieje
    ok = cv._link_child_to_parent(child, parent, True, [False], False, logs.append)
    assert ok is False and not child.exists()
    assert any("rodzic jeszcze nie istnieje" in m for m in logs)


def test_finalize_skips_source_purge_when_hash_failed(monkeypatch):
    """Finding 5: gdy hash finału padł (("","","")) — NIE kasujemy źródeł (plik
    niepotwierdzony, brak wpisu w indeksie); przy udanym haszu — kasujemy."""
    import chd_buddy.core.convert as cv
    from types import SimpleNamespace
    calls = {"purge": 0, "recorded": []}
    monkeypatch.setattr(
        cv, "_defer_or_purge_game_sources",
        lambda *a, **k: calls.__setitem__("purge", calls["purge"] + 1))

    class _Idx:
        def record_file(self, final, c, m, s):
            calls["recorded"].append(str(final))

    job = {"final": Path("out.rvz"), "fmt": "rvz", "game": object(), "sts": []}
    st = SimpleNamespace(converted=0)
    # 1) hash padł → źródła ZOSTAJĄ, nic nie zapisane
    cv._conv_finalize_phase(job, ("", "", ""), _Idx(), None, st, {}, [],
                            lambda *_: None)
    assert calls["purge"] == 0 and calls["recorded"] == []
    # 2) hash OK → zapis do indeksu + kasowanie źródeł
    cv._conv_finalize_phase(job, ("aa", "bb", "cc"), _Idx(), None, st, {}, [],
                            lambda *_: None)
    assert calls["purge"] == 1 and calls["recorded"] == [str(Path("out.rvz"))]


def test_convert_from_source_skips_game_already_on_verified_chd(tmp_path, monkeypatch):
    """POSTĘP PRZERWANEJ NAPRAWY: raport (z ostatniego skanu) mówi „luźna", ale w
    indeksie JEST już zweryfikowany <gra>.chd (poprzedni, przerwany przebieg go
    zrobił i zacommitował). Ponowna naprawa „z przepisu" NIE może budować CHD od
    nowa — żywy strażnik `_disc_on_verified_chd` pomija grę."""
    import zipfile
    import chd_buddy.core.convert as cv
    import chd_buddy.core.scratch as sc
    from chd_buddy.core.convert import convert_from_source
    from chd_buddy.core.datstore import DatStore
    from chd_buddy.core.matcher import match_store
    from chd_buddy.core.datfile import game_profile
    dat_root = tmp_path / "dats"; rom_root = tmp_path / "roms"
    tosort = tmp_path / "ts"; tosort.mkdir()
    scratch = tmp_path / "ram"; scratch.mkdir()
    monkeypatch.setattr(sc, "pick_scratch_root",
                        lambda need, prefer=None, log=None, fallback=None: scratch)
    b1 = b"MAIN-DATA" * 500
    _write_dat(dat_root / "3do" / "n.dat", "Panasonic - 3DO Interactive Multiplayer",
               {"gra": {"gra.cue": b'FILE "gra (Track 1).bin" BINARY\n',
                        "gra (Track 1).bin": b1}})
    (tosort / "gra (Track 1).bin").write_bytes(b1)   # luźne źródło (jak w raporcie)
    idx = FileIndex(tmp_path / "idx.sqlite3"); idx.scan(tosort, full=True)
    entries = DatStore(dat_root, rom_root).discover()
    for e in entries:
        e.store_format = "chd"
    # RAPORT budujemy TERAZ (gra „luźna" — CHD jeszcze nie ma) → stan sprzed
    # przerwanego przebiegu.
    reports = match_store(entries, idx)

    def rules_fn(e):
        from chd_buddy.core.dirrules import DEFAULT_RULES
        r = dict(DEFAULT_RULES); r["format"] = "chd"; return r

    # …a TERAZ w docelowym pojawia się gotowy, zweryfikowany CHD (poprzedni run):
    tdir = entries[0].target_dir; tdir.mkdir(parents=True, exist_ok=True)
    chd = tdir / "gra.chd"; chd.write_bytes(b"CHD-DONE")
    prof = game_profile(entries[0].games[0].data_roms)
    idx.record_file(chd, "00000000", "0" * 32, "a" * 40)
    idx.set_data_sha1(chd, prof)

    called = {"n": 0}

    def fake_disc_to_chd(main, dst, chdman, settings, *, log=None, on_progress=None):
        called["n"] += 1
        Path(dst).write_bytes(b"NEW")
        return cv.ConvertResult(True, dst=Path(dst))
    monkeypatch.setattr(cv, "disc_to_chd", fake_disc_to_chd)

    tools = {"settings": type("S", (), {"scratch_dir": "", "threads": 0})(),
             "chdman": object()}
    canon: list = []
    st, done, _ = convert_from_source(reports, rules_fn, tools, index=idx,
                                      dry_run=False,
                                      on_converted=lambda p: canon.append(Path(p)))
    assert called["n"] == 0, "zbudował CHD mimo gotowego, zweryfikowanego w indeksie"
    assert st.converted == 0
    assert f"{id(entries[0])}::gra" in done       # oznaczona jako zrobiona (skip placement)
    assert chd.read_bytes() == b"CHD-DONE"        # istniejący CHD nietknięty
    # KRYTYCZNE: istniejący CHD zarejestrowany jako KANONICZNY → clean go NIE
    # zmiecie do ToSort (regresja 0.6.39 → fix 0.6.44).
    assert chd in canon, "pominięty CHD nie zarejestrowany jako kanoniczny"


def test_convert_from_source_dry_run_registers_planned_final(tmp_path: Path,
                                                             monkeypatch):
    """PODGLĄD: planowany finał (<gra>.zip) jest zgłaszany jako DOCELOWY
    (on_converted) — jak w prawdziwej naprawie. Inaczej podgląd sprzątania
    pokazywał „TOSORT <gra>.zip" dla pliku, który ta konwersja nadpisze. Źródło
    w podglądzie nietknięte i na liście do skasowania."""
    import chd_buddy.core.scratch as sc
    from chd_buddy.core.convert import convert_from_source
    dat_root = tmp_path / "dats"; rom_root = tmp_path / "roms"
    tosort = tmp_path / "tosort"; tosort.mkdir()
    monkeypatch.setattr(sc, "pick_scratch_root",
                        lambda need, prefer=None, log=None, fallback=None:
                        tmp_path)
    data = b"KARTRIDZ" * 200
    _write_dat(dat_root / "nes.dat",
               "Nintendo - Nintendo Entertainment System",
               {"Gra (USA)": {"Gra (USA).nes": data}})
    src = tosort / "Gra (USA).nes"; src.write_bytes(data)
    idx = FileIndex(tmp_path / "idx.sqlite3"); idx.scan(tosort)
    entries = DatStore(dat_root, rom_root).discover()
    reports = match_store(entries, idx)

    def rules_fn(e):
        from chd_buddy.core.dirrules import DEFAULT_RULES
        r = dict(DEFAULT_RULES); r["format"] = "zip"; return r

    got: list = []
    st, done, to_purge = convert_from_source(
        reports, rules_fn, {"settings": None}, index=idx, dry_run=True,
        on_converted=got.append)
    final = rom_root / "Nintendo - Nintendo Entertainment System" / "Gra (USA).zip"
    assert [Path(p) for p in got] == [final]
    assert not final.exists() and src.is_file()            # podgląd nic nie ruszył
    assert src in to_purge


def test_convert_reports_nothing_to_do_no_disk_checks(tmp_path: Path,
                                                      monkeypatch):
    """Katalog już w formacie docelowym: konwersja w miejscu decyduje z INDEKSU
    — ZERO is_file/islink per ROM na dysku (NAS: Amiga ~110 s ciszy na katalog,
    choć nic nie było do konwersji)."""
    import os as _os
    from chd_buddy.core.convert import convert_reports
    dat_root = tmp_path / "dats"; rom_root = tmp_path / "roms"
    games = {f"Gra {i}": {f"Gra {i}.adf": bytes([i]) * 300} for i in range(20)}
    _write_dat(dat_root / "amiga.dat", "Commodore - Amiga", games)
    tdir = rom_root / "Commodore - Amiga"; tdir.mkdir(parents=True)
    for g in games:                                  # już jako <gra>.zip
        with zipfile.ZipFile(tdir / f"{g}.zip", "w") as z:
            z.writestr(f"{g}.adf", games[g][f"{g}.adf"])
    idx = FileIndex(tmp_path / "idx.sqlite3"); idx.scan(rom_root)
    reports = match_store(DatStore(dat_root, rom_root).discover(), idx)

    def rules_fn(e):
        from chd_buddy.core.dirrules import DEFAULT_RULES
        r = dict(DEFAULT_RULES); r["format"] = "zip"; return r

    calls = {"n": 0}
    real_is_file, real_islink = Path.is_file, _os.path.islink

    def spy_is_file(self):
        if str(self).startswith(str(tdir)):
            calls["n"] += 1
        return real_is_file(self)

    def spy_islink(p):
        if str(p).startswith(str(tdir)):
            calls["n"] += 1
        return real_islink(p)
    monkeypatch.setattr(Path, "is_file", spy_is_file)
    monkeypatch.setattr(_os.path, "islink", spy_islink)
    st = convert_reports(reports, rules_fn, {"settings": None}, index=idx)
    assert st.converted == 0
    assert calls["n"] == 0


def test_disc_archive_chd_skipped_when_archive_lacks_tracks(tmp_path, monkeypatch):
    """Archiwum INNEJ płyty dzielącej większość torów (Lunar (RE): 50/52 torów
    oryginału) NIE jest źródłem budowy CHD — brak choćby jednego toru danych gry
    = nie budujemy (dawniej: pobranie całego zipa + createcd + ODRZUCENIE przez
    strażnika treści w KAŻDEJ naprawie)."""
    import zipfile
    import chd_buddy.core.convert as cv
    import chd_buddy.core.scratch as sc
    from chd_buddy.core.convert import convert_from_source
    from chd_buddy.core.datstore import DatStore
    from chd_buddy.core.matcher import match_store
    dat_root = tmp_path / "dats"; rom_root = tmp_path / "roms"
    tosort = tmp_path / "ts"; tosort.mkdir()
    scratch = tmp_path / "ram"; scratch.mkdir()
    monkeypatch.setattr(sc, "pick_scratch_root",
                        lambda need, prefer=None, log=None, fallback=None: scratch)
    b1 = b"MAIN-DATA-TRACK" * 100
    b2 = b"AUDIO-SHARED" * 50
    b3_re = b"ONLY-IN-RE-RELEASE" * 40          # tor, którego archiwum NIE ma
    cue_dat = 'FILE "gra - (Track 1).bin" BINARY\n'.encode()
    cue_src = 'FILE "gra (Track 1).bin" BINARY\n'.encode()
    _write_dat(dat_root / "segacd" / "s.dat", "Sega - Mega CD",
               {"gra (RE)": {"gra (RE).cue": cue_dat, "gra (Track 1).bin": b1,
                             "gra (Track 2).bin": b2,
                             "gra (Track 3).bin": b3_re}})
    z = tosort / "gra.zip"
    with zipfile.ZipFile(z, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("gra.cue", cue_src)
        zf.writestr("gra (Track 1).bin", b1)
        zf.writestr("gra (Track 2).bin", b2)
    idx = FileIndex(tmp_path / "idx.sqlite3"); idx.scan(tosort, full=True)
    entries = DatStore(dat_root, rom_root).discover()
    for e in entries:
        e.store_format = "chd"

    def rules_fn(e):
        from chd_buddy.core.dirrules import DEFAULT_RULES
        r = dict(DEFAULT_RULES); r["format"] = "chd"; return r

    def must_not_build(*a, **k):
        raise AssertionError("CHD nie może być budowany z archiwum bez kompletu torów")
    monkeypatch.setattr(cv, "disc_to_chd", must_not_build)
    reports = match_store(entries, idx)
    tools = {"settings": type("S", (), {"scratch_dir": "", "threads": 0})(),
             "chdman": object()}
    st, done, _ = convert_from_source(reports, rules_fn, tools, index=idx,
                                      dry_run=False)
    assert not (entries[0].target_dir / "gra (RE).chd").exists()
    assert z.exists()                              # źródło nietknięte


def _lunar_setup(tmp_path, monkeypatch):
    """Oryginał na ZWERYFIKOWANYM CHD w kolekcji + wznowienie (RE) dzielące tor
    z oryginałem, ale z torem, którego nie ma nigdzie; zip oryginału w ToSort."""
    import chd_buddy.core.convert as cv
    from chd_buddy.core.datfile import game_profile
    from chd_buddy.core.fileindex import hash_file
    dat_root = tmp_path / "dats"; rom_root = tmp_path / "roms"
    tosort = tmp_path / "ts"; tosort.mkdir()
    t1 = b"SHARED-DATA-TRACK" * 100
    t2 = b"ORIGINAL-AUDIO" * 80
    t3 = b"RE-ONLY-TRACK" * 90                     # nigdzie nie ma
    cue = b'FILE "gra (Track 1).bin" BINARY\n'
    _write_dat(dat_root / "segacd" / "s.dat", "Sega - Mega CD",
               {"gra": {"gra.cue": cue, "gra (Track 1).bin": t1,
                        "gra (Track 2).bin": t2},
                "gra (RE)": {"gra (RE).cue": cue + b" ", "gra (Track 1).bin": t1,
                             "gra (RE) (Track 2).bin": t3}})
    z = tosort / "gra.zip"
    with zipfile.ZipFile(z, "w") as zf:
        zf.writestr("gra.cue", cue)
        zf.writestr("gra (Track 1).bin", t1)
        zf.writestr("gra (Track 2).bin", t2)
    entries = DatStore(dat_root, rom_root).discover()
    e = entries[0]
    e.target_dir.mkdir(parents=True)
    chd = e.target_dir / "gra.chd"; chd.write_bytes(b"FAKE-CHD" * 50)
    idx = FileIndex(tmp_path / "idx.sqlite3"); idx.scan(tosort, full=True)
    crc, md5, sha1 = hash_file(chd)
    idx.record_file(chd, crc, md5, sha1)
    orig = next(g for g in e.games if g.name == "gra")
    idx.set_data_sha1(chd, game_profile(orig.data_roms))

    def must_not_build(*a, **k):
        raise AssertionError("nic nie powinno być budowane")
    monkeypatch.setattr(cv, "disc_to_chd", must_not_build)
    return entries, idx, z, tosort


def _run_convert(entries, idx, tosort, only_complete, dry_run=False):
    from chd_buddy.core.convert import convert_from_source

    def rules_fn(e):
        from chd_buddy.core.dirrules import DEFAULT_RULES
        r = dict(DEFAULT_RULES); r["format"] = "chd"
        r["only_complete"] = only_complete
        return r
    for e in entries:
        e.store_format = "chd"
    reports = match_store(entries, idx)
    log: list = []
    tools = {"settings": type("S", (), {"scratch_dir": "", "threads": 0})(),
             "chdman": object()}
    convert_from_source(reports, rules_fn, tools, index=idx, dry_run=dry_run,
                        log=log.append, delete_roots=[tosort],
                        only_complete=only_complete)
    return log


def test_tosort_zip_of_game_on_chd_deleted_when_only_complete(tmp_path,
                                                               monkeypatch):
    """„Tylko kompletne": niekompletna gra (RE) nie chroni toru w ToSort —
    zip oryginału (treść w zweryfikowanym CHD) KASOWANY. Regresja: Lunar."""
    entries, idx, z, tosort = _lunar_setup(tmp_path, monkeypatch)
    _run_convert(entries, idx, tosort, only_complete=True)
    assert not z.exists()


def test_tosort_zip_kept_when_incomplete_sets_allowed(tmp_path, monkeypatch):
    """Budowanie niekompletnych dozwolone → tor wspólny z RE jest potrzebny,
    zip zostaje."""
    entries, idx, z, tosort = _lunar_setup(tmp_path, monkeypatch)
    _run_convert(entries, idx, tosort, only_complete=False)
    assert z.exists()


def test_tosort_zip_deletion_shown_in_preview(tmp_path, monkeypatch):
    """Podgląd („Znajdź naprawy") POKAZUJE kasowanie, ale nic nie kasuje."""
    entries, idx, z, tosort = _lunar_setup(tmp_path, monkeypatch)
    log = _run_convert(entries, idx, tosort, only_complete=True, dry_run=True)
    assert z.exists()
    assert any("(podgląd) KASUJ z ToSort archiwum" in m and "gra.zip" in m
               for m in log)


def test_convert_skips_dat_already_in_target_format(tmp_path: Path, monkeypatch):
    """DAT „surowy" w formacie docelowym (NKit RVZ: ROM-y to pliki .rvz) —
    konwersja NIE pobiera pliku na scratch i nic nie konwertuje (RVZ→RVZ dałby
    inne bajty niż w DAT-cie); umieszczenie/zmiana nazwy to robota rebuildera.
    Regresja: każda gra GameCube spoza kanonicznej ścieżki była kopiowana z NAS
    na RAM (~1,4 GB) tylko po to, by „brak iso — pomijam"."""
    import chd_buddy.core.convert as cv
    import chd_buddy.core.scratch as sc
    from chd_buddy.core.convert import convert_from_source

    def no_scratch(*a, **k):
        raise AssertionError("konwersja nie może szukać scratcha dla DAT-u .rvz")
    monkeypatch.setattr(sc, "pick_scratch_root", no_scratch)
    monkeypatch.setattr(cv, "_conv_scratch_for", no_scratch)
    dat_root = tmp_path / "dats"; rom_root = tmp_path / "roms"
    tosort = tmp_path / "tosort"; tosort.mkdir()
    data = b"NKIT-RVZ" * 300
    _write_dat(dat_root / "gc.dat", "Nintendo - GameCube - NKit RVZ",
               {"Gra (USA)": {"Gra (USA).rvz": data}})
    src = tosort / "Gra (USA).rvz"; src.write_bytes(data)
    idx = FileIndex(tmp_path / "idx.sqlite3"); idx.scan(tosort)
    entries = DatStore(dat_root, rom_root).discover()
    reports = match_store(entries, idx)

    def rules_fn(e):
        from chd_buddy.core.dirrules import DEFAULT_RULES
        r = dict(DEFAULT_RULES); r["format"] = "rvz"; return r

    logs = []
    st, done, to_purge = convert_from_source(reports, rules_fn,
                                             {"settings": None}, index=idx,
                                             log=logs.append)
    assert st.converted == 0 and not done
    assert not any("KONWERSJA" in m for m in logs), logs
    assert src.read_bytes() == data                   # źródło nietknięte
