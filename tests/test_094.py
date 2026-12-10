"""0.6.94: pliki frontendu nie są grami; zły kontener CHD nie blokuje zmiany
nazwy ani linków; nazwy katalogów ES jak w RetroBacie."""
from __future__ import annotations

import json
from pathlib import Path

from chd_buddy.core import folder_order as fo
from chd_buddy.core.datfile import game_profile
from chd_buddy.core.datstore import DatEntry, DatStore
from chd_buddy.core.dirrules import DirRules, apply_rule_targets, folder_name
from chd_buddy.core.fileindex import FileIndex
from chd_buddy.core.frontend import is_frontend_name, is_frontend_rel
from chd_buddy.core.linker import same_file
from chd_buddy.core.repair import RepairOptions, repair_collection
from chd_buddy.core.settings import Settings
from tests.test_rebuilder import _write_dat


def _opts(dats, roms, ts, convert=False):
    st = Settings(dat_root=str(dats), rom_root=str(roms), tosort_dir=str(ts),
                  ramdisk_enabled=False)
    return st, RepairOptions(dats=str(dats), roms=str(roms), tosort=str(ts),
                             tosorts=[str(ts)], dry=False, clean=True,
                             convert=convert)


def test_frontend_names():
    for n in ("images", "Videos", "manuals", "mixart", "wheel", "snap",
              "gamelist.xml", "gamelist.xml.backup1", "nppBackup"):
        assert is_frontend_name(n), n
    for n in ("Snap (USA)", "Images of War (Europe)", "Gra (USA)", "mame"):
        assert not is_frontend_name(n), n
    assert is_frontend_rel(Path("images") / "a-fanart.jpg")
    assert is_frontend_rel("gamelist.xml")
    assert not is_frontend_rel(Path("Gra (USA)") / "Gra (USA).cue")


def test_dir2dat_frontend_games_skipped_and_untouched(tmp_path):
    """dir2dat RetroBata: images/manuals/gamelist.xml to nie gry — nie są
    konwertowane, pakowane, przenoszone ani wynoszone do ToSort."""
    dats = tmp_path / "dats"; roms = tmp_path / "roms"; ts = tmp_path / "ToSort"
    arc = tmp_path / "arc"
    for d in (roms, ts, arc):
        d.mkdir()
    png = b"PNG" * 300; pdf = b"PDF" * 300; gl = b"<gameList/>" * 50
    _write_dat(dats / "Arcade1TB" / "dreamcast.dat", "dreamcast",
               {"images": {"Gra-fanart.png": png},
                "manuals": {"Gra-manual.pdf": pdf},
                "gamelist.xml": {"gamelist.xml.backup1": gl}})
    fo.save_order(dats, {"": ["Arcade1TB"]})
    (dats / "_reguly.json").write_text(json.dumps(
        {"Arcade1TB": {"format": "chd", "naming": "es", "rom_root": str(arc)}}),
        encoding="utf-8")
    ents = DatStore(dats, roms, use_cache=False).discover()
    assert all(not e.games for e in ents)          # DAT bez prawdziwych gier
    e = DatEntry(dat_path=dats / "Arcade1TB" / "dreamcast.dat", name="dreamcast",
                 target_dir=arc / "dreamcast")
    assert e.load().games == []
    # pliki frontendu w folderze systemu z PRAWDZIWĄ grą obok
    _write_dat(dats / "Arcade1TB" / "dreamcast.dat", "dreamcast",
               {"images": {"Gra-fanart.png": png},
                "gamelist.xml": {"gamelist.xml.backup1": gl},
                "Gra (USA)": {"Gra (USA).bin": b"\x00" * 4000}})
    d = arc / "dreamcast"
    (d / "images").mkdir(parents=True)
    (d / "images" / "Gra-fanart.png").write_bytes(png)
    (d / "gamelist.xml").write_bytes(b"<gameList>zmieniony</gameList>")
    (d / "gamelist.xml.backup1").write_bytes(gl)
    st, opts = _opts(dats, roms, ts, convert=True)
    logs: list = []
    with FileIndex(tmp_path / "idx.sqlite3") as idx:
        idx.scan(arc, full=True)
        repair_collection(opts, st, None, idx, log=logs.append)
    touched = [m for m in logs if ("images" in m or "gamelist" in m)
               and m.split(" ")[0] in ("KONWERSJA(ze", "TOSORT", "KASUJ",
                                        "PRZENIEŚ", "NAZWA", "NIEZNANY→ToSort")]
    assert not touched, touched
    assert (d / "images" / "Gra-fanart.png").is_file()
    assert (d / "gamelist.xml").is_file() and (d / "gamelist.xml.backup1").is_file()
    assert not list(d.glob("*.chd")) or not (d / "images.chd").exists()


def test_bad_container_renamed_and_linked_not_tosorted(tmp_path):
    """CHD ze złym kontenerem, nowa nazwa w DAT-cie → NAZWA (nie ToSort),
    a DAT niżej dostaje hardlink od razu (odbudowa CD→DVD i tak przepina)."""
    dats = tmp_path / "dats"; roms = tmp_path / "roms"; ts = tmp_path / "ToSort"
    roms.mkdir(); ts.mkdir()
    tracks = {"Gra (USA, Canada).iso": b"DVD-DATA" * 900}
    _write_dat(dats / "ROMS" / "ps2.dat", "Sony - PlayStation 2",
               {"Gra (USA, Canada)": tracks})
    _write_dat(dats / "No-intro" / "ps2.dat", "Sony - PlayStation 2",
               {"Gra (USA, Canada)": tracks})
    fo.save_order(dats, {"": ["ROMS", "No-intro"]})
    (dats / "_reguly.json").write_text(json.dumps(
        {"ROMS": {"format": "chd", "naming": "es"},
         "No-intro": {"format": "chd"}}), encoding="utf-8")
    ents = DatStore(dats, roms, use_cache=False).discover()
    apply_rule_targets(ents, DirRules(dats), roms)
    top = next(e for e in ents if "ps2" in str(e.target_dir).lower())
    low = next(e for e in ents if e is not top)
    top.target_dir.mkdir(parents=True)
    old = top.target_dir / "Gra (USA).chd"                # stara nazwa z DAT-u
    old.write_bytes(b"CHD-JAKO-CD" * 999)
    prof = game_profile(top.load().games[0].data_roms)
    st, opts = _opts(dats, roms, ts)
    logs: list = []
    with FileIndex(tmp_path / "idx.sqlite3") as idx:
        idx.scan(roms, full=True)
        idx._db.execute("UPDATE files SET data_sha1=?, bad_container=1 WHERE path=?",
                        (prof, str(old)))
        idx._db.commit()
        repair_collection(opts, st, None, idx, log=logs.append)
    new = top.target_dir / "Gra (USA, Canada).chd"
    assert not [m for m in logs if m.startswith(("TOSORT", "NIEZNANY"))], logs
    assert new.is_file() and not old.exists(), logs
    child = low.target_dir / "Gra (USA, Canada).chd"
    assert child.is_file() and same_file(child, new), logs


def test_es_names_like_retrobat():
    def es(n):
        return folder_name(DatEntry(dat_path=Path("x.dat"), name=n,
                                    target_dir=Path("t")), "es")
    assert es("3DO Interactive Multiplayer") == "3do"
    assert es("Bandai - WonderSwan") == "wswan"
    assert es("Bandai - WonderSwan Color") == "wswanc"
    assert es("SNK - NeoGeo Pocket") == "ngp"
    assert es("SNK - NeoGeo Pocket Color") == "ngpc"
    assert es("Sinclair - ZX Spectrum +3") == "zxspectrum"
    assert es("NEC - PC-88 (Flux)") == "pc88"
    assert es("Sharp - X68000 (Flux)") == "x68000"
    assert es("Nintendo - Nintendo 64DD") == "n64dd"
    assert es("Epoch - Game Pocket Computer") == "gamepock"
    assert es("Nintendo - Nintendo 64 (BigEndian)") == "n64"   # bez zmian
    for name, want in (("Acorn - Archimedes & Risc PC", "archimedes"),
                       ("Commodore - Amiga CDTV", "amigacdtv"),
                       ("Fujitsu - FM Towns series", "fmtowns"),
                       ("NEC - PC-98 series", "pc98"),
                       ("NEC - PC Engine CD & TurboGrafx CD", "pcenginecd"),
                       ("Philips - CD-i", "cdi"), ("Sony - PlayStation 4", "ps4"),
                       ("Sony - PlayStation 5", "ps5"),
                       ("Microsoft - Xbox One", "xboxone"),
                       ("Microsoft - Xbox One (Digital) (ExtractedFiles)", "xboxone"),
                       ("Microsoft - Xbox Series X", "xboxseriesx"),
                       ("SNESMSU1", "SNESMSU1"), ("Commodore - Amiga CD", "Commodore - Amiga CD")):
        assert es(name) == want, name


def test_auto_format_from_json_group():
    from chd_buddy.core.dirrules import resolve_format

    def fmt(name, group):
        e = DatEntry(dat_path=Path("x.dat"), name=name, target_dir=Path("t"))
        e.meta = {"group": group} if group else {}
        return resolve_format("auto", e)
    assert fmt("3DO Interactive Multiplayer", "ReDump") == "chd"
    assert fmt("Sony - PlayStation 3", "ReDump") == "keep"
    assert fmt("Nintendo - GameCube", "ReDump") == "rvz"
    assert fmt("Jakiś System Bez Obsługi CHD", "ReDump") == "keep"
    assert fmt("Sony - PlayStation Portable (PSN) (Decrypted)", "NoIntro") == "zip"
    assert fmt("Nintendo - Game Boy", "PropeR-No-Intro") == "zip"
    assert fmt("Sony - PlayStation", "") == "chd"          # bez JSON-a jak dotąd


def test_disc_game_in_zip_dat_prefers_existing_chd(tmp_path):
    """Gra cyfrowa w No-Intro (zip) = te same sumy co płyta z Redump (CHD) →
    No-Intro dostaje hardlink do CHD, nie zip z tymi samymi danymi."""
    import zipfile
    dats = tmp_path / "dats"; roms = tmp_path / "roms"; ts = tmp_path / "ToSort"
    roms.mkdir(); ts.mkdir()
    iso = {"Gra (USA).iso": b"UMD-DATA" * 1200}
    _write_dat(dats / "REDUMP" / "psp.dat", "Sony - PlayStation Portable",
               {"Gra (USA)": iso})
    _write_dat(dats / "No-intro" / "psn.dat",
               "Sony - PlayStation Portable (PSN) (Decrypted)", {"Gra (USA)": iso})
    fo.save_order(dats, {"": ["REDUMP", "No-intro"]})
    (dats / "_reguly.json").write_text(json.dumps(
        {"REDUMP": {"format": "chd"}, "No-intro": {"format": "zip"}}),
        encoding="utf-8")
    ents = DatStore(dats, roms, use_cache=False).discover()
    apply_rule_targets(ents, DirRules(dats), roms)
    red = next(e for e in ents if "REDUMP" in str(e.target_dir))
    noi = next(e for e in ents if e is not red)
    noi.store_format = "zip"            # format per DAT (różne platformy w teście)
    red.target_dir.mkdir(parents=True); noi.target_dir.mkdir(parents=True)
    chd = red.target_dir / "Gra (USA).chd"
    chd.write_bytes(b"CHD" * 999)
    with zipfile.ZipFile(noi.target_dir / "Gra (USA).zip", "w") as z:
        z.writestr("Gra (USA).iso", iso["Gra (USA).iso"])
    prof = game_profile(red.load().games[0].data_roms)
    from chd_buddy.core.matcher import match_game, RomState
    with FileIndex(tmp_path / "idx.sqlite3") as idx:
        idx.scan(roms, full=True)
        idx._db.execute("UPDATE files SET data_sha1=? WHERE path=?", (prof, str(chd)))
        idx._db.commit()
        (s,) = match_game(noi, noi.load().games[0], idx)
        assert s.via_chd and s.source_path == str(chd)
        assert s.canonical_path == noi.target_dir / "Gra (USA).chd"
        assert s.state == RomState.ELSEWHERE


def test_disc_game_in_zip_dat_links_chd_in_real_repair(tmp_path):
    dats = tmp_path / "dats"; roms = tmp_path / "roms"; ts = tmp_path / "ToSort"
    roms.mkdir(); ts.mkdir()
    iso = {"Gra (USA).iso": b"UMD-DATA" * 1200}
    _write_dat(dats / "REDUMP" / "psp.dat", "Sony - PlayStation Portable",
               {"Gra (USA)": iso})
    _write_dat(dats / "No-intro" / "psn.dat", "Sklep Cyfrowy PSN", {"Gra (USA)": iso})
    fo.save_order(dats, {"": ["REDUMP", "No-intro"]})
    (dats / "_reguly.json").write_text(json.dumps(
        {"REDUMP": {"format": "chd"}, "No-intro": {"format": "zip"}}),
        encoding="utf-8")
    ents = DatStore(dats, roms, use_cache=False).discover()
    apply_rule_targets(ents, DirRules(dats), roms)
    red = next(e for e in ents if "REDUMP" in str(e.target_dir))
    noi = next(e for e in ents if e is not red)
    red.target_dir.mkdir(parents=True)
    chd = red.target_dir / "Gra (USA).chd"
    chd.write_bytes(b"CHD" * 999)
    prof = game_profile(red.load().games[0].data_roms)
    st, opts = _opts(dats, roms, ts, convert=True)
    logs: list = []
    with FileIndex(tmp_path / "idx.sqlite3") as idx:
        idx.scan(roms, full=True)
        idx._db.execute("UPDATE files SET data_sha1=? WHERE path=?", (prof, str(chd)))
        idx._db.commit()
        repair_collection(opts, st, None, idx, log=logs.append)
    link = noi.target_dir / "Gra (USA).chd"
    assert link.is_file() and same_file(link, chd), logs
    assert not list(noi.target_dir.glob("*.zip")), logs
    assert not [m for m in logs if m.startswith("KONWERSJA")], logs


def test_dir2dat_tracks_and_cue_merged_into_one_game(tmp_path):
    from chd_buddy.core.datfile import parse_dat
    p = tmp_path / "psx.dat"
    p.write_text(
        '<?xml version="1.0"?><datafile><header><name>psx</name></header>'
        '<game name="Rondo (USA) (Track 1)"><rom name="Rondo (USA) (Track 1).bin" size="4" crc="00000001"/></game>'
        '<game name="Rondo (USA) (Track 2)"><rom name="Rondo (USA) (Track 2).bin" size="4" crc="00000002"/></game>'
        '<game name="Marvel (USA)"><rom name="Marvel (USA).bin" size="4" crc="00000003"/></game>'
        '<game name="Marvel (USA).cue"><rom name="Marvel (USA).cue" size="4" crc="00000004"/></game>'
        '<game name="Zwykla (USA)"><rom name="Zwykla (USA).iso" size="4" crc="00000005"/></game>'
        '</datafile>', encoding="utf-8")
    games = {g.name: sorted(r.name for r in g.roms) for g in parse_dat(p)}
    assert games == {
        "Rondo (USA)": ["Rondo (USA) (Track 1).bin", "Rondo (USA) (Track 2).bin"],
        "Marvel (USA)": ["Marvel (USA).bin", "Marvel (USA).cue"],
        "Zwykla (USA)": ["Zwykla (USA).iso"]}


def test_frontend_only_dat_is_loaded_empty_not_failed(tmp_path):
    from chd_buddy.core import datstore
    dats = tmp_path / "dats"
    _write_dat(dats / "Arcade1TB" / "fpinball.dat", "fpinball",
               {"images": {"a.png": b"P" * 20},
                "gamelist.xml": {"gamelist.xml.backup1": b"G" * 20}})
    ents = DatStore(dats, tmp_path / "roms", use_cache=False).discover()
    assert [e.name for e in ents] == ["fpinball"] and ents[0].games == []
    assert datstore.failed_dats() == []


def test_rvz_params_from_dat_name():
    from types import SimpleNamespace
    from chd_buddy.core.convert import rvz_params
    st = SimpleNamespace(rvz_level=22, rvz_block_kb=128)
    nk = DatEntry(dat_path=Path("Nintendo - GameCube - NKit RVZ [zstd-19-128k] (2016).dat"),
                  name="Nintendo - GameCube - NKit RVZ [zstd-19-128k]", target_dir=Path("t"))
    assert rvz_params(nk, st) == (19, 128, "DAT")
    plain = DatEntry(dat_path=Path("gc.dat"), name="Nintendo - GameCube", target_dir=Path("t"))
    assert rvz_params(plain, st) == (22, 128, "ustawienia")
    assert rvz_params(None, st) == (22, 128, "ustawienia")


def test_pipeline_shrinks_reservation_after_build_so_next_gather_overlaps_upload():
    """0.6.95: rezerwacja RAM zmniejszana po build → następne pobieranie rusza
    W TRAKCIE wysyłki poprzedniego (dawniej czekało na jej koniec)."""
    import threading
    import time
    from chd_buddy.core.convert_pipeline import StagePipeline
    events: list = []
    lock = threading.Lock()
    up_running = threading.Event()

    def ev(x):
        with lock:
            events.append((time.monotonic(), x))

    def gather(p):
        ev(("gather", p["n"], up_running.is_set()))
        return True

    def build(p, g):
        p["_cost_now"] = 1
        return True

    def upload(p, b):
        up_running.set()
        ev(("upload_start", p["n"]))
        time.sleep(0.6)
        ev(("upload_end", p["n"]))
        up_running.clear()
        return True

    waits: list = []
    pipe = StagePipeline(gather=gather, build=build, upload=upload,
                         finalize=lambda p, r: None, ram_budget=10,
                         ordered=False, build_workers=2,
                         shrink_after_build=lambda p: p.get("_cost_now"),
                         on_admit_wait=lambda p, used, budget: waits.append(used))
    pipe.start()
    for n in range(2):
        pipe.feed({"n": n}, cost=8)
    pipe.drain()
    pipe.close()
    g1 = next(e for e in events if e[1][0] == "gather" and e[1][1] == 1)
    end0 = next(t for t, e in events if e == ("upload_end", 0))
    assert g1[0] < end0, events            # drugie pobranie przed końcem wysyłki


def test_deferred_zstd_repack_no_false_conflict_for_child_copy(tmp_path):
    """0.6.95: przepakowanie złej metody odłożone do etapu 2 — w etapie 1 zip
    pod właściwą ścieżką to „jest"; własna kopia dziecka (1G1R) nie daje
    fałszywego KONFLIKT, a po naprawie dziecko ma hardlink."""
    import zipfile
    zst = getattr(zipfile, "ZIP_ZSTANDARD", None)
    if zst is None:
        import pytest
        pytest.skip("brak ZSTD w zipfile")
    dats = tmp_path / "dats"; roms = tmp_path / "roms"; ts = tmp_path / "ToSort"
    roms.mkdir(); ts.mkdir()
    data = b"MD-ROM-" * 900
    _write_dat(dats / "ROMS" / "md.dat", "Sega - Mega Drive - Genesis", {"Gra (USA)": {"Gra (USA).md": data}})
    _write_dat(dats / "1G1R" / "md.dat", "Sega - Mega Drive - Genesis (Retool)", {"Gra (USA)": {"Gra (USA).md": data}})
    fo.save_order(dats, {"": ["ROMS", "1G1R"]})
    (dats / "_reguly.json").write_text(json.dumps(
        {"ROMS": {"format": "zip", "naming": "es"}, "1G1R": {"format": "zip"}}), encoding="utf-8")
    ents = DatStore(dats, roms, use_cache=False).discover()
    apply_rule_targets(ents, DirRules(dats), roms)
    for e in ents:
        e.target_dir.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(e.target_dir / "Gra (USA).zip", "w", zst) as z:
            z.writestr("Gra (USA).md", data)
    st, opts = _opts(dats, roms, tmp_path / "ToSort")
    logs: list = []
    with FileIndex(tmp_path / "idx.sqlite3") as idx:
        idx.scan(roms, full=True)
        repair_collection(opts, st, None, idx, log=logs.append)
    assert not [m for m in logs if m.startswith("KONFLIKT")], logs
    top = next(e for e in ents if "ROMS" in str(e.target_dir)).target_dir / "Gra (USA).zip"
    low = next(e for e in ents if "1G1R" in str(e.target_dir)).target_dir / "Gra (USA).zip"
    assert same_file(top, low), logs
    with zipfile.ZipFile(top) as z:
        assert z.getinfo("Gra (USA).md").compress_type == zipfile.ZIP_DEFLATED


def test_pipeline_stop_new_finishes_started_but_starts_no_new_download():
    """0.6.95: „Przerwij" — rozpoczęte pobranie/przeróbka/wysyłka dokańczają
    się, a zlecone (w kolejce, czekające na RAM) NIE są pobierane."""
    import threading
    import time
    from chd_buddy.core.convert_pipeline import StagePipeline
    stop = threading.Event()
    gathered, uploaded, finalized = [], [], []

    def gather(p):
        gathered.append(p["n"])
        if p["n"] == 0:
            stop.set()                 # user klika „Przerwij" w trakcie 1. pobrania
            time.sleep(0.3)
        return True

    pipe = StagePipeline(gather=gather, build=lambda p, g: True,
                         upload=lambda p, b: uploaded.append(p["n"]) or True,
                         finalize=lambda p, r: finalized.append(p["n"]),
                         ram_budget=10, ordered=False, stop_new=stop)
    pipe.start()
    pipe.feed({"n": 0}, cost=8)
    pipe.feed({"n": 1}, cost=8)        # czeka na RAM / w kolejce
    pipe.drain()
    pipe.close()
    assert gathered == [0]             # zero nowych pobrań po przerwaniu
    assert uploaded == [0] and finalized == [0]   # rozpoczęte dokończone
