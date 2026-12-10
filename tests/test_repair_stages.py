"""Kolejność naprawy (0.6.81): ETAP 1 = szybkie operacje we WSZYSTKICH
katalogach (linki, przeniesienia), ETAP 2 = wolne (konwersje, odbudowa CHD).
Przerwanie w etapie 2 nie zostawia katalogów-dzieci bez linków. Plus sprzątanie:
opisy ścieżek bez torów w ToSort i puste katalogi."""
from __future__ import annotations

import json
import os
import threading
import zipfile
from pathlib import Path

from chd_buddy.core import folder_order as fo
from chd_buddy.core.datstore import DatStore
from chd_buddy.core.dirrules import DirRules, apply_rule_targets
from chd_buddy.core.fileindex import FileIndex
from chd_buddy.core.linker import same_file
from chd_buddy.core.prune import prune_empty_trees, purge_orphan_descriptors
from chd_buddy.core.repair import RepairOptions, repair_collection
from chd_buddy.core.settings import Settings
from tests.test_rebuilder import _write_dat

NES = "Nintendo - Nintendo Entertainment System"


def test_cancel_in_stage2_children_already_linked(tmp_path: Path):
    dats = tmp_path / "dats"; roms = tmp_path / "roms"; tosort = tmp_path / "ToSort"
    tosort.mkdir(); roms.mkdir()
    g = b"GRA-NA-MIEJSCU-" * 500
    h = b"GRA-DO-KONWERSJI-" * 500
    _write_dat(dats / "ROMS" / "nes.dat", NES,
               {"Gra (USA)": {"Gra (USA).nes": g}, "Nowa (USA)": {"Nowa (USA).nes": h}})
    _write_dat(dats / "No-intro" / "nes.dat", NES,
               {"Gra (USA)": {"Gra (USA).nes": g}})
    fo.save_order(dats, {"": ["ROMS", "No-intro"]})
    (dats / "_reguly.json").write_text(json.dumps(
        {"ROMS": {"format": "zip"}, "No-intro": {"format": "zip"}}), encoding="utf-8")
    ents = DatStore(dats, roms, use_cache=False).discover()
    apply_rule_targets(ents, DirRules(dats), roms)
    parent = next(e for e in ents if "ROMS" in str(e.target_dir))
    child = next(e for e in ents if e is not parent)
    parent.target_dir.mkdir(parents=True)
    with zipfile.ZipFile(parent.target_dir / "Gra (USA).zip", "w") as z:
        z.writestr("Gra (USA).nes", g)            # rodzic JUŻ ma grę (HAVE)
    (tosort / "nowa.nes").write_bytes(h)          # ta pójdzie do KONWERSJI (etap 2)
    st = Settings(dat_root=str(dats), rom_root=str(roms), tosort_dir=str(tosort),
                  ramdisk_enabled=False)
    cancel = threading.Event()
    logs: list = []

    def log(m):
        logs.append(m)
        if m.startswith("══ ETAP 2/2"):
            cancel.set()                          # przerwij zaraz po etapie 1

    with FileIndex(tmp_path / "idx.sqlite3") as idx:
        idx.scan(roms, full=True); idx.scan(tosort, full=True)
        stats = repair_collection(
            RepairOptions(dats=str(dats), roms=str(roms), tosort=str(tosort),
                          tosorts=[str(tosort)], dry=False),
            st, None, idx, log=log, cancel=cancel)
    assert stats.cancelled
    link = child.target_dir / "Gra (USA).zip"
    assert link.exists() and same_file(link, parent.target_dir / "Gra (USA).zip"), logs
    assert not (parent.target_dir / "Nowa (USA).zip").exists()   # wolne — nie ruszone
    assert (tosort / "nowa.nes").exists()


def test_orphan_descriptors_deleted_only_without_tracks(tmp_path: Path):
    ts = tmp_path / "ToSort"
    a = ts / "saturn" / "Gra A"; a.mkdir(parents=True)
    (a / "Gra A.cue").write_text("FILE x"); (a / "info.txt").write_text("i")
    b = ts / "saturn" / "Gra B"; b.mkdir(parents=True)
    (b / "Gra B.cue").write_text("FILE y"); (b / "Gra B (Track 1).bin").write_bytes(b"t")
    c = ts / "dc" / "Gra C"; c.mkdir(parents=True)
    (c / "Gra C.gdi").write_text("3")
    with FileIndex(tmp_path / "idx.sqlite3") as idx:
        idx.scan(ts, full=True)
        logs: list = []
        assert purge_orphan_descriptors(idx, [ts], dry_run=True, log=logs.append) == 2
        assert (a / "Gra A.cue").exists()                     # podgląd nic nie rusza
        assert purge_orphan_descriptors(idx, [ts]) == 2
        assert idx.lookup(a / "Gra A.cue") is None
    assert not (a / "Gra A.cue").exists() and (a / "info.txt").exists()
    assert not (c / "Gra C.gdi").exists()
    assert (b / "Gra B.cue").exists()                         # tory są → zostaje


def test_prune_empty_trees_keeps_targets_and_roots(tmp_path: Path):
    root = tmp_path / "ToSort"
    (root / "a" / "b" / "c").mkdir(parents=True)              # całe puste → precz
    (root / "x" / "y").mkdir(parents=True)
    (root / "x" / "plik.bin").write_bytes(b"1")               # x zostaje, y precz
    target = tmp_path / "roms" / "ps2"; target.mkdir(parents=True)
    (target / "pusty").mkdir()
    n = prune_empty_trees([root, tmp_path / "roms"], keep=[target])
    assert n == 5                       # a, b, c, y, ps2\pusty
    assert root.is_dir() and (root / "x").is_dir() and not (root / "a").exists()
    assert target.is_dir() and not (target / "pusty").exists()


def test_child_links_to_parent_rebuilt_in_same_run(tmp_path: Path):
    """Raport sprzed naprawy mówi „zły kontener", ale indeks wie, że odbudowa
    w tym przebiegu już go naprawiła → dziecko NIE czeka na następną naprawę."""
    from types import SimpleNamespace
    from chd_buddy.core.rebuilder import Rebuilder
    f = tmp_path / "ps2" / "Gra.chd"; f.parent.mkdir(); f.write_bytes(b"CHD")
    with FileIndex(tmp_path / "idx.sqlite3") as idx:
        idx.scan(tmp_path / "ps2")
        rb = Rebuilder(idx, tosort=None, dry_run=True)
        s = SimpleNamespace(source_path=str(f), bad_container=True)
        idx.set_bad_container(f, 1)
        assert rb._still_bad_container(s)
        idx.set_bad_container(f, 0)                # odbudowa CD→DVD zakończona
        assert not rb._still_bad_container(s)


def _tiers(tmp_path, roms_dats: dict, lower: dict):
    """roms_dats: {plik.dat: (nazwa DAT, gry)} w ROMS — naming=es, więc oba
    DAT-y PC-98 lądują we WSPÓLNYM ROMS\\pc98 (jak u usera); lower:
    {"No-intro"|"1G1R": gry}."""
    dats = tmp_path / "dats"; roms = tmp_path / "roms"; tosort = tmp_path / "ToSort"
    tosort.mkdir(); roms.mkdir()
    for fn, (name, games) in roms_dats.items():
        _write_dat(dats / "ROMS" / fn, name, games)
    for tier, games in lower.items():
        _write_dat(dats / tier / "pc98.dat", "NEC - PC-98 (HardDisk)", games)
    fo.save_order(dats, {"": ["ROMS", "No-intro", "1G1R"]})
    rules = {"ROMS": {"format": "zip", "naming": "es"},
             "No-intro": {"format": "zip"}, "1G1R": {"format": "zip"}}
    (dats / "_reguly.json").write_text(json.dumps(rules), encoding="utf-8")
    ents = DatStore(dats, roms, use_cache=False).discover()
    apply_rule_targets(ents, DirRules(dats), roms)
    return dats, roms, tosort, ents


def _repair(tmp_path, dats, roms, tosort):
    st = Settings(dat_root=str(dats), rom_root=str(roms), tosort_dir=str(tosort),
                  ramdisk_enabled=False)
    logs: list = []
    with FileIndex(tmp_path / "idx.sqlite3") as idx:
        idx.scan(roms, full=True); idx.scan(tosort, full=True)
        stats = repair_collection(
            RepairOptions(dats=str(dats), roms=str(roms), tosort=str(tosort),
                          tosorts=[str(tosort)], dry=False),
            st, None, idx, log=logs.append)
    return stats, logs


def test_physical_copy_goes_to_highest_dat_that_has_the_game(tmp_path: Path):
    """Gry NIE MA w żadnym DAT-cie ROMS, choć plik leży w katalogu ROMS →
    fizyczna kopia w No-intro (najwyższy DAT z tą grą), 1G1R linkuje do niej.
    Dawniej No-intro linkowało do pliku w ROMS, a sprzątanie ROMS wynosiło go
    do ToSort — link wskazywał plik spoza kolekcji."""
    m = b"M-HAND-PC98-" * 400
    dats, roms, tosort, ents = _tiers(
        tmp_path,
        {"pc98.dat": ("NEC - PC-98", {"Inna (Japan)": {"Inna (Japan).hdi": b"I" * 900}})},
        {"No-intro": {"M Hand (Japan)": {"M Hand (Japan).hdi": m}},
         "1G1R": {"M Hand (Japan)": {"M Hand (Japan).hdi": m}}})
    t = {str(e.target_dir).split("roms")[-1].split("\\")[1]: e.target_dir for e in ents}
    t["ROMS"].mkdir(parents=True)
    with zipfile.ZipFile(t["ROMS"] / "M Hand (Japan).zip", "w") as z:
        z.writestr("M Hand (Japan).hdi", m)
    stats, logs = _repair(tmp_path, dats, roms, tosort)
    assert stats.errors == 0, logs
    ni, g1 = t["No-intro"] / "M Hand (Japan).zip", t["1G1R"] / "M Hand (Japan).zip"
    assert ni.is_file(), logs                               # fizycznie w No-intro
    assert g1.exists() and same_file(g1, ni), logs          # 1G1R → link do No-intro
    assert not (t["ROMS"] / "M Hand (Japan).zip").exists()
    assert not any(tosort.rglob("*.zip")), logs             # nic nie wyniesione


def test_shared_roms_dir_second_dat_owns_file_children_link(tmp_path: Path):
    """Wspólny katalog ROMS\\pc98 dla „NEC - PC-98" i „NEC - PC-98 (HardDisk)":
    gra jest w DRUGIM → plik zostaje w ROMS, dzieci linkują, nic do ToSort."""
    m = b"M-HAND-PC98-" * 400
    dats, roms, tosort, ents = _tiers(
        tmp_path,
        {"pc98.dat": ("NEC - PC-98", {"Inna (Japan)": {"Inna (Japan).hdi": b"I" * 900}}),
         "pc98hd.dat": ("NEC - PC-98 (HardDisk)",
                        {"M Hand (Japan)": {"M Hand (Japan).hdi": m}})},
        {"No-intro": {"M Hand (Japan)": {"M Hand (Japan).hdi": m}},
         "1G1R": {"M Hand (Japan)": {"M Hand (Japan).hdi": m}}})
    t = {str(e.target_dir).split("roms")[-1].split("\\")[1]: e.target_dir for e in ents}
    src = t["ROMS"] / "M Hand (Japan).zip"
    t["ROMS"].mkdir(parents=True)
    with zipfile.ZipFile(src, "w") as z:
        z.writestr("M Hand (Japan).hdi", m)
    stats, logs = _repair(tmp_path, dats, roms, tosort)
    assert stats.errors == 0, logs
    assert src.is_file(), logs                              # zostaje w ROMS
    for tier in ("No-intro", "1G1R"):
        p = t[tier] / "M Hand (Japan).zip"
        assert p.exists() and same_file(p, src), (tier, logs)
    assert not any(tosort.rglob("*.zip")), logs


def test_loose_file_not_in_roms_dat_goes_physical_to_no_intro(tmp_path: Path):
    """To samo dla plików LUZEM (format keep) — tu działała stara gałąź „plik w
    katalogu DAT-u wyżej = jego kopia" bez sprawdzenia, czy DAT wyżej ma grę."""
    m = b"M-HAND-PC98-LUZEM-" * 300
    dats, roms, tosort, ents = _tiers(
        tmp_path,
        # DAT TEJ SAMEJ platformy w ROMS, ale BEZ tej gry
        {"pc98hd.dat": ("NEC - PC-98 (HardDisk)",
                        {"Inna (Japan)": {"Inna (Japan).hdi": b"I" * 900}})},
        {"No-intro": {"M Hand (Japan)": {"M Hand (Japan).hdi": m}},
         "1G1R": {"M Hand (Japan)": {"M Hand (Japan).hdi": m}}})
    (dats / "_reguly.json").write_text(json.dumps(
        {"ROMS": {"format": "keep", "naming": "es"}, "No-intro": {"format": "keep"},
         "1G1R": {"format": "keep"}}), encoding="utf-8")
    ents = DatStore(dats, roms, use_cache=False).discover()
    apply_rule_targets(ents, DirRules(dats), roms)
    t = {str(e.target_dir).split("roms")[-1].split("\\")[1]: e.target_dir for e in ents}
    t["ROMS"].mkdir(parents=True)
    (t["ROMS"] / "M Hand (Japan).hdi").write_bytes(m)
    stats, logs = _repair(tmp_path, dats, roms, tosort)
    assert stats.errors == 0, logs
    ni, g1 = t["No-intro"] / "M Hand (Japan).hdi", t["1G1R"] / "M Hand (Japan).hdi"
    assert ni.is_file() and ni.read_bytes() == m, logs
    assert g1.exists() and same_file(g1, ni), logs
    assert not (t["ROMS"] / "M Hand (Japan).hdi").exists(), logs
    assert not any(tosort.rglob("*.hdi")), logs
    # DROGA, nie tylko wynik: żadnego linku do pliku spoza DAT-ów ROMS (przy
    # symlinku — inny dysk — po sprzątaniu ROMS zostałby link donikąd)
    roms_dir = str(t["ROMS"])
    assert not [m for m in logs if m.startswith("LINK") and roms_dir in m], logs
    assert not [m for m in logs if "zbędną kopię" in m], logs


def test_parallel_hardlinks_real_run(tmp_path: Path):
    """Linki w puli wątków (0.6.81): 40 dzieci → hardlinki do rodzica, wpisy w
    indeksie BEZ pytania dysku (link_of + sumy celu); powtórka = już OK;
    zajęta ścieżka zwykłym plikiem = konflikt, nic nie nadpisane."""
    dats = tmp_path / "dats"; roms = tmp_path / "roms"; tosort = tmp_path / "ToSort"
    tosort.mkdir(); roms.mkdir()
    games = {f"Gra {i:02d} (USA)": {f"Gra {i:02d} (USA).nes": b"G%02d-" % i * 300}
             for i in range(40)}
    _write_dat(dats / "ROMS" / "nes.dat", NES, games)
    _write_dat(dats / "No-intro" / "nes.dat", NES, games)
    fo.save_order(dats, {"": ["ROMS", "No-intro"]})
    (dats / "_reguly.json").write_text(json.dumps(
        {"ROMS": {"format": "keep"}, "No-intro": {"format": "keep"}}), encoding="utf-8")
    ents = DatStore(dats, roms, use_cache=False).discover()
    apply_rule_targets(ents, DirRules(dats), roms)
    parent = next(e for e in ents if "ROMS" in str(e.target_dir))
    child = next(e for e in ents if e is not parent)
    parent.target_dir.mkdir(parents=True); child.target_dir.mkdir(parents=True)
    for g, roms_ in games.items():
        for n, d in roms_.items():
            (parent.target_dir / n).write_bytes(d)
    blocker = child.target_dir / "Gra 07 (USA).nes"
    blocker.write_bytes(b"CUDZY PLIK")                 # zajęte zwykłym plikiem
    st = Settings(dat_root=str(dats), rom_root=str(roms), tosort_dir=str(tosort),
                  ramdisk_enabled=False)
    opts = RepairOptions(dats=str(dats), roms=str(roms), tosort=str(tosort),
                         tosorts=[str(tosort)], dry=False, clean=False)
    with FileIndex(tmp_path / "idx.sqlite3") as idx:
        idx.scan(roms, full=True)
        s1 = repair_collection(opts, st, None, idx, log=lambda m: None)
        assert s1.linked == 39 and s1.conflicts == 1 and s1.errors == 0
        for i in range(40):
            p = child.target_dir / f"Gra {i:02d} (USA).nes"
            if i == 7:
                assert p.read_bytes() == b"CUDZY PLIK"
                continue
            assert same_file(p, parent.target_dir / p.name)
            row = idx.lookup(p)
            assert row is not None and row["link_of"] and row["sha1"]
        s2 = repair_collection(opts, st, None, idx, log=lambda m: None)
        assert s2.linked == 0 and s2.errors == 0


def test_cross_platform_same_rom_no_ping_pong(tmp_path: Path):
    """Te same ROM-y w DAT-ach RÓŻNYCH platform pod różnymi nazwami gry
    („Microsoft - MSX": „10-Yard Fight (Japan)", „FinalBurn Neo - MSX 1 Games":
    „10yard"). Każdy ma mieć własny plik; dawniej naprawa przepakowywała zip
    jednego DAT-u dla drugiego i KASOWAŁA źródło, a następna oddawała go z
    powrotem — przy każdej naprawie te same tysiące przepakowań."""
    dats = tmp_path / "dats"; roms = tmp_path / "roms"; tosort = tmp_path / "ToSort"
    tosort.mkdir(); roms.mkdir()
    rom = b"MSX-10-YARD-FIGHT-" * 400
    _write_dat(dats / "ROMS" / "msx.dat", "Microsoft - MSX",
               {"10-Yard Fight (Japan)": {"10-Yard Fight (Japan).rom": rom}})
    _write_dat(dats / "1G1R" / "fbn.dat", "FinalBurn Neo - MSX 1 Games",
               {"10yard": {"10yard.rom": rom}})
    fo.save_order(dats, {"": ["ROMS", "1G1R"]})
    (dats / "_reguly.json").write_text(json.dumps(
        {"ROMS": {"format": "zip"}, "1G1R": {"format": "zip"}}), encoding="utf-8")
    ents = DatStore(dats, roms, use_cache=False).discover()
    apply_rule_targets(ents, DirRules(dats), roms)
    msx = next(e for e in ents if e.name == "Microsoft - MSX")
    fbn = next(e for e in ents if e is not msx)
    msx.target_dir.mkdir(parents=True)
    src = msx.target_dir / "10-Yard Fight (Japan).zip"
    with zipfile.ZipFile(src, "w") as z:
        z.writestr("10-Yard Fight (Japan).rom", rom)
    st = Settings(dat_root=str(dats), rom_root=str(roms), tosort_dir=str(tosort),
                  ramdisk_enabled=False)
    opts = RepairOptions(dats=str(dats), roms=str(roms), tosort=str(tosort),
                         tosorts=[str(tosort)], dry=False)
    with FileIndex(tmp_path / "idx.sqlite3") as idx:
        idx.scan(roms, full=True)
        logs: list = []
        s1 = repair_collection(opts, st, None, idx, log=logs.append)
        assert s1.errors == 0, logs
        own = fbn.target_dir / "10yard.zip"
        assert src.is_file(), logs                        # MSX nie traci pliku
        with zipfile.ZipFile(own) as z:                   # FBNeo: własny, dobre nazwy
            assert z.namelist() == ["10yard.rom"] and z.read("10yard.rom") == rom
        logs2: list = []
        s2 = repair_collection(opts, st, None, idx, log=logs2.append)
        ops = [m for m in logs2 if m.startswith(("PRZEPAKUJ", "PRZENIEŚ", "KOPIA",
                                                  "LINK", "NAZWA"))]
        assert not ops, ops                               # druga naprawa: nic
        assert src.is_file() and own.is_file()


def test_crc_only_dat_owns_its_files(tmp_path: Path):
    """DAT z samymi CRC (FinalBurn Neo) też „ma" treść: inny DAT nie może
    przepakować jego zipa i skasować źródła (29.09: FBNeo ColecoVision/SNES/
    Mega Drive… → No-intro/T-En z „[źródło zostanie skasowane]")."""
    dats = tmp_path / "dats"; roms = tmp_path / "roms"; tosort = tmp_path / "ToSort"
    tosort.mkdir(); roms.mkdir()
    rom = b"COLECO-2010-" * 300
    import zlib
    crc = f"{zlib.crc32(rom) & 0xFFFFFFFF:08x}"
    (dats / "1G1R").mkdir(parents=True)
    (dats / "1G1R" / "fbn.dat").write_text(
        '<?xml version="1.0"?><datafile><header><name>FinalBurn Neo - ColecoVision Games'
        f'</name></header><game name="2010p"><rom name="2010p.col" size="{len(rom)}" '
        f'crc="{crc}"/></game></datafile>', encoding="utf-8")
    _write_dat(dats / "No-intro" / "cv.dat", "Coleco - ColecoVision",
               {"2010 (USA)": {"2010 (USA).col": rom}})
    fo.save_order(dats, {"": ["No-intro", "1G1R"]})
    (dats / "_reguly.json").write_text(json.dumps(
        {"No-intro": {"format": "zip"}, "1G1R": {"format": "zip"}}), encoding="utf-8")
    ents = DatStore(dats, roms, use_cache=False).discover()
    apply_rule_targets(ents, DirRules(dats), roms)
    fbn = next(e for e in ents if "FinalBurn" in e.name)
    fbn.target_dir.mkdir(parents=True)
    src = fbn.target_dir / "2010p.zip"
    with zipfile.ZipFile(src, "w") as z:
        z.writestr("2010p.col", rom)
    st = Settings(dat_root=str(dats), rom_root=str(roms), tosort_dir=str(tosort),
                  ramdisk_enabled=False)
    with FileIndex(tmp_path / "idx.sqlite3") as idx:
        idx.scan(roms, full=True)
        logs: list = []
        stats = repair_collection(
            RepairOptions(dats=str(dats), roms=str(roms), tosort=str(tosort),
                          tosorts=[str(tosort)], dry=False),
            st, None, idx, log=logs.append)
    assert stats.errors == 0, logs
    assert src.is_file(), logs                               # FBNeo nie traci pliku
    ni = next(e for e in ents if e is not fbn).target_dir / "2010 (USA).zip"
    with zipfile.ZipFile(ni) as z:
        assert z.read("2010 (USA).col") == rom


def test_preview_shows_link_after_parent_takes_file(tmp_path: Path):
    """Podgląd = to, co zrobi naprawa: gdy DAT wyżej zabiera plik z No-intro,
    podgląd pokazuje też link w No-intro (dawniej go nie było — w podglądzie
    plik „wciąż leżał" na starym miejscu)."""
    dats = tmp_path / "dats"; roms = tmp_path / "roms"; tosort = tmp_path / "ToSort"
    tosort.mkdir(); roms.mkdir()
    data = b"GRA-W-NOINTRO-" * 300
    for tier in ("ROMS", "No-intro"):
        _write_dat(dats / tier / "nes.dat", NES, {"Gra (USA)": {"Gra (USA).nes": data}})
    fo.save_order(dats, {"": ["ROMS", "No-intro"]})
    (dats / "_reguly.json").write_text(json.dumps(
        {"ROMS": {"format": "keep"}, "No-intro": {"format": "keep"}}), encoding="utf-8")
    ents = DatStore(dats, roms, use_cache=False).discover()
    apply_rule_targets(ents, DirRules(dats), roms)
    child = next(e for e in ents if "No-intro" in str(e.target_dir))
    child.target_dir.mkdir(parents=True)
    (child.target_dir / "Gra (USA).nes").write_bytes(data)
    st = Settings(dat_root=str(dats), rom_root=str(roms), tosort_dir=str(tosort),
                  ramdisk_enabled=False)
    with FileIndex(tmp_path / "idx.sqlite3") as idx:
        idx.scan(roms, full=True)
        logs: list = []
        repair_collection(RepairOptions(dats=str(dats), roms=str(roms),
                                        tosort=str(tosort), tosorts=[str(tosort)],
                                        dry=True), st, None, idx, log=logs.append)
    moved = [m for m in logs if m.startswith("PRZENIEŚ") and "No-intro" in m]
    relink = [m for m in logs if m.startswith("POPRAW LINK") and "No-intro" in m]
    assert moved and relink, logs


def test_orphan_dir_redundant_hardlinks_deleted_not_tosorted(tmp_path: Path):
    """DAT przeniesiony do innego katalogu (No-intro → Redump): stary katalog
    to sierota z hardlinkami do ROMS. Treść jest w kolekcji → zbędne nazwy
    usuwane (jak w sprzątaniu katalogu DAT-u), NIE wynoszone do ToSort; plik w
    ROMS zostaje, nowy katalog DAT-u dostaje link."""
    dats = tmp_path / "dats"; roms = tmp_path / "roms"; tosort = tmp_path / "ToSort"
    tosort.mkdir(); roms.mkdir()
    data = b"PLYTA-PS2-" * 400
    for tier in ("ROMS", "Redump"):
        _write_dat(dats / tier / "ps2.dat", "Sony - PlayStation 2",
                   {"Gra (USA)": {"Gra (USA).iso": data}})
    fo.save_order(dats, {"": ["ROMS", "Redump"]})
    (dats / "_reguly.json").write_text(json.dumps(
        {"ROMS": {"format": "keep"}, "Redump": {"format": "keep"}}), encoding="utf-8")
    ents = DatStore(dats, roms, use_cache=False).discover()
    apply_rule_targets(ents, DirRules(dats), roms)
    parent = next(e for e in ents if "ROMS" in str(e.target_dir))
    child = next(e for e in ents if e is not parent)
    parent.target_dir.mkdir(parents=True)
    real = parent.target_dir / "Gra (USA).iso"; real.write_bytes(data)
    old = roms / "No-intro" / "Sony - PlayStation 2" / "Gra (USA).iso"   # sierota
    old.parent.mkdir(parents=True); os.link(real, old)
    st = Settings(dat_root=str(dats), rom_root=str(roms), tosort_dir=str(tosort),
                  ramdisk_enabled=False)
    with FileIndex(tmp_path / "idx.sqlite3") as idx:
        idx.scan(roms, full=True)
        logs: list = []
        stats = repair_collection(
            RepairOptions(dats=str(dats), roms=str(roms), tosort=str(tosort),
                          tosorts=[str(tosort)], dry=False),
            st, None, idx, log=logs.append)
    assert stats.errors == 0, logs
    assert real.read_bytes() == data
    assert not old.exists(), logs
    assert not any(tosort.rglob("*.iso")), logs
    assert same_file(child.target_dir / "Gra (USA).iso", real), logs


def _zip_parent_child(tmp_path: Path, n: int = 6):
    dats = tmp_path / "dats"; roms = tmp_path / "roms"; tosort = tmp_path / "ToSort"
    tosort.mkdir(); roms.mkdir()
    games = {f"Gra {i} (Europe)": {f"Gra {i} (Europe).dsk": b"ZX%02d-" % i * 400}
             for i in range(n)}
    _write_dat(dats / "No-intro" / "zx.dat", "Sinclair - ZX Spectrum +3", games)
    _write_dat(dats / "1G1R" / "zx.dat", "Sinclair - ZX Spectrum +3 (Retool)", games)
    fo.save_order(dats, {"": ["No-intro", "1G1R"]})
    (dats / "_reguly.json").write_text(json.dumps(
        {"No-intro": {"format": "zip"}, "1G1R": {"format": "zip"}}), encoding="utf-8")
    ents = DatStore(dats, roms, use_cache=False).discover()
    apply_rule_targets(ents, DirRules(dats), roms)
    parent = next(e for e in ents if "No-intro" in str(e.target_dir))
    child = next(e for e in ents if e is not parent)
    parent.target_dir.mkdir(parents=True)
    for g, rr in games.items():
        with zipfile.ZipFile(parent.target_dir / f"{g}.zip", "w",
                             zipfile.ZIP_DEFLATED) as z:
            for rn, d in rr.items():
                z.writestr(rn, d)
    st = Settings(dat_root=str(dats), rom_root=str(roms), tosort_dir=str(tosort),
                  ramdisk_enabled=False)
    opts = RepairOptions(dats=str(dats), roms=str(roms), tosort=str(tosort),
                         tosorts=[str(tosort)], dry=False, clean=False)
    return games, parent, child, st, opts


def test_bad_zip_parent_repacked_children_link_not_copy(tmp_path: Path):
    """Rodzic (No-intro) ma zipy ze złą metodą → przepakowanie W MIEJSCU; dziecko
    (1G1R, ta sama platforma) ma dostać HARDLINK do przepakowanego pliku, nie
    własną kopię. Dawniej naprawa w miejscu nie zgłaszała kopii fizycznej, a
    reguła „plik DAT-u wyżej = link" nie działała dla zipów (`member`) → 598
    kopii No-intro → 1G1R (ZX, NeoGeo Pocket, Supervision… — każda platforma,
    której zipy rodzica były do przepakowania)."""
    games, parent, child, st, opts = _zip_parent_child(tmp_path)
    # dwoje dzieci JUŻ zlinkowanych do starego (złego) zipa rodzica
    child.target_dir.mkdir(parents=True)
    names = sorted(games)
    for g in names[:2]:
        os.link(parent.target_dir / f"{g}.zip", child.target_dir / f"{g}.zip")
    logs: list = []
    with FileIndex(tmp_path / "idx.sqlite3") as idx:
        idx.scan(tmp_path / "roms", full=True)
        for p in list(parent.target_dir.glob("*.zip")) + list(
                child.target_dir.glob("*.zip")):
            idx.set_bad_zip_method(p, 1)
        s = repair_collection(opts, st, None, idx, log=logs.append)
        assert s.copied == 0 and s.errors == 0, logs
        assert s.repacked == len(games), logs          # tylko pliki rodzica
        for g in names:
            assert same_file(child.target_dir / f"{g}.zip",
                             parent.target_dir / f"{g}.zip"), g
        assert not [m for m in logs if m.startswith("KOPIA")], logs


def test_archive_game_owned_above_is_whole_file():
    """Gra-archiwum z poprawnym zestawem to CAŁY plik także z `member` (nazwa
    ROM-u w środku) — inaczej `owned_above` nie działa dla żadnego zipa."""
    from types import SimpleNamespace
    from chd_buddy.core.rebuilder import Rebuilder
    s = SimpleNamespace(source_path="x.zip", member="x.dsk", via_archive=True,
                        archive_names_ok=True, archive_superset=False)
    assert Rebuilder._whole_file(s)
    s.archive_names_ok = False                        # zła nazwa w środku
    assert not Rebuilder._whole_file(s)
    s = SimpleNamespace(source_path="big.zip", member="x.dsk", via_archive=False,
                        archive_names_ok=True, archive_superset=False)
    assert not Rebuilder._whole_file(s)               # członek cudzego archiwum


def test_empty_rules_file_stops_repair_and_is_never_overwritten(tmp_path: Path):
    """29.09: `_reguly.json` wyzerowany przez przerwany zapis → program liczył
    na DOMYŚLNYCH regułach (inne katalogi docelowe) i planował 4551 plików
    „bez DAT-a" do ToSort. Teraz: kopia .bak ratuje odczyt; bez niej naprawa
    STOP; zapis jednej reguły nie nadpisuje nieczytelnego pliku."""
    import pytest
    from chd_buddy.core.dirrules import save_rule
    games, parent, child, st, opts = _zip_parent_child(tmp_path, n=2)
    dats = Path(opts.dats)
    save_rule(dats, "No-intro", {"naming": "es"})       # zapis → powstaje .bak
    rules_p = dats / "_reguly.json"
    good = rules_p.read_text(encoding="utf-8")
    assert (dats / "_reguly.json.bak").is_file()
    rules_p.write_text("", encoding="utf-8")            # przerwany zapis na NAS
    r = DirRules(dats)
    assert not r.fatal and r.raw                        # odczyt z .bak
    (dats / "_reguly.json.bak").unlink()
    r = DirRules(dats)
    assert r.fatal and not r.raw
    with pytest.raises(OSError):
        save_rule(dats, "1G1R", {"skip": True})         # NIE nadpisuj pustego
    assert rules_p.read_text(encoding="utf-8") == ""
    before = sorted(p.name for p in parent.target_dir.iterdir())
    logs: list = []
    with FileIndex(tmp_path / "idx.sqlite3") as idx:
        idx.scan(tmp_path / "roms", full=True)
        assert repair_collection(opts, st, None, idx, log=logs.append) is None
    assert any("STOP" in m for m in logs), logs
    assert sorted(p.name for p in parent.target_dir.iterdir()) == before
    assert good.strip()


def test_preview_lists_each_operation_once(tmp_path: Path):
    """Podgląd nie zmienia dysku ani indeksu, więc etap 2 i kolejne DAT-y
    widziały stan sprzed operacji już zaplanowanych: ten sam POPRAW LINK
    (etap 1 i 2) i to samo KASUJ z ToSort (dwa DAT-y) szły do podglądu dwa
    razy — zawyżone liczby. Wspólny stan podglądu (_dry_linked/_plan_delete)."""
    import collections
    import re
    games, parent, child, st, opts = _zip_parent_child(tmp_path, n=4)
    # gry leżą TYLKO u dziecka (rodzic je zabierze, dziecko dostanie link)
    child.target_dir.mkdir(parents=True)
    for z in list(parent.target_dir.glob("*.zip")):
        z.replace(child.target_dir / z.name)
    # kopia jednej gry w ToSort — widzą ją oba DAT-y
    first = sorted(child.target_dir.glob("*.zip"))[0]
    (tmp_path / "ToSort" / first.name).write_bytes(first.read_bytes())
    opts.dry = True
    logs: list = []
    with FileIndex(tmp_path / "idx.sqlite3") as idx:
        idx.scan(tmp_path / "roms", full=True); idx.scan(tmp_path / "ToSort", full=True)
        repair_collection(opts, st, None, idx, log=logs.append)
    ops = collections.Counter()
    for m in logs:
        g = re.search(r"(POPRAW LINK|LINK \(tworzę\)|PRZENIEŚ archiwum|KASUJ[^:]*:)"
                      r"\s*(\S.*?)(\s+(⟶|->)\s|$)", m)
        if g:
            ops[(g.group(1), g.group(2).strip())] += 1
    assert ops, logs
    assert [k for k, v in ops.items() if v > 1] == [], logs


def test_have_children_no_nas_check_per_game(tmp_path: Path, monkeypatch):
    """Naprawa: gra „jest" u dziecka (hardlink do rodzica) → program NIE pyta
    dysku o każdą (is_link/lexists = 2 rundy SMB na grę przez Tailscale,
    „80 s bez postępu" na REDUMP GameCube, 30.09). Indeks zna odpowiedź."""
    from chd_buddy.core import rebuilder as rbmod
    games, parent, child, st, opts = _zip_parent_child(tmp_path, n=5)
    child.target_dir.mkdir(parents=True)
    for z in parent.target_dir.glob("*.zip"):
        os.link(z, child.target_dir / z.name)
    asked: list = []
    real = rbmod.is_link

    def spy(p):
        asked.append(str(p))
        return real(p)
    monkeypatch.setattr(rbmod, "is_link", spy)
    with FileIndex(tmp_path / "idx.sqlite3") as idx:
        idx.scan(tmp_path / "roms", full=True)
        s = repair_collection(opts, st, None, idx, log=lambda m: None)
        assert s.errors == 0
    assert [a for a in asked if str(child.target_dir) in a] == []


def test_states_from_reports_equal_to_saved_and_loaded(tmp_path: Path):
    """Po etapie 1 okno dostaje stan z pamięci naprawy (bez czytania dysku w
    wątku okna: 3,8 s = „nie odpowiada") — musi być TAKI SAM jak ten, który
    wczytałby z zapisanego stanu."""
    from chd_buddy.core.datcache import (load_report_states,
                                         save_report_states, states_from_reports)
    from chd_buddy.core.matcher import match_reports
    games, parent, child, st, opts = _zip_parent_child(tmp_path, n=3)
    ents = DatStore(Path(opts.dats), Path(opts.roms), use_cache=False).discover()
    apply_rule_targets(ents, DirRules(Path(opts.dats)), Path(opts.roms))
    with FileIndex(tmp_path / "idx.sqlite3") as idx:
        idx.scan(tmp_path / "roms", full=True)
        reports = match_reports(ents, idx)
    save_report_states(reports, tmp_path / "rs")
    _at, loaded = load_report_states(tmp_path / "rs")
    mem = states_from_reports(reports)

    def flat(d):
        return {(k, g, r): (v.state, v.source_path, v.member, v.via_chd,
                            v.via_archive, v.archive_names_ok)
                for k, gs in d.items() for g, rs in gs.items()
                for r, v in rs.items()}
    assert flat(mem) == flat(loaded) and flat(mem)


def test_cancel_between_dats_skips_finale(tmp_path: Path, monkeypatch):
    """„Przerwij" MIĘDZY DAT-ami etapu 2 (po `rb.run` DAT-u, np. w trakcie
    odbudowy CHD) → finał (sieroty, dedup) pominięty. 30.09: przerwanie o 15:18,
    a sprzątanie sierot szło do 16:13. Kontrola: bez przerwania finał idzie."""
    import threading
    from chd_buddy.core.rebuilder import Rebuilder
    called: list = []
    monkeypatch.setattr(Rebuilder, "sweep_orphans",
                        lambda self, *a, **k: called.append("sweep") or 0)
    monkeypatch.setattr(Rebuilder, "finalize_global",
                        lambda self, *a, **k: called.append("finalize"))
    _run = Rebuilder.run

    def run(self, reps, clean=False, **k):
        r = _run(self, reps, clean=clean, **k)
        if clean and cancel_after[0]:            # etap 2: DAT domknięty w rb.run
            cancel.set()                         # „Przerwij" po nim (odbudowa CHD)
        return r
    monkeypatch.setattr(Rebuilder, "run", run)
    for i, stop in enumerate((False, True)):
        d = tmp_path / str(i); d.mkdir()
        games, parent, child, st, opts = _zip_parent_child(d, n=2)
        opts.clean = True
        cancel = threading.Event()
        cancel_after = [stop]
        called.clear()
        with FileIndex(d / "idx.sqlite3") as idx:
            idx.scan(d / "roms", full=True)
            s = repair_collection(opts, st, None, idx, log=lambda m: None,
                                  cancel=cancel)
        if not stop:
            assert called == ["finalize", "sweep"]   # kontrola: finał działa
        else:
            assert s.cancelled and called == [], called
