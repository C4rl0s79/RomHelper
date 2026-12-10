"""Testy DatStore + matcher + rebuilder (silnik w stylu RomVaulta)."""
from __future__ import annotations

import hashlib
import os
import zlib
from pathlib import Path

import pytest

from chd_buddy.core.datstore import DatStore
from chd_buddy.core.fileindex import FileIndex
from chd_buddy.core.linker import is_link, same_file
from chd_buddy.core.matcher import RomState, match_store
from chd_buddy.core.rebuilder import Rebuilder


def _can_symlink(tmp_path: Path) -> bool:
    t = tmp_path / "_pt.txt"
    t.write_text("x", encoding="utf-8")
    l = tmp_path / "_pl.txt"
    try:
        os.symlink(t, l)
    except OSError:
        return False
    finally:
        l.unlink(missing_ok=True)
        t.unlink(missing_ok=True)
    return True


def _rom_attrs(content: bytes) -> str:
    return (f'size="{len(content)}" crc="{zlib.crc32(content) & 0xFFFFFFFF:08x}" '
            f'md5="{hashlib.md5(content).hexdigest()}" '
            f'sha1="{hashlib.sha1(content).hexdigest()}"')


def _write_dat(path: Path, name: str, games: dict[str, dict[str, bytes]]) -> None:
    """games: {nazwa_gry: {nazwa_romu: zawartość}}"""
    parts = ['<?xml version="1.0"?><datafile>',
             f"<header><name>{name}</name></header>"]
    for game, roms in games.items():
        parts.append(f'<game name="{game}">')
        for rom_name, content in roms.items():
            parts.append(f'<rom name="{rom_name}" {_rom_attrs(content)}/>')
        parts.append("</game>")
    parts.append("</datafile>")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(parts), encoding="utf-8")


@pytest.fixture()
def world(tmp_path: Path):
    """Mały świat: DatRoot z 2 DAT-ami (wspólny plik), RomRoot, ToSort, indeks."""
    dat_root = tmp_path / "dats"
    rom_root = tmp_path / "roms"
    tosort = tmp_path / "tosort"
    shared = b"SHARED-GAME-DATA" * 64
    only_a = b"ONLY-IN-A" * 64
    _write_dat(dat_root / "PS2" / "a.dat", "PS2 (Zestaw A)",
               {"Gra Wspólna": {"Gra Wspólna.iso": shared},
                "Gra A": {"Gra A.iso": only_a}})
    _write_dat(dat_root / "PS2" / "b.dat", "PS2 (Zestaw B)",
               {"Gra Wspólna": {"Gra Wspólna.iso": shared}})
    src = tmp_path / "zrzuty"
    src.mkdir()
    (src / "wspolna_zla_nazwa.iso").write_bytes(shared)
    (src / "gra_a.iso").write_bytes(only_a)
    idx = FileIndex(tmp_path / "idx.sqlite3")
    idx.scan(src)
    return {"dat_root": dat_root, "rom_root": rom_root, "tosort": tosort,
            "src": src, "idx": idx, "shared": shared, "only_a": only_a}


def test_datstore_discovery_and_mapping(world):
    entries = DatStore(world["dat_root"], world["rom_root"]).discover()
    assert [e.name for e in entries] == ["PS2 (Zestaw A)", "PS2 (Zestaw B)"]
    assert entries[0].target_dir == world["rom_root"] / "PS2" / "PS2 (Zestaw A)"


def test_datstore_collision_same_tier_deduped(tmp_path: Path):
    """Identyczny DAT w TYM SAMYM tierze (różne nazwy plików) => jedna kopia,
    kolizja logowana, pliki na dysku nietknięte."""
    dat_root = tmp_path / "dats"
    rom_root = tmp_path / "roms"
    data = b"WSPOLNY" * 20
    _write_dat(dat_root / "ROMS" / "kopia.dat", "Zestaw X", {"Gra": {"Gra.iso": data}})
    import shutil as _sh
    _sh.copy2(dat_root / "ROMS" / "kopia.dat", dat_root / "ROMS" / "kopia2.dat")

    logs: list[str] = []
    entries = DatStore(dat_root, rom_root).discover(log=logs.append)
    assert len(entries) == 1
    assert any("KOLIZJA DAT" in m for m in logs)
    assert (dat_root / "ROMS" / "kopia2.dat").exists()   # nic nie skasowane


def test_datstore_identical_dat_across_tiers_kept_both(tmp_path: Path):
    """Identyczny DAT w RÓŻNYCH tierach (ROMS + No-Intro) => OBA zostają (celowy
    układ: rodzic ROMS + dziecko No-Intro, pliki linkowane), NIE kolizja."""
    dat_root = tmp_path / "dats"
    rom_root = tmp_path / "roms"
    data = b"WSPOLNY" * 20
    _write_dat(dat_root / "ROMS" / "x.dat", "Zestaw X", {"Gra": {"Gra.iso": data}})
    import shutil as _sh
    (dat_root / "No-Intro").mkdir(parents=True, exist_ok=True)
    _sh.copy2(dat_root / "ROMS" / "x.dat", dat_root / "No-Intro" / "x.dat")

    entries = DatStore(dat_root, rom_root).discover()
    tiers = sorted(e.dat_path.parent.name for e in entries)
    assert tiers == ["No-Intro", "ROMS"]          # oba tiery zachowane (nie kolizja)
    # który jest rodzicem, wyznacza kolejność katalogów (_kolejnosc.json /
    # parent_priority) — testowana osobno; tu istotne, że OBA przetrwały.


def test_matcher_states(world):
    entries = DatStore(world["dat_root"], world["rom_root"]).discover()
    reports = match_store(entries, world["idx"])
    # wszystko istnieje, ale poza katalogami docelowymi
    for rep in reports:
        for s in rep.statuses:
            assert s.state == RomState.ELSEWHERE, (s.rom.name, s.state)


def test_cancel_finishes_current_game_skips_next(world, monkeypatch):
    """PRZERWANIE na GRANICY GRY: cancel wyzwolony w trakcie DAT-u dokańcza
    bieżącą grę, ale NIE bierze następnej (i ustawia cancelled). Regresja:
    cancel był sprawdzany tylko raz na DAT — „przerwij" mieliło całą platformę
    (SNESMSU1 = setki gier) mimo żądania stopu."""
    import threading
    idx = world["idx"]
    entries = DatStore(world["dat_root"], world["rom_root"]).discover()
    reports = match_store(entries, idx)
    rb = Rebuilder(idx, tosort=world["tosort"], dry_run=False)
    ev = threading.Event()
    real_process = rb._process
    seen_games: list = []

    def _spy(s):
        seen_games.append(s.game)
        ev.set()                      # po PIERWSZEJ grze zażądaj przerwania
        return real_process(s)

    monkeypatch.setattr(rb, "_process", _spy)
    rb.run(reports, cancel=ev)

    assert rb.cancelled is True
    # przetworzono co najwyżej gry JEDNEJ (pierwszej) rodziny — nie wszystkie
    distinct = set(seen_games)
    assert len(distinct) == 1, f"weszło w kolejne gry mimo przerwania: {distinct}"


def test_rebuild_moves_and_links(world):
    idx = world["idx"]
    entries = DatStore(world["dat_root"], world["rom_root"]).discover()
    reports = match_store(entries, idx)
    rb = Rebuilder(idx, tosort=world["tosort"], dry_run=False)
    st = rb.run(reports)

    a_dir = world["rom_root"] / "PS2" / "PS2 (Zestaw A)"
    b_dir = world["rom_root"] / "PS2" / "PS2 (Zestaw B)"
    # DAT A (priorytet) dostał pliki fizyczne pod kanonicznymi nazwami
    assert (a_dir / "Gra Wspólna.iso").read_bytes() == world["shared"]
    assert not is_link(a_dir / "Gra Wspólna.iso")
    assert (a_dir / "Gra A.iso").read_bytes() == world["only_a"]
    # DAT B dostał LINK do kopii w A (hardlink na tym samym woluminie) —
    # dzieli treść z rodzicem, nie jest osobną kopią
    assert same_file(b_dir / "Gra Wspólna.iso", a_dir / "Gra Wspólna.iso")
    assert (b_dir / "Gra Wspólna.iso").read_bytes() == world["shared"]
    assert st.moved == 2 and st.linked == 1 and st.errors == 0
    # źródło jest puste (pliki przeniesione, nie skopiowane)
    assert list(world["src"].iterdir()) == []
    # indeks zna nowe ścieżki bez ponownego skanu
    row = idx.lookup(a_dir / "Gra Wspólna.iso")
    assert row is not None and row["missing"] == 0

    # drugi przebieg jest idempotentny — nic nie przenosi/linkuje/kopiuje,
    # wszystkie 3 pozycje (A:2 fizyczne + B:1 współdzielone przez hardlink)
    # są już na miejscu (already_ok).
    reports2 = match_store(entries, idx)
    rb2 = Rebuilder(idx, dry_run=False)
    st2 = rb2.run(reports2)
    assert (st2.moved == 0 and st2.linked == 0 and st2.copied == 0
            and st2.errors == 0)
    assert st2.already_ok == 3


def test_parent_moved_repoints_child_link(world):
    """Zmiana katalogu docelowego rodzica → w tym samym przebiegu rodzic
    przenosi swój plik fizyczny do NOWEGO miejsca, a dziecko MUSI dalej mieć
    poprawną treść (inaczej wisi). To był raportowany błąd: „przenoszę pliki
    do nowego katalogu, ale przestają działać linki". Przy hardlinku dziecko
    dzieli i-węzeł z rodzicem — przeniesienie rodzica (rename w obrębie
    woluminu) NIE zrywa dziecka; ważne, że treść jest poprawna i nie ma
    osieroconej kopii w starym miejscu."""
    idx = world["idx"]
    entries = DatStore(world["dat_root"], world["rom_root"]).discover()
    reports = match_store(entries, idx)
    Rebuilder(idx, dry_run=False).run(reports)

    a_dir = world["rom_root"] / "PS2" / "PS2 (Zestaw A)"
    b_dir = world["rom_root"] / "PS2" / "PS2 (Zestaw B)"
    assert not is_link(a_dir / "Gra Wspólna.iso")     # rodzic = fizyczny
    # dziecko dzieli treść z rodzicem (link do kopii w A)
    assert same_file(b_dir / "Gra Wspólna.iso", a_dir / "Gra Wspólna.iso")

    # użytkownik zmienia katalog docelowy rodzica (jak w ustawieniach DAT-a)
    new_a = world["rom_root"] / "PS2" / "PS2 (Zestaw A) NOWY"
    entries[0].target_dir = new_a

    reports2 = match_store(entries, idx)
    st = Rebuilder(idx, dry_run=False).run(reports2)

    # rodzic przeniesiony do nowego katalogu
    assert (new_a / "Gra Wspólna.iso").read_bytes() == world["shared"]
    assert not is_link(new_a / "Gra Wspólna.iso")
    assert not (a_dir / "Gra Wspólna.iso").exists()    # stare miejsce puste
    # dziecko DZIAŁA (czyta zawartość) i dzieli treść z rodzicem w NOWYM miejscu
    link = b_dir / "Gra Wspólna.iso"
    assert link.read_bytes() == world["shared"]        # nie wisi
    assert same_file(link, new_a / "Gra Wspólna.iso")
    assert st.errors == 0


def test_reparent_when_higher_tier_dat_added(tmp_path: Path):
    """Gra istnieje fizycznie TYLKO w niższym tierze (1G1R). Gdy DOCHODZI wpis do
    wyższego tieru (ROMS, parent_priority), naprawa RE-PARENTUJE: jedyna kopia
    fizyczna ląduje w ROMS, a 1G1R dostaje LINK (hardlink) — miejsce dziecka NIE
    może zostać puste. ZASADA usera: jedna kopia fizyczna na grę, reszta linki;
    priorytet decyduje tylko GDZIE leży oryginał. (Regresja: rodzic zabierał plik
    dziecku, a gałąź HAVE liczyła dziecko jako already_ok bez odtworzenia linku →
    gra znikała z 1G1R.)"""
    import json
    from chd_buddy.core.dirrules import DirRules
    dat = tmp_path / "dats"; rom = tmp_path / "roms"
    data = b"GRA-TYLKO-1G1R" * 100
    _write_dat(dat / "ROMS" / "ps.dat", "Sony - PlayStation",
               {"Inna Gra": {"Inna.bin": b"inna" * 50}})
    _write_dat(dat / "1G1R" / "ps.dat", "Sony - PlayStation",
               {"Moja Gra": {"Moja Gra.bin": data}})
    (dat / "_reguly.json").write_text(json.dumps({
        "ROMS": {"parent_priority": True, "format": "keep"},
        "1G1R": {"format": "keep"}}), encoding="utf-8")
    src = tmp_path / "ts"; src.mkdir()
    (src / "moja.bin").write_bytes(data)
    (src / "inna.bin").write_bytes(b"inna" * 50)
    idx = FileIndex(tmp_path / "idx.sqlite3"); idx.scan(src)
    rules = DirRules(dat)

    # FAZA 1: gra tylko w 1G1R → fizyczna w 1G1R, ROMS jej nie ma
    Rebuilder(idx, tosort=tmp_path / "tosort", dry_run=False).run(
        match_store(DatStore(dat, rom, use_cache=False).discover(), idx),
        rules=lambda e: rules.for_entry(e), dedup_roots=[rom])
    g1 = rom / "1G1R" / "Sony - PlayStation" / "Moja Gra.bin"
    gR = rom / "ROMS" / "Sony - PlayStation" / "Moja Gra.bin"
    assert g1.is_file() and not is_link(g1)
    assert not gR.exists()

    # FAZA 2: dochodzi wpis do ROMS (wyższy tier) → re-parenting
    _write_dat(dat / "ROMS" / "ps.dat", "Sony - PlayStation",
               {"Inna Gra": {"Inna.bin": b"inna" * 50},
                "Moja Gra": {"Moja Gra.bin": data}})
    st = Rebuilder(idx, tosort=tmp_path / "tosort", dry_run=False).run(
        match_store(DatStore(dat, rom, use_cache=False).discover(), idx),
        rules=lambda e: rules.for_entry(e), dedup_roots=[rom])

    assert gR.is_file() and gR.read_bytes() == data      # oryginał teraz w ROMS
    assert g1.exists() and g1.read_bytes() == data       # 1G1R NIE puste
    assert same_file(gR, g1)                             # jedna kopia fizyczna
    assert os.stat(gR).st_nlink >= 2                     # jeden i-węzeł, 2 nazwy
    assert st.copied == 0 and st.errors == 0            # bez kopiowania danych


def test_priority_change_no_physical_churn(tmp_path: Path):
    """Zmiana priorytetu (który tier jest rodzicem) przy HARDLINKACH nie robi
    ŻADNEGO ruchu fizycznego — plik i tak jest jednym i-węzłem pod dwiema
    nazwami; naprawa widzi 'już zlinkowane' (already_ok)."""
    import json
    from chd_buddy.core.dirrules import DirRules
    dat = tmp_path / "dats"; rom = tmp_path / "roms"
    data = b"WSPOLNA" * 200
    _write_dat(dat / "ROMS" / "ps.dat", "Sony - PlayStation",
               {"Gra": {"Gra.bin": data}})
    _write_dat(dat / "1G1R" / "ps.dat", "Sony - PlayStation",
               {"Gra": {"Gra.bin": data}})

    def _reg(roms_parent: bool):
        (dat / "_reguly.json").write_text(json.dumps({
            "ROMS": {"parent_priority": roms_parent, "format": "keep"},
            "1G1R": {"parent_priority": not roms_parent, "format": "keep"}}),
            encoding="utf-8")

    src = tmp_path / "ts"; src.mkdir(); (src / "g.bin").write_bytes(data)
    idx = FileIndex(tmp_path / "idx.sqlite3"); idx.scan(src)

    _reg(True)                                           # ROMS = rodzic
    Rebuilder(idx, tosort=tmp_path / "tosort", dry_run=False).run(
        match_store(DatStore(dat, rom, use_cache=False).discover(), idx),
        rules=lambda e: DirRules(dat).for_entry(e), dedup_roots=[rom])
    gR = rom / "ROMS" / "Sony - PlayStation" / "Gra.bin"
    g1 = rom / "1G1R" / "Sony - PlayStation" / "Gra.bin"
    assert same_file(gR, g1)

    _reg(False)                                          # 1G1R = rodzic
    st = Rebuilder(idx, tosort=tmp_path / "tosort", dry_run=False).run(
        match_store(DatStore(dat, rom, use_cache=False).discover(), idx),
        rules=lambda e: DirRules(dat).for_entry(e), dedup_roots=[rom])
    # zero ruchu fizycznego — hardlinki nienaruszone, treść współdzielona
    assert st.copied == 0 and st.moved == 0 and st.errors == 0
    assert same_file(gR, g1)
    assert gR.read_bytes() == data and g1.read_bytes() == data


def test_parent_folder_identical_content_stays_physical(tmp_path: Path):
    """Dwie gry o IDENTYCZNEJ treści na RÓŻNYCH platformach, OBIE w katalogu
    oznaczonym `parent_priority` (np. ten sam dump na MSX i Master System) →
    OBIE fizyczne, ZERO cross-platformowych symlinków. Dziecko spoza rodzica z
    tą samą treścią → link do rodzica. Odwzorowanie realnej reguły ROMS."""
    import json

    from chd_buddy.core.dirrules import DirRules
    dat_root = tmp_path / "dats"
    rom_root = tmp_path / "roms"
    same = b"IDENTYCZNY-DUMP" * 100
    # RODZIC: dwie platformy w katalogu ROMS (parent_priority)
    _write_dat(dat_root / "ROMS" / "msx.dat", "Microsoft - MSX",
               {"Super Boy 3 (Korea) (Unl)": {"Super Boy 3.rom": same}})
    _write_dat(dat_root / "ROMS" / "sms.dat",
               "Sega - Master System - Mark III",
               {"Super Boy III (Korea) (En) (Unl)": {"Super Boy III.sms": same}})
    # DZIECKO: katalog 1G1R (bez parent_priority)
    _write_dat(dat_root / "1G1R" / "sms1g1r.dat",
               "Sega - Master System - Mark III (1G1R)",
               {"Super Boy III (Korea) (En) (Unl)": {"Super Boy III.sms": same}})
    (dat_root / "_reguly.json").write_text(json.dumps({
        "ROMS": {"parent_priority": True, "format": "keep"},
        "1G1R": {"format": "keep"},
    }), encoding="utf-8")
    src = tmp_path / "zrzuty"
    src.mkdir()
    (src / "dump1.bin").write_bytes(same)
    (src / "dump2.bin").write_bytes(same)
    (src / "dump3.bin").write_bytes(same)
    idx = FileIndex(tmp_path / "idx.sqlite3")
    idx.scan(src)

    entries = DatStore(dat_root, rom_root).discover()
    rules = DirRules(dat_root)
    reports = match_store(entries, idx)
    st = Rebuilder(idx, tosort=tmp_path / "tosort", dry_run=False).run(
        reports, rules=lambda e: rules.for_entry(e),
        dedup_roots=[rom_root])

    msx = rom_root / "ROMS" / "Microsoft - MSX" / "Super Boy 3.rom"
    sms = (rom_root / "ROMS" / "Sega - Master System - Mark III"
           / "Super Boy III.sms")
    # OBIE gry-rodzice FIZYCZNE — mimo identycznej treści (różne platformy)
    assert msx.is_file() and not is_link(msx)
    assert sms.is_file() and not is_link(sms)
    assert msx.read_bytes() == same and sms.read_bytes() == same
    # DZIECKO (1G1R) linkuje do RODZICA (nie jest osobną, trzecią kopią
    # fizyczną) — hardlink dzieli i-węzeł z którymś z rodziców o tej treści.
    # (Uwaga: przy dwóch bajtowo identycznych rodzicach claim może wskazać
    # msx zamiast sms — to osobne, utajone zachowanie cross-platform, nie
    # przedmiot tego testu; tu weryfikujemy: dziecko = link, nie kopia.)
    child = (rom_root / "1G1R" / "Sega - Master System - Mark III (1G1R)"
             / "Super Boy III.sms")
    assert same_file(child, sms) or same_file(child, msx)
    assert child.read_bytes() == same
    assert st.errors == 0


def test_bad_zip_method_flagged_by_scan_and_repacked(tmp_path: Path):
    """Cały łańcuch: ZIP o metodzie NIEZGODNEJ (LZMA) w katalogu docelowym →
    SKAN oznacza `bad_zip_method` (tanio, z centralnego katalogu) → matcher
    degraduje HAVE do „do naprawy" → rebuilder PRZEPAKOWUJE na deflate w miejscu.
    Naprawa NIE otwiera innych zipów — polega na fladze ze skanu."""
    import zipfile
    dat_root = tmp_path / "dats"
    rom_root = tmp_path / "roms"
    data = b"CARTRIDGE-ROM" * 300
    _write_dat(dat_root / "nes.dat", "Nintendo - NES",
               {"Game (USA)": {"Game (USA).nes": data}})
    entries = DatStore(dat_root, rom_root).discover()
    entries[0].store_format = "zip"                # kartridż trzymany jako .zip
    tgt = entries[0].target_dir
    tgt.mkdir(parents=True)
    zp = tgt / "Game (USA).zip"
    with zipfile.ZipFile(zp, "w", zipfile.ZIP_LZMA) as z:   # ZŁA metoda (14)
        z.writestr("Game (USA).nes", data)

    idx = FileIndex(tmp_path / "idx.sqlite3")
    idx.scan(rom_root)
    # SKAN oznaczył złą metodę
    assert idx.lookup(zp)["bad_zip_method"] == 1

    reports = match_store(entries, idx)
    sts = [s for r in reports for s in r.statuses]
    assert sts and all(s.bad_zip_method for s in sts)      # matcher: „do naprawy"
    assert all(s.state == RomState.WRONG_NAME for s in sts)

    st = Rebuilder(idx, tosort=tmp_path / "tosort", dry_run=False,
                   zip_method="deflate").run(reports, only_complete=False)
    assert st.repacked == 1 and st.errors == 0
    # po repacku metoda jest już zgodna (store/deflate) i flaga skasowana
    with zipfile.ZipFile(zp) as z:
        assert all(i.compress_type in (0, 8) for i in z.infolist())
        assert z.read("Game (USA).nes") == data            # treść nienaruszona
    assert idx.lookup(zp)["bad_zip_method"] == 0


def test_parent_folder_identical_content_no_symlink_needed(tmp_path: Path):
    """Rdzeń poprawki BEZ symlinków (działa też bez uprawnień): dwie gry-rodzice
    o identycznej treści na różnych platformach → OBIE fizyczne (kopia, nie link).
    Sam ten warunek nie potrzebuje symlinku, więc test biega wszędzie."""
    import json

    from chd_buddy.core.dirrules import DirRules
    dat_root = tmp_path / "dats"
    rom_root = tmp_path / "roms"
    same = b"IDENTYCZNY-DUMP" * 100
    _write_dat(dat_root / "ROMS" / "msx.dat", "Microsoft - MSX",
               {"Super Boy 3 (Korea) (Unl)": {"Super Boy 3.rom": same}})
    _write_dat(dat_root / "ROMS" / "sms.dat",
               "Sega - Master System - Mark III",
               {"Super Boy III (Korea) (En) (Unl)": {"Super Boy III.sms": same}})
    (dat_root / "_reguly.json").write_text(json.dumps({
        "ROMS": {"parent_priority": True, "format": "keep"},
    }), encoding="utf-8")
    src = tmp_path / "zrzuty"
    src.mkdir()
    (src / "dump1.bin").write_bytes(same)
    (src / "dump2.bin").write_bytes(same)
    idx = FileIndex(tmp_path / "idx.sqlite3")
    idx.scan(src)

    entries = DatStore(dat_root, rom_root).discover()
    rules = DirRules(dat_root)
    reports = match_store(entries, idx)
    st = Rebuilder(idx, tosort=tmp_path / "tosort", dry_run=False).run(
        reports, rules=lambda e: rules.for_entry(e), dedup_roots=[rom_root])

    msx = rom_root / "ROMS" / "Microsoft - MSX" / "Super Boy 3.rom"
    sms = (rom_root / "ROMS" / "Sega - Master System - Mark III"
           / "Super Boy III.sms")
    assert msx.is_file() and not is_link(msx)     # oba RODZICE fizyczne
    assert sms.is_file() and not is_link(sms)
    assert msx.read_bytes() == same and sms.read_bytes() == same
    assert st.linked == 0 and st.errors == 0      # ZERO cross-platform linków


def test_relink_if_stale_logic(tmp_path, monkeypatch):
    """Sama logika przepięcia linku (bez uprawnień do symlinków w CI):
    stary/zerwany cel → odtwórz na aktualny; już poprawny → nic nie rób."""
    import chd_buddy.core.rebuilder as rb_mod
    idx = FileIndex(tmp_path / "i.sqlite3")
    rb = Rebuilder(idx, dry_run=False)

    new = tmp_path / "new" / "g.iso"
    new.parent.mkdir(parents=True)
    new.write_bytes(b"DATA")
    link = tmp_path / "child" / "g.iso"
    link.parent.mkdir(parents=True)
    link.write_bytes(b"placeholder")   # udaje istniejący reparse-point

    removed = {"n": 0}
    created = {"args": None}

    def fake_remove(p):
        removed["n"] += 1
        Path(p).unlink(missing_ok=True)

    def fake_create(lp, tgt, is_dir=False):
        created["args"] = (str(lp), str(tgt))
        Path(lp).write_bytes(b"LINK")

    monkeypatch.setattr(rb_mod, "remove_link", fake_remove)
    monkeypatch.setattr(rb_mod, "create_link", fake_create)

    # 1) link celuje w STARE miejsce → przepnij na nowe
    monkeypatch.setattr(os, "readlink", lambda p: str(tmp_path / "old" / "g.iso"))
    assert rb._relink_if_stale(link, new) is True
    assert removed["n"] == 1
    assert os.path.normcase(created["args"][1]) == os.path.normcase(str(new))
    assert rb.stats.linked == 1

    # 2) link już wskazuje właściwy cel → nic nie rób (liczony jako already_ok)
    monkeypatch.setattr(os, "readlink", lambda p: str(new))
    created["args"] = None
    assert rb._relink_if_stale(link, new) is False
    assert created["args"] is None

    # 3) cel jeszcze nie istnieje → zostaw link jak jest
    monkeypatch.setattr(os, "readlink", lambda p: str(tmp_path / "x" / "g.iso"))
    assert rb._relink_if_stale(link, tmp_path / "brak" / "g.iso") is False


def test_retry_locked_recovers_from_transient_lock():
    """WinError 32 (plik chwilowo używany) jest ponawiany, inne błędy nie."""
    from chd_buddy.core.rebuilder import _retry_locked
    calls = {"n": 0}

    def flaky():
        calls["n"] += 1
        if calls["n"] < 3:
            e = OSError("zajęty")
            e.winerror = 32
            raise e
        return "ok"

    assert _retry_locked(flaky, attempts=4, delay=0.01) == "ok"
    assert calls["n"] == 3

    def hard_fail():
        e = OSError("nie ma")
        e.winerror = 2
        raise e

    with pytest.raises(OSError):
        _retry_locked(hard_fail, attempts=3, delay=0.01)


def test_rebuild_progress_counts_real_files_not_statuses(world):
    """Pasek OGÓLNY fazy „naprawa" liczy REALNE pliki źródłowe do ułożenia
    (distinct source), a NIE wszystkie statusy ROM z DAT-ów. Bez tego przy
    9 plikach w ToSort pokazywało „34/35" z definicji całej kolekcji."""
    import os
    from chd_buddy.core.matcher import RomState
    idx = world["idx"]
    entries = DatStore(world["dat_root"], world["rom_root"]).discover()
    reports = match_store(entries, idx)
    n_statuses = sum(len(r.statuses) for r in reports)
    expected = len({os.path.normcase(s.source_path)
                    for r in reports for s in r.statuses
                    if s.state in (RomState.ELSEWHERE, RomState.WRONG_NAME)
                    and s.source_path}) or 1
    assert expected < n_statuses          # realnych plików MNIEJ niż statusów
    calls: list[tuple[int, int, str]] = []
    Rebuilder(idx, dry_run=True).run(
        reports, on_progress=lambda i, n, t: calls.append((i, n, t)))
    naprawa = [(i, n, t) for i, n, t in calls if t.startswith("naprawa")]
    assert naprawa, "brak sygnałów fazy naprawy"
    # total = liczba realnych plików (nie statusów)
    assert all(n == expected for _i, n, _t in naprawa)
    assert naprawa[-1][0] == expected     # osiąga komplet realnych plików


def test_rebuild_dry_run_changes_nothing(world):
    idx = world["idx"]
    entries = DatStore(world["dat_root"], world["rom_root"]).discover()
    reports = match_store(entries, idx)
    st = Rebuilder(idx, dry_run=True).run(reports)
    assert st.moved == 2 and st.linked == 1
    assert not world["rom_root"].exists()
    assert (world["src"] / "gra_a.iso").exists()


def test_rebuild_rename_wrong_name(world, tmp_path: Path):
    idx = world["idx"]
    entries = DatStore(world["dat_root"], world["rom_root"]).discover()
    # plik z dobrą zawartością już w katalogu DAT-u, ale pod złą nazwą;
    # usuwamy też wspólny plik ze źródła, żeby scenariusz nie wymagał symlinków
    a_dir = world["rom_root"] / "PS2" / "PS2 (Zestaw A)"
    a_dir.mkdir(parents=True)
    bad = a_dir / "źle nazwana.iso"
    bad.write_bytes(world["only_a"])
    (world["src"] / "gra_a.iso").unlink()
    (world["src"] / "wspolna_zla_nazwa.iso").unlink()
    idx.scan(world["src"])
    idx.scan(world["rom_root"])

    reports = match_store(entries, idx)
    s = [s for r in reports for s in r.statuses if s.rom.name == "Gra A.iso"][0]
    assert s.state == RomState.WRONG_NAME
    st = Rebuilder(idx, dry_run=False).run(reports)
    assert st.renamed == 1
    assert (a_dir / "Gra A.iso").read_bytes() == world["only_a"]
    assert not bad.exists()


def test_rebuild_clean_moves_unknown_to_tosort(world):
    idx = world["idx"]
    entries = DatStore(world["dat_root"], world["rom_root"]).discover()
    a_dir = world["rom_root"] / "PS2" / "PS2 (Zestaw A)"
    a_dir.mkdir(parents=True)
    junk = a_dir / "smieć.bin"
    junk.write_bytes(b"JUNK" * 10)
    # bez plików źródłowych scenariusz nie wymaga symlinków
    for f in list(world["src"].iterdir()):
        f.unlink()
    idx.scan(world["src"])
    idx.scan(world["rom_root"])

    reports = match_store(entries, idx)
    rb = Rebuilder(idx, tosort=world["tosort"], dry_run=False)
    calls: list[tuple[int, int, str]] = []
    rb.run(reports, clean=True,
           on_progress=lambda i, n, t: calls.append((i, n, t)))
    assert not junk.exists()
    moved = world["tosort"] / "nieznane" / "PS2 (Zestaw A)" / "smieć.bin"  # 0.7.02
    assert moved.exists() and moved.read_bytes() == b"JUNK" * 10
    # FAZA sprzątania rusza pasek ogólny (inaczej stał podczas mielenia ToSort)
    sprzat = [(i, n) for i, n, t in calls if t.startswith("sprzątanie")]
    assert sprzat, "brak sygnałów fazy sprzątania do ToSort"
    assert sprzat[-1][0] >= 1                  # policzył przeniesiony plik


def test_add_canonical_keeps_converted_out_of_tosort(world):
    """Plik zgłoszony jako kanoniczny (np. świeży CHD z konwersji) NIE jest
    traktowany jako nieznany — faza sprzątania go NIE przenosi do ToSort."""
    idx = world["idx"]
    entries = DatStore(world["dat_root"], world["rom_root"]).discover()
    a_dir = world["rom_root"] / "PS2" / "PS2 (Zestaw A)"
    a_dir.mkdir(parents=True)
    # świeży „CHD" po konwersji (nie jest ścieżką kanoniczną z raportu)
    chd = a_dir / "Gra Wspólna.chd"
    chd.write_bytes(b"CHD-PO-KONWERSJI" * 100)
    for f in list(world["src"].iterdir()):
        f.unlink()
    idx.scan(world["src"]); idx.scan(world["rom_root"])
    reports = match_store(entries, idx)

    rb = Rebuilder(idx, tosort=world["tosort"], dry_run=False)
    rb.add_canonical(chd)                          # tak robi callback konwersji
    rb.run(reports, clean=True)
    assert chd.exists()                            # ZOSTAJE na miejscu
    assert not (world["tosort"] / "PS2 (Zestaw A)" / "Gra Wspólna.chd").exists()


def test_convert_from_source_then_placement_skips(tmp_path, monkeypatch):
    """Integracja: konwersja PROSTO ZE ŹRÓDŁA robi ZIP w docelowym, a placement
    (rb.run) POMIJA tę grę (converted_games) i nie układa luźnego źródła; faza
    sprzątania nie wrzuca finału do ToSort."""
    import zipfile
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
    (tosort / "Gra (USA).nes").write_bytes(data)     # źródło w ToSort
    idx = FileIndex(tmp_path / "idx.sqlite3"); idx.scan(tosort)
    entries = DatStore(dat_root, rom_root).discover()
    reports = match_store(entries, idx)

    def rules_fn(e):
        from chd_buddy.core.dirrules import DEFAULT_RULES
        r = dict(DEFAULT_RULES); r["format"] = "zip"; return r

    rb = Rebuilder(idx, tosort=tosort, dry_run=False)
    st_c, done, to_purge = convert_from_source(
        reports, rules_fn, {"settings": None}, index=idx,
        on_converted=rb.add_canonical)
    assert st_c.converted == 1 and done
    target = rom_root / "Nintendo - Nintendo Entertainment System"
    zip_path = target / "Gra (USA).zip"
    assert zip_path.is_file()

    # placement: pomija skonwertowaną grę; sprzątanie nie rusza finału
    rb.run(reports, clean=True, rules=rules_fn,
           delete_placed_from=[tosort], converted_games=done)
    # KONIEC: kasujemy źródła po całości
    from chd_buddy.core.convert import purge_source_files
    purge_source_files(to_purge, index=idx)
    assert zip_path.is_file()                        # finał ZOSTAJE w docelowym
    assert not (target / "Gra (USA).nes").exists()   # brak luźnego w docelowym
    assert not (tosort / "Nintendo - Nintendo Entertainment System"
                / "Gra (USA).zip").exists()          # nie wrzucony do ToSort
    assert not (tosort / "Gra (USA).nes").exists()   # źródło skasowane na końcu
    with zipfile.ZipFile(zip_path) as z:
        assert z.read("Gra (USA).nes") == data


def test_rebuild_link_logic_without_privilege(world, monkeypatch):
    """Weryfikuje hierarchię kopia fizyczna → linki bez uprawnień do symlinków.

    Podstawiamy create_link/is_link w module rebuildera: 'link' to pusty plik
    zapamiętany w zbiorze. Sprawdzamy claimy i idempotencję niezależnie od
    trybu dewelopera.
    """
    import chd_buddy.core.rebuilder as rb_mod
    fake_links: dict[str, str] = {}

    def fake_create_link(link_path, target, is_dir):
        # jak os.link/os.symlink: zajęta ścieżka = FileExistsError
        if os.path.lexists(link_path):
            raise FileExistsError(str(link_path))
        Path(link_path).parent.mkdir(parents=True, exist_ok=True)
        Path(link_path).touch()
        fake_links[os.path.normcase(str(link_path))] = str(target)
        return "sym"

    monkeypatch.setattr(rb_mod, "create_link", fake_create_link)
    monkeypatch.setattr(
        rb_mod, "is_link",
        lambda p: os.path.normcase(str(p)) in fake_links)

    idx = world["idx"]
    entries = DatStore(world["dat_root"], world["rom_root"]).discover()
    st = Rebuilder(idx, dry_run=False).run(match_store(entries, idx))
    assert st.moved == 2 and st.linked == 1 and st.errors == 0

    a = world["rom_root"] / "PS2" / "PS2 (Zestaw A)" / "Gra Wspólna.iso"
    b = world["rom_root"] / "PS2" / "PS2 (Zestaw B)" / "Gra Wspólna.iso"
    assert a.read_bytes() == world["shared"]           # kopia fizyczna w A
    assert fake_links[os.path.normcase(str(b))] == str(a)  # B linkuje do A

    # drugi przebieg: nic do zrobienia
    st2 = Rebuilder(idx, dry_run=False).run(match_store(entries, idx))
    assert st2.moved == 0 and st2.linked == 0 and st2.errors == 0


def test_rebuild_unpacks_from_zip_with_verification(world):
    """Gra w ZIP-ie (jak zrzuty Redump): dopasowanie po CRC z centralnego
    katalogu, wypakowanie z weryfikacją SHA-1, archiwum nietknięte."""
    import zipfile
    idx = world["idx"]
    entries = DatStore(world["dat_root"], world["rom_root"]).discover()
    # usuń luźne źródła; zostaw grę A tylko w archiwum + śmieć w tym samym zipie
    (world["src"] / "gra_a.iso").unlink()
    (world["src"] / "wspolna_zla_nazwa.iso").unlink()
    zpath = world["src"] / "paczka.zip"
    with zipfile.ZipFile(zpath, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("Gra A.iso", world["only_a"])
        zf.writestr("readme.txt", "nie gra")
    idx.scan(world["src"])

    reports = match_store(entries, idx)
    s = [s for r in reports for s in r.statuses if s.rom.name == "Gra A.iso"][0]
    assert s.state == RomState.ELSEWHERE
    assert s.member == "Gra A.iso" and s.source_path == str(zpath)

    rb = Rebuilder(idx, dry_run=False)
    st = rb.run(reports)
    assert st.unpacked == 1 and st.errors == 0
    out = world["rom_root"] / "PS2" / "PS2 (Zestaw A)" / "Gra A.iso"
    assert out.read_bytes() == world["only_a"]
    assert zpath.exists()                       # archiwum zostaje
    # wypakowany plik jest w indeksie => drugi przebieg nic nie robi
    reports2 = match_store(entries, idx)
    st2 = Rebuilder(idx, dry_run=False).run(reports2)
    assert st2.unpacked == 0 and st2.already_ok >= 1


def test_rebuild_unpacks_from_7z(world):
    """Gra w archiwum 7z: indeks z nagłówka (py7zr), wypakowanie z weryfikacją."""
    py7zr = pytest.importorskip("py7zr")
    idx = world["idx"]
    entries = DatStore(world["dat_root"], world["rom_root"]).discover()
    (world["src"] / "gra_a.iso").unlink()
    (world["src"] / "wspolna_zla_nazwa.iso").unlink()
    zpath = world["src"] / "paczka.7z"
    with py7zr.SevenZipFile(zpath, "w") as zf:
        zf.writestr(world["only_a"], "Gra A.iso")
    idx.scan(world["src"])

    reports = match_store(entries, idx)
    s = [s for r in reports for s in r.statuses if s.rom.name == "Gra A.iso"][0]
    assert s.state == RomState.ELSEWHERE
    assert s.member == "Gra A.iso" and s.source_path == str(zpath)

    st = Rebuilder(idx, dry_run=False).run(reports)
    assert st.unpacked == 1 and st.errors == 0
    out = world["rom_root"] / "PS2" / "PS2 (Zestaw A)" / "Gra A.iso"
    assert out.read_bytes() == world["only_a"]
    assert zpath.exists()


def test_rebuild_zip_verification_rejects_bad_content(world):
    """Zła zawartość (CRC sfałszowany na zgodny, ale SHA-1 inny) NIE jest
    dopasowana — bo NOWE archiwa skanujemy PEŁNIE (SHA-1 zawartości), więc
    kłamstwo w CRC nie przechodzi. Gra = brak, nic nie ląduje."""
    import zipfile
    import zlib
    idx = world["idx"]
    entries = DatStore(world["dat_root"], world["rom_root"]).discover()
    for f in list(world["src"].iterdir()):
        f.unlink()
    zpath = world["src"] / "podrobka.zip"
    fake = b"INNE DANE" * 64
    with zipfile.ZipFile(zpath, "w") as zf:
        zf.writestr("Gra A.iso", fake)
    idx.scan(world["src"])                 # pełny skan członków → realny SHA-1
    # sfałszuj CRC+rozmiar na zgodne z DAT-em — ale SHA-1 (policzony) zdradza
    good = world["only_a"]
    idx._db.execute(
        "UPDATE members SET crc32=?, size=? WHERE archive=?",
        (f"{zlib.crc32(good) & 0xFFFFFFFF:08x}", len(good), str(zpath)))
    idx._db.commit()

    reports = match_store(entries, idx)
    s = [s for r in reports for s in r.statuses if s.rom.name == "Gra A.iso"][0]
    assert s.state == RomState.MISSING     # SHA-1 nie pasuje → NIE dopasowane
    st = Rebuilder(idx, dry_run=False).run(reports)
    assert not (world["rom_root"] / "PS2" / "PS2 (Zestaw A)" / "Gra A.iso").exists()


def test_no_copy_when_symlink_impossible(world, monkeypatch):
    """ZASADA: gdy symlinku NIE DA SIĘ utworzyć — NIC nie powstaje.
    Żadnych kopii (duplikaty zapychały dysk); miejsce zostaje puste."""
    import chd_buddy.core.rebuilder as rb_mod
    from chd_buddy.core.linker import LinkPrivilegeError

    def deny(*_a, **_k):
        raise LinkPrivilegeError("brak uprawnień (test)")

    monkeypatch.setattr(rb_mod, "create_link", deny)
    idx = world["idx"]
    entries = DatStore(world["dat_root"], world["rom_root"]).discover()
    st = Rebuilder(idx, dry_run=False).run(match_store(entries, idx))
    assert st.errors == 0 and st.linked == 0
    assert st.copied == 0                      # NIC nie skopiowane
    assert st.links_skipped == 1               # pominięty symlink policzony
    b = world["rom_root"] / "PS2" / "PS2 (Zestaw B)" / "Gra Wspólna.iso"
    assert not b.exists()                      # miejsce po prostu PUSTE


def test_make_links_false_skips_links_entirely(world):
    """Wyłączona opcja symlinków: nie próbujemy linkować i nic nie kopiujemy."""
    idx = world["idx"]
    entries = DatStore(world["dat_root"], world["rom_root"]).discover()
    st = Rebuilder(idx, dry_run=False, make_links=False).run(
        match_store(entries, idx))
    assert st.linked == 0 and st.copied == 0 and st.links_skipped >= 1
    assert not (world["rom_root"] / "PS2" / "PS2 (Zestaw B)" / "Gra Wspólna.iso").exists()


def test_subdir_per_game_layout_and_rule(tmp_path: Path):
    """Gra wieloplikowa luzem => podkatalog per gra (domyślnie);
    reguła subdir_per_game=false wraca do układu płaskiego;
    gra jednoplikowa i CHD zawsze płasko."""
    import json as _json
    from chd_buddy.core.dirrules import DirRules, apply_rule_targets
    dat_root = tmp_path / "dats"
    rom_root = tmp_path / "roms"
    t1, t2 = b"T1" * 60, b"T2" * 60
    solo = b"SOLO" * 60
    _write_dat(dat_root / "s.dat", "Saturn",
               {"Gra CD (Europe)": {"Gra CD (Europe) (Track 1).bin": t1,
                                    "Gra CD (Europe) (Track 2).bin": t2},
                "Solo (USA)": {"Solo (USA).iso": solo}})
    src = tmp_path / "zrzuty"
    src.mkdir()
    (src / "a.bin").write_bytes(t1)
    (src / "b.bin").write_bytes(t2)
    (src / "c.iso").write_bytes(solo)
    idx = FileIndex(tmp_path / "idx.sqlite3")
    idx.scan(src)

    entries = DatStore(dat_root, rom_root).discover()
    st = Rebuilder(idx, dry_run=False).run(match_store(entries, idx))
    assert st.moved == 3 and st.errors == 0
    d = rom_root / "Saturn"
    assert (d / "Gra CD (Europe)" / "Gra CD (Europe) (Track 1).bin").exists()
    assert (d / "Gra CD (Europe)" / "Gra CD (Europe) (Track 2).bin").exists()
    assert (d / "Solo (USA).iso").exists()          # jednoplikowa płasko
    # drugi przebieg: wszystko na miejscu
    st2 = Rebuilder(idx, dry_run=False).run(match_store(entries, idx))
    assert st2.moved == 0 and st2.renamed == 0 and st2.already_ok == 3

    # reguła subdir_per_game=false => powrót do płaskiego (rename do góry)
    (dat_root / "_reguly.json").write_text(
        _json.dumps({"Saturn": {"subdir_per_game": False}}), encoding="utf-8")
    entries2 = DatStore(dat_root, rom_root).discover()
    rules = DirRules(dat_root)
    apply_rule_targets(entries2, rules, rom_root)
    st3 = Rebuilder(idx, dry_run=False).run(match_store(entries2, idx),
                                            rules=rules.for_entry)
    assert st3.renamed == 2
    assert (d / "Gra CD (Europe) (Track 1).bin").exists()
    assert not (d / "Gra CD (Europe)").exists()     # pusty katalog sprzątnięty


def test_rebuild_only_complete_games(world, tmp_path: Path):
    """Gra z brakującym plikiem nie jest budowana (domyślnie), chyba że
    only_complete=False — jak „Only keep complete sets" w RomVaulcie."""
    dat_root = tmp_path / "dats2"
    rom_root = tmp_path / "roms2"
    have = b"MAM-TEN-PLIK" * 50
    missing = b"TEGO-NIE-MAM" * 50
    _write_dat(dat_root / "x.dat", "Zestaw X",
               {"Gra Dwuplikowa": {"Track 01.bin": have,
                                   "Track 02.bin": missing}})
    src = tmp_path / "zrzuty2"
    src.mkdir()
    (src / "track1.bin").write_bytes(have)
    idx = FileIndex(tmp_path / "idx2.sqlite3")
    idx.scan(src)

    entries = DatStore(dat_root, rom_root).discover()
    st = Rebuilder(idx, dry_run=False).run(match_store(entries, idx))
    assert st.moved == 0 and st.incomplete == 1
    assert not rom_root.exists()

    st2 = Rebuilder(idx, dry_run=False).run(match_store(entries, idx),
                                            only_complete=False)
    assert st2.moved == 1
    # gra wieloplikowa luzem => podkatalog per gra
    assert (rom_root / "Zestaw X" / "Gra Dwuplikowa" / "Track 01.bin").exists()


def test_matcher_chd_content_hit(world, tmp_path: Path):
    """Plik .chd trafia w DAT przez SHA-1 zawartości (data_sha1)."""
    idx = world["idx"]
    # usuń źródłowe pliki, zostaw "CHD" z zawartością Gry A w data_sha1
    for f in list(world["src"].iterdir()):
        f.unlink()
    chd = world["src"] / "gra_a.chd"
    chd.write_bytes(b"fake-chd-container")
    content_sha1 = hashlib.sha1(world["only_a"]).hexdigest()
    idx.scan(world["src"], chd_prober=lambda p: content_sha1)

    entries = DatStore(world["dat_root"], world["rom_root"]).discover()
    reports = match_store(entries, idx)
    s = [s for r in reports for s in r.statuses if s.rom.name == "Gra A.iso"][0]
    assert s.state == RomState.ELSEWHERE and s.via_chd
    assert s.canonical_path.name == "Gra A.chd"


def test_game_stats_counts_games_not_shared_roms(tmp_path: Path):
    """Współdzielona ścieżka gry, której NIE mam, nie może zawyżać
    'do naprawy' — statystyki liczą całe gry, nie pojedyncze ROM-y."""
    from chd_buddy.core.matcher import match_entry
    dat_root = tmp_path / "dats"
    rom_root = tmp_path / "roms"
    shared = b"AUDIO-CISZA" * 40
    # mam grę A w całości; gry B nie mam, ale dzieli ścieżkę audio z A
    _write_dat(dat_root / "dc.dat", "Dreamcast",
               {"Gra A (USA)": {"Gra A (USA) (Track 1).bin": b"DANE-A" * 40,
                                "Gra A (USA) (Track 2).bin": shared},
                "Gra B (USA)": {"Gra B (USA) (Track 1).bin": b"DANE-B" * 40,
                                "Gra B (USA) (Track 2).bin": shared}})
    src = tmp_path / "roms" / "Dreamcast" / "Gra A (USA)"
    src.mkdir(parents=True)
    (src / "Gra A (USA) (Track 1).bin").write_bytes(b"DANE-A" * 40)
    (src / "Gra A (USA) (Track 2).bin").write_bytes(shared)
    idx = FileIndex(tmp_path / "idx.sqlite3")
    idx.scan(rom_root)

    entries = DatStore(dat_root, rom_root).discover()
    rep = match_entry(entries[0], idx)
    total, complete, fix, miss = rep.game_stats()
    assert total == 2
    assert complete == 1        # Gra A na miejscu
    assert fix == 0             # Gra B NIE liczy się jako "do naprawy"…
    assert miss == 1            # …tylko jako brak (nie mam Track 1)


def test_save_priority_and_settings_roundtrip(tmp_path: Path):
    """Zapis hierarchii (_priorytet.txt) i reguł per DAT (_reguly.json)."""
    from chd_buddy.core.datstore import save_priority, group_by_platform
    from chd_buddy.core.dirrules import DirRules, save_rule
    dat_root = tmp_path / "dats"
    rom_root = tmp_path / "roms"
    _write_dat(dat_root / "full.dat", "Sony - PlayStation 2 - Datfile",
               {"A": {"a.iso": b"x" * 40}, "B": {"b.iso": b"y" * 40}})
    _write_dat(dat_root / "g1r.dat", "Sony - PlayStation 2 (Redump - 1G1R)",
               {"A": {"a.iso": b"x" * 40}})
    entries = DatStore(dat_root, rom_root).discover()

    groups = group_by_platform(entries)
    assert len(groups) == 1                       # obie na jednej platformie
    ps2 = next(iter(groups.values()))
    assert ps2[0].rom_count > ps2[1].rom_count    # rodzic = większy

    # ustaw mniejszy jako rodzic ręcznie
    save_priority(dat_root, [ps2[1].name, ps2[0].name])
    entries2 = DatStore(dat_root, rom_root).discover()
    assert entries2[0].name == ps2[1].name        # ręczny priorytet działa

    # reguła per DAT
    p = save_rule(dat_root, "Sony - PlayStation 2 - Datfile",
                  {"format": "chd", "subdir_per_game": False})
    eff = DirRules(dat_root).for_entry(entries2[-1])  # pełny (Datfile)
    assert eff["format"] == "chd" and eff["subdir_per_game"] is False
    # domyślne wartości nie zaśmiecają pliku
    import json
    data = json.loads(p.read_text(encoding="utf-8"))
    assert "only_complete" not in data["Sony - PlayStation 2 - Datfile"]


def test_suggest_format_disc_vs_cartridge():
    from chd_buddy.core.dirrules import suggest_format
    assert suggest_format("PS2") == "chd"
    assert suggest_format("SATURN") == "chd"
    assert suggest_format("GCN") == "rvz"        # GameCube → RVZ
    assert suggest_format("WII") == "rvz"
    assert suggest_format("SNES") == "keep"      # kartridż


def test_platform_key_groups_variants():
    """Warianty tej samej platformy dają ten sam klucz; różne platformy nie."""
    from chd_buddy.core.datstore import platform_key
    ps2 = {
        platform_key("Sony - PlayStation 2 - Datfile (11719)"),
        platform_key("Sony - PlayStation 2 (Redump - Fresh1G1R - PropeR)"),
        platform_key("Sony - PlayStation 2 (Retool)"),
    }
    assert len(ps2) == 1
    assert platform_key("Sega - Saturn - Datfile (2397)") != next(iter(ps2))
    assert platform_key("Nintendo - Nintendo 64 (Retool)") == "nintendo nintendo 64"


def test_priority_per_platform_not_global(tmp_path: Path):
    """Priorytet parent→child liczony PER PLATFORMA: w obrębie PS2 większy
    jest rodzicem; wielki DAT Saturna NIE jest rodzicem małego PS2."""
    from chd_buddy.core.datstore import platform_key
    dat_root = tmp_path / "dats"
    rom_root = tmp_path / "roms"
    # PS2: pełny (2 gry) + 1G1R (1 gra); Saturn: wielki (5 gier)
    _write_dat(dat_root / "ROMS" / "ps2full.dat", "Sony - PlayStation 2 - Datfile",
               {f"PS2 Gra {i}": {f"g{i}.iso": bytes([i]) * 40} for i in range(2)})
    _write_dat(dat_root / "1G1R" / "ps2.dat",
               "Sony - PlayStation 2 (Redump - Fresh1G1R)",
               {"PS2 Gra 0": {"g0.iso": bytes([0]) * 40}})
    _write_dat(dat_root / "ROMS" / "saturn.dat", "Sega - Saturn - Datfile",
               {f"Sat Gra {i}": {f"s{i}.iso": bytes([100 + i]) * 40}
                for i in range(5)})

    entries = DatStore(dat_root, rom_root).discover()
    # w obrębie PS2: pełny (2) przed 1G1R (1)
    ps2 = [e for e in entries if platform_key(e.name) == "sony playstation 2"]
    assert [e.rom_count for e in ps2] == [2, 1]
    assert "Datfile" in ps2[0].name           # rodzic = pełny
    # Saturn (5 gier) nie wpycha się między warianty PS2
    ps2_idx = [i for i, e in enumerate(entries)
               if platform_key(e.name) == "sony playstation 2"]
    assert ps2_idx == [ps2_idx[0], ps2_idx[0] + 1]  # PS2 obok siebie


def test_dat_priority_bigger_is_parent(tmp_path: Path):
    """W obrębie platformy większy DAT (pełna biblioteka) jest rodzicem;
    _priorytet.txt pozwala ręcznie odwrócić hierarchię tej platformy."""
    dat_root = tmp_path / "dats"
    rom_root = tmp_path / "roms"
    a = b"WSPOLNY-PLIK" * 30
    # obie warianty TEJ SAMEJ platformy (Sony - PlayStation 2)
    _write_dat(dat_root / "maly.dat", "Sony - PlayStation 2 (Redump - Fresh1G1R)",
               {"Gra": {"Gra.iso": a}})
    _write_dat(dat_root / "duzy.dat", "Sony - PlayStation 2 - Datfile",
               {"Gra": {"Gra.iso": a}, "Inna": {"Inna.iso": b"X" * 40}})
    entries = DatStore(dat_root, rom_root).discover()
    assert [e.name for e in entries] == [
        "Sony - PlayStation 2 - Datfile",
        "Sony - PlayStation 2 (Redump - Fresh1G1R)"]        # pełny = rodzic

    (dat_root / "_priorytet.txt").write_text(
        "# rodzic:\nSony - PlayStation 2 (Redump - Fresh1G1R)\n",
        encoding="utf-8")
    entries2 = DatStore(dat_root, rom_root).discover()
    assert [e.name for e in entries2] == [
        "Sony - PlayStation 2 (Redump - Fresh1G1R)",        # ręcznie na rodzica
        "Sony - PlayStation 2 - Datfile"]


def test_chd_satisfies_whole_multitrack_game(tmp_path: Path):
    """CHD zaspokaja CAŁĄ grę CD (wiele binów + cue): jeden plik <gra>.chd,
    jedna operacja przeniesienia, rodzeństwo liczone jako na miejscu."""
    dat_root = tmp_path / "dats"
    rom_root = tmp_path / "roms"
    t1, t2 = b"TRACK-1" * 50, b"TRACK-2" * 50
    cue = b"FILE bin"
    _write_dat(dat_root / "sat.dat", "Saturn",
               {"Gra CD (Europe)": {"Gra CD (Europe) (Track 1).bin": t1,
                                    "Gra CD (Europe) (Track 2).bin": t2,
                                    "Gra CD (Europe).cue": cue}})
    src = tmp_path / "zrzuty"
    src.mkdir()
    (src / "jakis_chd.chd").write_bytes(b"chd-container")
    idx = FileIndex(tmp_path / "idx.sqlite3")
    # głęboka identyfikacja podkłada ODCISK KOMPLETU ścieżek (nie pojedynczą
    # sumę — wydania 1S/5S dzielą ścieżkę danych i różnią się tylko audio)
    profile = hashlib.sha1(",".join(
        [hashlib.sha1(t1).hexdigest(), hashlib.sha1(t2).hexdigest()]
    ).encode("ascii")).hexdigest()
    idx.scan(src, chd_prober=lambda p: profile)

    entries = DatStore(dat_root, rom_root).discover()
    reports = match_store(entries, idx)
    sts = reports[0].statuses
    assert all(s.via_chd and s.state == RomState.ELSEWHERE for s in sts)
    assert {str(s.canonical_path) for s in sts} == {
        str(rom_root / "Saturn" / "Gra CD (Europe).chd")}

    st = Rebuilder(idx, dry_run=False).run(reports)
    assert st.moved == 1 and st.errors == 0 and st.conflicts == 0
    assert (rom_root / "Saturn" / "Gra CD (Europe).chd").read_bytes() == \
        b"chd-container"
    # drugi przebieg: wszystko na miejscu
    st2 = Rebuilder(idx, dry_run=False).run(match_store(entries, idx))
    assert st2.moved == 0 and st2.errors == 0
    assert st2.already_ok == 3   # trzy ROM-y gry wskazują ten sam CHD


def test_missing_cue_does_not_block_game(tmp_path: Path):
    """DAT wymaga .cue, ale w źródle go nie ma — gra i tak jest budowana
    (cue bywa generowany przy ekstrakcji z CHD)."""
    dat_root = tmp_path / "dats"
    rom_root = tmp_path / "roms"
    data = b"BIN-DATA" * 40
    _write_dat(dat_root / "x.dat", "Zestaw",
               {"Gra": {"Gra (Track 1).bin": data, "Gra.cue": b"FILE"}})
    src = tmp_path / "zrzuty"
    src.mkdir()
    (src / "cos.bin").write_bytes(data)     # jest bin, nie ma cue
    idx = FileIndex(tmp_path / "idx.sqlite3")
    idx.scan(src)

    entries = DatStore(dat_root, rom_root).discover()
    st = Rebuilder(idx, dry_run=False).run(match_store(entries, idx))
    assert st.moved == 1 and st.incomplete == 0
    assert (rom_root / "Zestaw" / "Gra" / "Gra (Track 1).bin").exists()


def test_scan_cancel_keeps_progress_and_no_missing(tmp_path, monkeypatch):
    """Przerwany skan: to co policzone ZOSTAJE w bazie, a plików NIE
    oznaczamy jako brakujących (nie obeszliśmy całego drzewa)."""
    import threading
    from chd_buddy.core.fileindex import FileIndex
    d = tmp_path / "roms"
    d.mkdir()
    for i in range(8):
        (d / f"g{i}.bin").write_bytes(bytes([i]) * 4096)
    idx = FileIndex(tmp_path / "i.sqlite3")
    idx.scan(d)                                  # pełny skan bazowy
    n_all = len(idx.all_under(d))
    assert n_all == 8

    cancel = threading.Event()
    seen = {"n": 0}

    def on_file(n, p):
        seen["n"] = n
        if n >= 3:
            cancel.set()                         # przerwij w połowie

    st = idx.scan(d, full=True, on_file=on_file, cancel=cancel)
    assert st.cancelled is True
    assert st.missing == 0                       # nic nie oznaczone jako brak
    assert len(idx.all_under(d)) == 8            # wpisy zachowane
    idx.close()


def test_rebuild_cancel_skips_clean_and_dedup(world):
    """Przerwana naprawa NIE sprząta do ToSort i NIE dedupuje — inaczej
    nieprzetworzone jeszcze pliki zostałyby uznane za nieznane."""
    import threading
    idx = world["idx"]
    entries = DatStore(world["dat_root"], world["rom_root"]).discover()
    reports = match_store(entries, idx)
    cancel = threading.Event()
    cancel.set()                                 # przerwij od razu
    rb = Rebuilder(idx, tosort=world["src"], dry_run=False)
    st = rb.run(reports, clean=True, dedup_roots=[world["rom_root"]],
                delete_placed_from=[world["src"]], cancel=cancel)
    assert rb.cancelled is True
    assert st.tosorted == 0 and st.deduped == 0 and st.tosort_deleted == 0


def test_empty_marker_rom_created_and_matched(tmp_path: Path):
    """Gra MSU-1: obok .sfc jest pusty plik-znacznik .msu (size=0, crc="-",
    bez sum). Matcher: MISSING gdy go brak, HAVE gdy leży (0 bajtów). Rebuilder
    TWORZY pusty plik → gra staje się kompletna (bez tego DAT MSU-1 nigdy nie
    dawał się odtworzyć)."""
    dat_root = tmp_path / "dats"; rom_root = tmp_path / "roms"
    src = tmp_path / "src"; src.mkdir()
    sfc = b"SNES-ROM-DANE" * 100
    # DAT ręcznie — pusty .msu ma size=0 i crc="-" (BEZ md5/sha1)
    (dat_root / "msu").mkdir(parents=True)
    (dat_root / "msu" / "msu.dat").write_text(
        '<?xml version="1.0"?><datafile><header><name>msu</name></header>'
        '<game name="gra (usa) (msu1)">'
        f'<rom name="gra (usa) (msu1).sfc" {_rom_attrs(sfc)}/>'
        '<rom name="gra (usa) (msu1).msu" size="0" crc="-"/>'
        '</game></datafile>', encoding="utf-8")
    # źródło: tylko .sfc (pod właściwą nazwą, w podkatalogu gry docelowej)
    gdir = rom_root / "msu" / "gra (usa) (msu1)"
    gdir.mkdir(parents=True)
    (gdir / "gra (usa) (msu1).sfc").write_bytes(sfc)
    idx = FileIndex(tmp_path / "idx.sqlite3"); idx.scan(rom_root)
    entries = DatStore(dat_root, rom_root).discover()
    reports = match_store(entries, idx)
    g = reports[0]
    # PRZED: .msu = CREATABLE (pusty marker do utworzenia, NIE „brak"),
    # .sfc obecny (gdzieś)
    by = {s.rom.name: s.state for s in g.statuses}
    assert by["gra (usa) (msu1).msu"] == RomState.CREATABLE
    assert by["gra (usa) (msu1).sfc"] != RomState.MISSING
    # gra NIE liczy się jako „brak" — pusty marker to „do naprawy"
    _tot, _comp, _fix, _miss = g.game_stats()
    assert _miss == 0 and _fix >= 1

    rb = Rebuilder(idx, tosort=None, dry_run=False)
    st = rb.run(reports)
    assert st.created == 1
    # pusty plik-znacznik powstał w ścieżce KANONICZNEJ .msu
    msu = g.statuses[[s.rom.name for s in g.statuses].index(
        "gra (usa) (msu1).msu")].canonical_path
    assert Path(msu).is_file() and Path(msu).stat().st_size == 0

    # PO: przeskanuj i dopasuj ponownie — gra KOMPLETNA (wszystko HAVE)
    idx.scan(rom_root)
    reports2 = match_store(DatStore(dat_root, rom_root).discover(), idx)
    by2 = {s.rom.name: s.state for s in reports2[0].statuses}
    assert by2["gra (usa) (msu1).msu"] == RomState.HAVE
    assert all(s.state == RomState.HAVE for s in reports2[0].statuses)


def test_empty_marker_dry_run_creates_nothing(tmp_path: Path):
    """Podgląd (dry_run) NIE tworzy pustego pliku-znacznika."""
    dat_root = tmp_path / "dats"; rom_root = tmp_path / "roms"
    (dat_root / "msu").mkdir(parents=True)
    sfc = b"X" * 50
    (dat_root / "msu" / "msu.dat").write_text(
        '<?xml version="1.0"?><datafile><header><name>msu</name></header>'
        '<game name="g (msu1)">'
        f'<rom name="g (msu1).sfc" {_rom_attrs(sfc)}/>'
        '<rom name="g (msu1).msu" size="0" crc="-"/>'
        '</game></datafile>', encoding="utf-8")
    gdir = rom_root / "msu" / "g (msu1)"; gdir.mkdir(parents=True)
    (gdir / "g (msu1).sfc").write_bytes(sfc)
    idx = FileIndex(tmp_path / "idx.sqlite3"); idx.scan(rom_root)
    reports = match_store(DatStore(dat_root, rom_root).discover(), idx)
    rb = Rebuilder(idx, tosort=None, dry_run=True)
    st = rb.run(reports)
    assert st.created == 1                       # policzone w podglądzie
    assert not (gdir / "g (msu1).msu").exists()  # ale plik NIE powstał


def test_claim_key_uses_all_dat_sums():
    """Dedup łączy dwa ROM-y w jedną kopię fizyczną (link) TYLKO, gdy zgadzają
    się WSZYSTKIE sumy z DAT (size+CRC+MD5+SHA-1). Sam zgodny SHA-1 przy innym
    CRC/rozmiarze → RÓŻNE klucze (osobne kopie), nie błędny link."""
    from chd_buddy.core.datfile import DatRom
    from chd_buddy.core.matcher import RomStatus, RomState
    from chd_buddy.core.rebuilder import _claim_key

    def st(name, size, crc, md5, sha1):
        return RomStatus(None, "g", DatRom(name, size, crc, md5, sha1),
                         RomState.ELSEWHERE)

    a = st("a.pcm", 100, "aabbccdd", "d0"*16, "11"*20)
    b = st("b.pcm", 100, "aabbccdd", "d0"*16, "11"*20)   # WSZYSTKO równe
    assert _claim_key(a) == _claim_key(b)                # → jedna kopia + link

    # ten sam SHA-1, ale INNY rozmiar → różne klucze (osobne kopie)
    c = st("c.pcm", 999, "aabbccdd", "d0"*16, "11"*20)
    assert _claim_key(a) != _claim_key(c)
    # ten sam SHA-1, ale INNY CRC → różne klucze
    d = st("d.pcm", 100, "99999999", "d0"*16, "11"*20)
    assert _claim_key(a) != _claim_key(d)
    # ten sam SHA-1, ale INNY MD5 → różne klucze
    e = st("e.pcm", 100, "aabbccdd", "ff"*16, "11"*20)
    assert _claim_key(a) != _claim_key(e)
    # klucz zawiera wszystkie sumy
    assert "size=100" in _claim_key(a) and "crc=aabbccdd" in _claim_key(a)
    assert "md5=" in _claim_key(a) and "sha1=" in _claim_key(a)


def test_intra_dat_duplicate_is_hardlink(tmp_path: Path):
    """0.6.93 (user: te same dane = hardlink): dwie gry w JEDNYM DAT-cie o
    identycznej treści → jeden plik fizyczny + hardlink (obie nazwy to
    zwykłe pliki z pełną treścią, nie symlinki)."""
    dat_root = tmp_path / "dats"; rom_root = tmp_path / "roms"
    tosort = tmp_path / "ts"; tosort.mkdir()
    shared = b"WSPOLNA-TRESC-DWOCH-GIER" * 40
    _write_dat(dat_root / "S" / "s.dat", "Zestaw S",
               {"Gra One": {"Gra One.rom": shared},
                "Gra Two": {"Gra Two.rom": shared}})
    (tosort / "gra_one.rom").write_bytes(shared)
    (tosort / "gra_two.rom").write_bytes(shared)
    idx = FileIndex(tmp_path / "idx.sqlite3"); idx.scan(tosort)
    entries = DatStore(dat_root, rom_root).discover()
    reports = match_store(entries, idx)
    rb = Rebuilder(idx, tosort=tosort, dry_run=False)
    st = rb.run(reports)

    d = rom_root / "S" / "Zestaw S"
    one = d / "Gra One.rom"; two = d / "Gra Two.rom"
    assert one.is_file() and two.is_file()
    assert not is_link(one) and not is_link(two)     # żadnych symlinków
    assert one.read_bytes() == shared and two.read_bytes() == shared
    assert same_file(one, two)                       # jeden plik, hardlink
    assert st.linked == 1


def test_intra_dat_dedup_phase_hardlinks_copies(tmp_path: Path):
    """0.6.93: faza dedupu zamienia dwie identyczne KOPIE w jednym DAT-cie na
    jeden plik + hardlink (bez symlinków, treść nietknięta)."""
    dat_root = tmp_path / "dats"; rom_root = tmp_path / "roms"
    shared = b"IDENTYCZNA" * 100
    _write_dat(dat_root / "S" / "s.dat", "Zestaw S",
               {"A": {"A.rom": shared}, "B": {"B.rom": shared}})
    # obie już fizycznie na miejscu (dwie kopie)
    d = rom_root / "S" / "Zestaw S"; d.mkdir(parents=True)
    (d / "A.rom").write_bytes(shared)
    (d / "B.rom").write_bytes(shared)
    idx = FileIndex(tmp_path / "idx.sqlite3"); idx.scan(rom_root)
    entries = DatStore(dat_root, rom_root).discover()
    reports = match_store(entries, idx)
    rb = Rebuilder(idx, dry_run=False)
    st = rb.run(reports, dedup_roots=[rom_root])
    assert not is_link(d / "A.rom") and not is_link(d / "B.rom")  # bez symlinków
    assert (d / "A.rom").read_bytes() == shared == (d / "B.rom").read_bytes()
    assert same_file(d / "A.rom", d / "B.rom")
    assert st.deduped == 1


def test_purge_redundant_tosort_archives_any_format(tmp_path: Path):
    """Zbędne ARCHIWUM w ToSort (cała zawartość już w kolekcji) kasowane
    NIEZALEŻNIE od formatu (gra luźna, nie CHD). Śmieci .srm nie blokują;
    archiwum z UNIKALNYM plikiem zostaje; nieznana zawartość (brak członków
    w indeksie) nietykalna."""
    import zipfile
    from chd_buddy.core.rebuilder import Rebuilder
    rom_root = tmp_path / "roms"; tosort = tmp_path / "ts"; tosort.mkdir()
    a = b"SFC-DANE" * 200; b = b"PCM-DANE" * 300; c = b"UNIKAT" * 100
    # target: a i b luźno (już w kolekcji)
    tdir = rom_root / "snes-msu1" / "Gra (MSU1)"; tdir.mkdir(parents=True)
    (tdir / "Gra (MSU1).sfc").write_bytes(a)
    (tdir / "Gra (MSU1)-1.pcm").write_bytes(b)
    # ToSort: ZIP redundantny (a+b + śmieć .srm + pusty .msu) i ZIP z unikatem
    zdup = tosort / "Gra (MSU1).zip"
    with zipfile.ZipFile(zdup, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("Gra (MSU1).sfc", a)
        z.writestr("Gra (MSU1)-1.pcm", b)
        z.writestr("Gra (MSU1).srm", b"SAVE-USERA")   # śmieć spoza DAT
        z.writestr("Gra (MSU1).msu", b"")             # pusty marker
    zuniq = tosort / "Inna (MSU1).zip"
    with zipfile.ZipFile(zuniq, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("Inna (MSU1).sfc", c)              # NIE ma w target
        z.writestr("Inna (MSU1)-1.pcm", b)            # to jest w target
    idx = FileIndex(tmp_path / "idx.sqlite3")
    idx.scan(rom_root)
    idx.scan(tosort, full=True)                       # członkowie z SHA-1

    rb = Rebuilder(idx, dry_run=False)
    rb._purge_redundant_tosort_archives([tosort])
    assert not zdup.exists()          # cała zawartość ROM w target → skasowany
    assert zuniq.exists()             # ma unikat (.sfc) → został
    assert idx.lookup(zdup) is None   # znikł też z indeksu
    assert rb.stats.tosort_deleted == 1


def test_purge_redundant_tosort_archives_dry_run(tmp_path: Path):
    """dry_run: liczy, ale NIE kasuje archiwum."""
    import zipfile
    from chd_buddy.core.rebuilder import Rebuilder
    rom_root = tmp_path / "roms"; tosort = tmp_path / "ts"; tosort.mkdir()
    a = b"X" * 500
    tdir = rom_root / "sys" / "G"; tdir.mkdir(parents=True)
    (tdir / "G.rom").write_bytes(a)
    z = tosort / "G.zip"
    with zipfile.ZipFile(z, "w", zipfile.ZIP_DEFLATED) as zz:
        zz.writestr("G.rom", a)
    idx = FileIndex(tmp_path / "idx.sqlite3"); idx.scan(rom_root); idx.scan(tosort, full=True)
    rb = Rebuilder(idx, dry_run=True)
    rb._purge_redundant_tosort_archives([tosort])
    assert z.exists()                 # dry_run nic nie kasuje
    assert rb.stats.tosort_deleted == 1


def test_repair_normalizes_zip_compression_to_deflate(tmp_path: Path):
    """Zmiana ustawienia „metoda ZIP = deflate" egzekwowana przy naprawie:
    docelowy ZIP z inną kompresją (BZIP2/ZSTD) jest przepakowany na DEFLATE.
    ZIP już-deflate — nietknięty."""
    import zipfile
    from chd_buddy.core.convert import zip_needs_repack
    rom_root = tmp_path / "roms"
    d = rom_root / "n64"; d.mkdir(parents=True)
    a = b"ROM-N64" * 3000
    with zipfile.ZipFile(d / "Gra (USA).zip", "w", zipfile.ZIP_BZIP2) as z:
        z.writestr("Gra (USA).z64", a)          # inna metoda (BZIP2)
    with zipfile.ZipFile(d / "OK (USA).zip", "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("OK (USA).z64", b"X" * 100)  # już deflate
    idx = FileIndex(tmp_path / "idx.sqlite3"); idx.scan(rom_root)

    rb = Rebuilder(idx, dry_run=False, zip_method="deflate")
    rb._normalize_target_zip_compression([d / "Gra (USA).zip",
                                          d / "OK (USA).zip"])
    assert rb.stats.repacked == 1
    assert not zip_needs_repack(d / "Gra (USA).zip", "deflate")   # naprawiony
    assert not zip_needs_repack(d / "OK (USA).zip", "deflate")    # był OK
    with zipfile.ZipFile(d / "Gra (USA).zip") as z:
        assert z.read("Gra (USA).z64") == a                        # treść OK


def test_normalize_skips_incomplete_game_zip(tmp_path: Path):
    """Bezpiecznik: normalizacja/repack NIE rusza zipa gry NIEKOMPLETNEJ
    (np. arcade parent bez własnych ROM-ów). `_complete_zip_canonicals`
    zwraca tylko kanoniczne gier w pełni obecnych."""
    dat_root = tmp_path / "dats"; rom_root = tmp_path / "roms"
    good = b"KOMPLET" * 100
    _write_dat(dat_root / "sys" / "s.dat", "Sys",
               {"Pelna": {"Pelna.rom": good},
                "Braki": {"Braki-a.rom": b"A" * 50, "Braki-b.rom": b"B" * 50}})
    d = rom_root / "sys" / "Sys"; d.mkdir(parents=True)
    # Pelna: kompletna (zip w docelowym); Braki: tylko 1 z 2 plików
    import zipfile
    with zipfile.ZipFile(d / "Pelna.zip", "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("Pelna.rom", good)
    (d / "Braki").mkdir()
    (d / "Braki" / "Braki-a.rom").write_bytes(b"A" * 50)   # brak Braki-b
    idx = FileIndex(tmp_path / "idx.sqlite3"); idx.scan(rom_root)
    entries = DatStore(dat_root, rom_root).discover()
    reports = match_store(entries, idx)
    rb = Rebuilder(idx, dry_run=False, zip_method="deflate")
    canon = rb._complete_zip_canonicals(reports)
    names = {Path(p).name for p in canon}
    assert "Pelna.zip" in names           # kompletna → kwalifikuje się
    assert not any("Braki" in n for n in names)   # niekompletna → pominięta


def test_repair_normalizes_zip_compression_to_zstd_if_available(tmp_path: Path):
    """Symetrycznie: gdy user wybierze „metoda ZIP = zstd", naprawa przepakowuje
    docelowe DEFLATE- y na ZSTD (wszystkie zmiany DAT odzwierciedlane)."""
    import zipfile
    if getattr(zipfile, "ZIP_ZSTANDARD", None) is None:
        pytest.skip("Python bez ZIP_ZSTANDARD (<3.14)")
    from chd_buddy.core.convert import zip_needs_repack
    rom_root = tmp_path / "roms"; d = rom_root / "n64"; d.mkdir(parents=True)
    a = b"ROM" * 5000
    with zipfile.ZipFile(d / "G.zip", "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("G.z64", a)                  # deflate → ma zostać zstd
    idx = FileIndex(tmp_path / "idx.sqlite3"); idx.scan(rom_root)
    rb = Rebuilder(idx, dry_run=False, zip_method="zstd")
    rb._normalize_target_zip_compression([d / "G.zip"])
    assert rb.stats.repacked == 1
    assert not zip_needs_repack(d / "G.zip", "zstd")
    with zipfile.ZipFile(d / "G.zip") as z:
        assert z.infolist()[0].compress_type == zipfile.ZIP_ZSTANDARD
        assert z.read("G.z64") == a


def test_match_cache_same_results_and_faster(world):
    """Cache dopasowania w pamięci daje IDENTYCZNE stany co ścieżka SQL
    (find_sha1/find_crc/find_md5/find_member_*), tylko bez zapytań na grę."""
    idx = world["idx"]
    entries = DatStore(world["dat_root"], world["rom_root"]).discover()
    # bez cache (SQL)
    rep_sql = match_store(entries, idx)
    states_sql = [[(s.rom.name, s.state) for s in r.statuses] for r in rep_sql]
    # z cache w pamięci
    idx.build_match_cache()
    try:
        rep_cache = match_store(entries, idx)
    finally:
        idx.drop_match_cache()
    states_cache = [[(s.rom.name, s.state) for s in r.statuses]
                    for r in rep_cache]
    assert states_cache == states_sql
    assert idx._mcache is None                 # zwolniony


def test_find_md5_matches(tmp_path: Path):
    """find_md5 znajduje plik po MD5 (fallback), z cache i bez."""
    rom = tmp_path / "g.rom"; rom.write_bytes(b"DANE-MD5" * 50)
    idx = FileIndex(tmp_path / "idx.sqlite3"); idx.scan(tmp_path)
    row = idx.lookup(rom)
    md5 = row["md5"]
    assert idx.find_md5(md5) and idx.find_md5(md5)[0]["path"] == str(rom)
    idx.build_match_cache()
    try:
        assert idx.find_md5(md5)[0]["path"] == str(rom)   # z cache to samo
        assert idx.find_md5("0" * 32) == []
    finally:
        idx.drop_match_cache()


def test_merged_superset_archive_repacks_and_keeps_source(tmp_path: Path):
    """ARCHIWUM-NADZBIÓR w ToSort (np. MAME merged: ROM-y gry + cudze) → naprawa
    WYPAKOWUJE tylko ROM-y gry do docelowego ZIP-a i NIE KASUJE źródła
    (zawiera ROM-y innych gier). To był błąd: przeniesienie całości + usunięcie
    źródła „jakby ukończył naprawę"."""
    import zipfile
    from chd_buddy.core.matcher import match_store, RomState
    dat_root = tmp_path / "dats"; rom_root = tmp_path / "roms"
    tosort = tmp_path / "ts"; tosort.mkdir()
    a1 = b"GRA-A-ROM-1" * 100; a2 = b"GRA-A-ROM-2" * 100
    x1 = b"INNA-GRA-ROM" * 100
    _write_dat(dat_root / "sys" / "s.dat", "Sys",
               {"gra_a": {"a1.rom": a1, "a2.rom": a2}})
    # merged: ROM-y gra_a (poprawne nazwy) + CUDZY rom (nadzbiór)
    merged = tosort / "merged.zip"
    with zipfile.ZipFile(merged, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("a1.rom", a1); z.writestr("a2.rom", a2)
        z.writestr("clone/x1.rom", x1)          # plik innej gry → nadzbiór
    idx = FileIndex(tmp_path / "idx.sqlite3"); idx.scan(tosort, full=True)
    entries = DatStore(dat_root, rom_root).discover()

    def rules_fn(e):
        from chd_buddy.core.dirrules import DEFAULT_RULES
        r = dict(DEFAULT_RULES); r["format"] = "zip"; return r
    for e in entries:
        e.store_format = "zip"
    reports = match_store(entries, idx)
    # gra_a rozpoznana jako nadzbiór (via_archive, superset)
    sts = reports[0].statuses
    assert all(s.via_archive and s.archive_superset for s in sts)

    rb = Rebuilder(idx, dry_run=False, log=lambda m: None)
    rb.run(reports, rules=rules_fn)
    dest = entries[0].target_dir / "gra_a.zip"
    assert dest.is_file()
    with zipfile.ZipFile(dest) as z:
        names = set(z.namelist())
        assert names == {"a1.rom", "a2.rom"}     # TYLKO ROM-y gry, bez cudzego
        assert z.read("a1.rom") == a1 and z.read("a2.rom") == a2
    assert merged.is_file()                       # ŹRÓDŁO merged NIE skasowane
    with zipfile.ZipFile(merged) as z:
        assert "clone/x1.rom" in z.namelist()     # cudzy rom nietknięty


def test_incomplete_target_archive_overwritten_from_merged(tmp_path: Path):
    """Cel ma ZŁY/niekompletny ZIP, a kompletne ROM-y są w nadzbiorze (merged)
    w ToSort → naprawa NADPISUJE cel poprawnym zestawem (wypakowanym z merged),
    a źródło merged ZOSTAJE (ma ROM-y innych gier). To był błąd: „plik był już
    na miejscu i program nie mógł go nadpisać"."""
    import zipfile
    from chd_buddy.core.matcher import match_store
    dat_root = tmp_path / "dats"; rom_root = tmp_path / "roms"
    tosort = tmp_path / "ts"; tosort.mkdir()
    a1 = b"GRA-ROM-1" * 100; a2 = b"GRA-ROM-2" * 100; x = b"CUDZY" * 100
    _write_dat(dat_root / "sys" / "s.dat", "Sys",
               {"gra": {"r1.rom": a1, "r2.rom": a2}})
    # CEL: istniejący ZŁY gra.zip (brakuje r2, ma śmieć)
    tdir = rom_root / "sys" / "Sys"; tdir.mkdir(parents=True)
    with zipfile.ZipFile(tdir / "gra.zip", "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("r1.rom", a1)                 # tylko połowa + brak r2
        z.writestr("smiec.rom", b"ZLE")
    # ŹRÓDŁO: merged w ToSort z KOMPLETEM gra + cudzy plik
    with zipfile.ZipFile(tosort / "merged.zip", "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("r1.rom", a1); z.writestr("r2.rom", a2)
        z.writestr("other/x.rom", x)
    idx = FileIndex(tmp_path / "idx.sqlite3"); idx.scan(rom_root); idx.scan(tosort, full=True)
    entries = DatStore(dat_root, rom_root).discover()
    for e in entries:
        e.store_format = "zip"

    def rules_fn(e):
        from chd_buddy.core.dirrules import DEFAULT_RULES
        r = dict(DEFAULT_RULES); r["format"] = "zip"; return r
    reports = match_store(entries, idx)
    Rebuilder(idx, dry_run=False, log=lambda m: None).run(reports, rules=rules_fn)

    with zipfile.ZipFile(tdir / "gra.zip") as z:
        assert set(z.namelist()) == {"r1.rom", "r2.rom"}   # NADPISANY, kompletny
        assert z.read("r2.rom") == a2 and "smiec.rom" not in z.namelist()
    assert (tosort / "merged.zip").is_file()               # źródło merged zostało


def test_clean_keeps_m3u_playlists(tmp_path: Path):
    """Sprzątanie do ToSort NIE rusza playlist .m3u (nie ma ich w DAT, ale są
    potrzebne i program sam je generuje)."""
    dat_root = tmp_path / "dats"; rom_root = tmp_path / "roms"
    tosort = tmp_path / "ts"; tosort.mkdir()
    data = b"GRA-DISC" * 100
    _write_dat(dat_root / "ps" / "p.dat", "Sony - PlayStation",
               {"Gra (Disc 1)": {"Gra (Disc 1).chd": data}})
    d = rom_root / "ps" / "Sony - PlayStation"; d.mkdir(parents=True)
    (d / "Gra (Disc 1).chd").write_bytes(data)      # gra na miejscu (HAVE)
    m3u = d / "Gra.m3u"; m3u.write_text("Gra (Disc 1).chd\n", encoding="utf-8")
    idx = FileIndex(tmp_path / "idx.sqlite3"); idx.scan(rom_root)
    entries = DatStore(dat_root, rom_root).discover()
    reports = match_store(entries, idx)
    rb = Rebuilder(idx, tosort=tosort, dry_run=False, log=lambda m: None)
    rb.run(reports, clean=True)
    assert m3u.is_file()                            # playlista ZOSTAŁA
    assert not (tosort / "Sony - PlayStation" / "Gra.m3u").exists()


def test_parser_reads_mame_clone_merge():
    """Parser jest świadomy MAME: czyta cloneof/romof gry oraz merge ROM-a."""
    import tempfile
    from chd_buddy.core.datfile import parse_dat
    xml = ('<?xml version="1.0"?><datafile>'
           '<machine name="darkseal1" cloneof="darkseal" romof="darkseal">'
           '<rom name="fz_04-4.j12" size="131072" crc="a1a985a9"/>'
           '<rom name="fz_00-2.h12" merge="ga_00.h12" size="131072" crc="fbf3ac63"/>'
           '</machine></datafile>')
    with tempfile.NamedTemporaryFile("w", suffix=".dat", delete=False,
                                     encoding="utf-8") as f:
        f.write(xml); p = f.name
    games = list(parse_dat(Path(p)))
    os.unlink(p)
    assert len(games) == 1
    g = games[0]
    assert g.cloneof == "darkseal" and g.romof == "darkseal"
    merges = {r.name: r.merge for r in g.roms}
    assert merges["fz_00-2.h12"] == "ga_00.h12"      # współdzielony z parentem
    assert merges["fz_04-4.j12"] == ""               # własny ROM klonu


def test_dedup_never_deletes_file_moved_to_tosort_this_run(tmp_path: Path):
    """UTRATA DANYCH (arcade klony): clean przeniósł plik roms→ToSort, a dedup
    skasował go jako „już na miejscu" — choć to była jego JEDYNA kopia. Guard:
    plik przeniesiony do ToSort w TYM przebiegu NIE jest kasowany przez dedup."""
    roms = tmp_path / "roms"; roms.mkdir()
    ts = tmp_path / "ts"; (ts / "sys").mkdir(parents=True)
    data = b"KLON-ARCADE" * 100
    canon = roms / "game.zip"; canon.write_bytes(data)   # „kanoniczny" (claim)
    moved = ts / "sys" / "klon.zip"; moved.write_bytes(data)  # ta sama treść
    idx = FileIndex(tmp_path / "idx.sqlite3"); idx.scan(roms); idx.scan(ts)

    rb = Rebuilder(idx, dry_run=False, log=lambda m: None)
    rb._claims["k"] = canon
    rb._moved_to_tosort.add(os.path.normcase(str(moved)))   # clean go przeniósł
    rb._dedup_confirmed([ts], delete_roots=[ts])
    assert moved.is_file()                                  # NIE skasowany

    # KONTROLA: bez oznaczenia „moved this run" — zwykła kopia w ToSort jest
    # kasowana (kanoniczny fizycznie istnieje, więc to bezpieczne)
    rb2 = Rebuilder(idx, dry_run=False, log=lambda m: None)
    rb2._claims["k"] = canon
    rb2._dedup_confirmed([ts], delete_roots=[ts])
    assert not moved.exists()                               # skasowany (dup)


def test_dedup_skips_when_canonical_file_missing(tmp_path: Path):
    """Guard: gdy plik kanoniczny NIE istnieje fizycznie (ghost w indeksie),
    dedup NIE kasuje kopii z ToSort (mogłaby to być jedyna kopia)."""
    roms = tmp_path / "roms"; roms.mkdir()
    ts = tmp_path / "ts"; (ts / "sys").mkdir(parents=True)
    data = b"TRESC" * 100
    canon = roms / "game.zip"; canon.write_bytes(data)
    dup = ts / "sys" / "kopia.zip"; dup.write_bytes(data)
    idx = FileIndex(tmp_path / "idx.sqlite3"); idx.scan(roms); idx.scan(ts)
    canon.unlink()                                          # ghost: plik zniknął
    rb = Rebuilder(idx, dry_run=False, log=lambda m: None)
    rb._claims["k"] = canon
    rb._dedup_confirmed([ts], delete_roots=[ts])
    assert dup.is_file()                                    # NIE skasowany



def test_restore_from_mega_zip_of_renamed_files(tmp_path: Path):
    """Scenariusz usera: jeden ZIP z plikami RÓŻNYCH systemów pod LOSOWYMI
    nazwami → program identyfikuje po TREŚCI i rozkłada każdy do właściwego
    DAT-a z POPRAWNĄ nazwą. Treść nieznana → ToSort."""
    import zipfile
    from chd_buddy.core.matcher import match_store
    dat_root = tmp_path / "dats"; rom_root = tmp_path / "roms"
    tosort = tmp_path / "ts"; tosort.mkdir()
    mario = b"SUPER-MARIO-NES" * 40
    zelda = b"ZELDA-SNES-DANE" * 40
    junk = b"NIEZNANE-NIGDZIE" * 40
    _write_dat(dat_root / "nes" / "n.dat", "Nintendo - NES",
               {"Super Mario Bros (USA)": {"Super Mario Bros (USA).nes": mario}})
    _write_dat(dat_root / "snes" / "s.dat", "Nintendo - SNES",
               {"Zelda (USA)": {"Zelda (USA).sfc": zelda}})
    # jeden ZIP w ToSort: pliki obu systemów pod LOSOWYMI nazwami + śmieć
    mega = tosort / "mega_losowe.zip"
    with zipfile.ZipFile(mega, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("aaa111.xyz", mario)     # to jest Mario (NES)
        z.writestr("bbb222.qqq", zelda)     # to jest Zelda (SNES)
        z.writestr("smiec.dat", junk)       # nieznane
    idx = FileIndex(tmp_path / "idx.sqlite3"); idx.scan(tosort, full=True)
    entries = DatStore(dat_root, rom_root).discover()
    reports = match_store(entries, idx)
    rb = Rebuilder(idx, tosort=tosort, dry_run=False, log=lambda m: None)
    rb.run(reports, clean=True)

    nes = rom_root / "nes" / "Nintendo - NES" / "Super Mario Bros (USA).nes"
    snes = rom_root / "snes" / "Nintendo - SNES" / "Zelda (USA).sfc"
    assert nes.is_file() and nes.read_bytes() == mario   # NES: poprawna nazwa+miejsce
    assert snes.is_file() and snes.read_bytes() == zelda  # SNES: j.w.
    assert mega.is_file()                                 # źródło (nadzbiór) zostaje


def test_single_file_game_in_subfolder_flattened_not_swept_to_tosort(tmp_path):
    """Gra JEDNOPLIKOWA w podfolderze <gra>/<gra>.ext (układ z paczek RomVault)
    → naprawa przenosi ją PŁASKO (zmiana nazwy) i kasuje pusty folder; NIGDY do
    ToSort (regresja 0.6.18: 610 RVZ GameCube + 1266 Wii zmiecione do ToSort)."""
    dat_root = tmp_path / "dats"
    rom_root = tmp_path / "roms"
    tosort = tmp_path / "tosort"
    data = b"SINGLE-FILE-GAME" * 100
    _write_dat(dat_root / "GC" / "gc.dat", "Konsola",
               {"Gierka (USA)": {"Gierka (USA).iso": data}})
    entries = DatStore(dat_root, rom_root).discover()
    tdir = entries[0].target_dir                     # naming=dat → roms/GC/Konsola
    game_dir = tdir / "Gierka (USA)"
    game_dir.mkdir(parents=True)
    f = game_dir / "Gierka (USA).iso"
    f.write_bytes(data)
    idx = FileIndex(tmp_path / "idx.sqlite3")
    idx.scan(rom_root)

    reports = match_store(entries, idx)
    sts = [s for rep in reports for s in rep.statuses]
    assert [s.state for s in sts] == [RomState.WRONG_NAME]

    rb = Rebuilder(idx, tosort=tosort, dry_run=False)
    rb.run(reports, clean=True)

    flat = tdir / "Gierka (USA).iso"
    assert flat.read_bytes() == data, "gra nie trafiła płasko do katalogu DAT-u"
    assert not game_dir.exists(), "pusty podfolder gry został"
    assert not any(tosort.rglob("*.iso")), "REGRESJA: poprawny plik trafił do ToSort"
    assert rb.stats.renamed == 1
    # indeks zna NOWĄ ścieżkę (bez ponownego liczenia sum), starej nie ma
    assert idx.lookup(flat) is not None and idx.lookup(f) is None
    # kolejne dopasowanie: HAVE, nic do roboty
    reports2 = match_store(entries, idx)
    assert [s.state for r in reports2 for s in r.statuses] == [RomState.HAVE]


def test_per_dir_defer_global_then_finalize_dedups(tmp_path: Path):
    """Naprawa „katalog po katalogu": rb.run(defer_global=True) per DAT NIE robi
    cross-platformowego dedupu (dziecko zostaje FIZYCZNE), dopiero końcowe
    rb.finalize_global — po domknięciu WSZYSTKICH katalogów — zamienia kopię
    dziecka(1G1R) na symlink do rodzica. Odwzorowanie nowego przebiegu naprawy
    (dedup możliwy dopiero gdy rodzic zrobiony; pełny rodzic dedupu nie chce)."""
    import json
    from chd_buddy.core.dirrules import DirRules
    if not _can_symlink(tmp_path):
        pytest.skip("brak uprawnień do symlinków")
    dat_root = tmp_path / "dats"; rom_root = tmp_path / "roms"
    same = b"IDENTYCZNY-DUMP" * 100
    _write_dat(dat_root / "ROMS" / "sms.dat",
               "Sega - Master System - Mark III",
               {"Super Boy III (Korea) (En) (Unl)": {"Super Boy III.sms": same}})
    _write_dat(dat_root / "1G1R" / "sms1g1r.dat",
               "Sega - Master System - Mark III (1G1R)",
               {"Super Boy III (Korea) (En) (Unl)": {"Super Boy III.sms": same}})
    (dat_root / "_reguly.json").write_text(json.dumps({
        "ROMS": {"parent_priority": True, "format": "keep"},
        "1G1R": {"format": "keep"},
    }), encoding="utf-8")
    src = tmp_path / "zrzuty"; src.mkdir()
    (src / "d1.bin").write_bytes(same)
    (src / "d2.bin").write_bytes(same)
    idx = FileIndex(tmp_path / "idx.sqlite3"); idx.scan(src)
    entries = DatStore(dat_root, rom_root).discover()
    rules = DirRules(dat_root)
    reports = match_store(entries, idx)

    rb = Rebuilder(idx, tosort=tmp_path / "tosort", dry_run=False)
    done = []
    for rep in reports:                      # per KATALOG, dedup ODROCZONY
        rb.run([rep], rules=lambda e: rules.for_entry(e),
               dedup_roots=[rom_root], defer_global=True)
        done.append(rep)

    parent = (rom_root / "ROMS" / "Sega - Master System - Mark III"
              / "Super Boy III.sms")
    child = (rom_root / "1G1R" / "Sega - Master System - Mark III (1G1R)"
             / "Super Boy III.sms")
    from chd_buddy.core.linker import same_file
    # PO fazie per-katalog: OBIE fizyczne — brak jeszcze dedupu (odroczony)
    assert parent.is_file() and not is_link(parent)
    assert child.is_file() and not is_link(child) and not same_file(child, parent), \
        "dziecko zdedupowane w fazie per-katalog — dedup miał być odroczony"

    rb.finalize_global(done, dedup_roots=[rom_root],
                       rules=lambda e: rules.for_entry(e))
    # DOPIERO teraz: rodzic fizyczny, dziecko → hardlink lub symlink do rodzica
    assert parent.is_file() and not is_link(parent)
    assert is_link(child) or same_file(child, parent), \
        "finalize_global nie zlinkowało dziecka do rodzica"
    assert rb.stats.errors == 0


def test_rebuild_zip_resolves_member_by_crc_when_index_stale(tmp_path: Path):
    """MAME merged/parent: indeks ma nazwę członka, której NIE ma w pliku
    (`no item named X`). `_rebuild_zip` musi dobrać dane z RZECZYWISTEGO
    archiwum po CRC+rozmiar i zbudować ZIP z poprawną nazwą — zamiast paść
    (przez co repack wracał co przebieg)."""
    import zlib
    import zipfile
    from types import SimpleNamespace

    payload = b"ROM-DANE-123" * 40
    crc = f"{zlib.crc32(payload) & 0xFFFFFFFF:08x}"
    sha1 = hashlib.sha1(payload).hexdigest()
    src = tmp_path / "mario.zip"
    with zipfile.ZipFile(src, "w", zipfile.ZIP_STORED) as z:
        z.writestr("tma1-c-7f_e-1.7f", payload)      # RZECZYWISTA nazwa w pliku

    class _StaleIdx:
        def member_name_in(self, archive, sha1_, crc_, size_):
            return "tma1-c-7f_g.7f"                   # nazwa, KTÓREJ NIE MA
        def reindex_archive(self, path, full=False, **k):
            pass

    rb = Rebuilder(_StaleIdx(), tosort=tmp_path / "ts", dry_run=False,
                   zip_level=6)
    rom = SimpleNamespace(name="tma1-c-7f_e-1.7f", sha1=sha1, crc=crc,
                          size=len(payload))
    dest = tmp_path / "mariog.zip"
    ok = rb._rebuild_zip(str(src), src, dest, [rom])
    assert ok, "repack padł mimo obecnego ROM-u (dobór po CRC nie zadziałał)"
    with zipfile.ZipFile(dest) as z:
        assert z.namelist() == ["tma1-c-7f_e-1.7f"]
        assert hashlib.sha1(z.read("tma1-c-7f_e-1.7f")).hexdigest() == sha1


def test_rebuild_zip_fails_when_rom_truly_absent(tmp_path: Path):
    """Gdy ROM-u NAPRAWDĘ nie ma (ani nazwy, ani sumy) — repack pada (poprawnie),
    nie fabrykuje pliku."""
    import zipfile
    from types import SimpleNamespace

    src = tmp_path / "mario.zip"
    with zipfile.ZipFile(src, "w", zipfile.ZIP_STORED) as z:
        z.writestr("inny.bin", b"co innego")

    class _Idx:
        def member_name_in(self, *a):
            return "ghost.7f"
        def reindex_archive(self, *a, **k):
            pass

    rb = Rebuilder(_Idx(), tosort=tmp_path / "ts", dry_run=False, zip_level=6)
    rom = SimpleNamespace(name="brak.7f", sha1="0" * 40, crc="deadbeef", size=999)
    dest = tmp_path / "mariog.zip"
    assert rb._rebuild_zip(str(src), src, dest, [rom]) is False
    assert not dest.exists()


def test_stray_dirs_finds_only_orphan_siblings(tmp_path: Path):
    """dirrules.stray_dirs zwraca rodzeństwo zarządzanych platform, które nie jest
    targetem/kandydatem/przodkiem żadnego DAT-u (np. stary output `commodore64`
    gdy DAT C64 celuje w `c64`). Chroni target, ES/Redump-kandydatów i tier."""
    from chd_buddy.core.datstore import DatEntry
    from chd_buddy.core.dirrules import DirRules, stray_dirs

    roms = tmp_path / "coll"
    tier = roms / "ROMS"
    (tier / "c64").mkdir(parents=True)          # target DAT-u Commodore 64
    (tier / "commodore64").mkdir()              # STARY output — sierota
    (tier / "commodore64" / "Boulder Dash (E).zip").write_bytes(b"g")
    (tier / "MAME").mkdir()                     # brak DAT — sierota
    (tier / "MAME" / "sf2.zip").write_bytes(b"r")

    e = DatEntry(dat_path=tmp_path / "c64.dat", name="Commodore - Commodore 64",
                 target_dir=tier / "c64")
    rules = DirRules(tmp_path / "dats_nonexist")   # brak reguł → domyślne
    got = {os.path.normcase(p) for p in stray_dirs([e], rules, roms)}
    assert os.path.normcase(str(tier / "commodore64")) in got
    assert os.path.normcase(str(tier / "MAME")) in got
    assert os.path.normcase(str(tier / "c64")) not in got      # target chroniony
    assert os.path.normcase(str(tier)) not in got              # tier chroniony


def test_sweep_orphans_moves_only_unmatched_files(tmp_path: Path):
    """Sweep przenosi do ToSort TYLKO pliki niepasujące do żadnego DAT-u; plik
    będący źródłem dopasowanej gry (`_placed_sources`) jest POMIJANY (placement
    zmigruje go do targetu). Zachowuje względną ścieżkę od rom_root."""
    roms = tmp_path / "coll"
    stray = roms / "ROMS" / "commodore64"
    stray.mkdir(parents=True)
    matched = stray / "Boulder Dash (E).zip"     # należy do DAT-u (placed source)
    matched.write_bytes(b"matched")
    junk = stray / "losowy-plik.bin"             # brak DAT
    junk.write_bytes(b"junk")

    idx = FileIndex(tmp_path / "idx.sqlite3")
    tosort = tmp_path / "tosort"
    rb = Rebuilder(idx, tosort=tosort, dry_run=False)
    # placement „dopasował" matched (jego źródło zmigruje do targetu):
    rb._placed_sources.add(os.path.normcase(os.path.abspath(str(matched))))
    moved = rb.sweep_orphans([stray], [roms])
    idx.close()

    assert moved == 1
    assert matched.is_file()                     # POMINIĘTY — nie do ToSort
    assert not junk.exists()                      # niepasujący → ToSort
    assert (tosort / "nieznane" / "ROMS" / "commodore64" / "losowy-plik.bin").is_file()  # 0.7.02


def test_sweep_orphans_dry_run_changes_nothing(tmp_path: Path):
    roms = tmp_path / "coll"
    stray = roms / "ROMS" / "MAME"
    stray.mkdir(parents=True)
    (stray / "x.zip").write_bytes(b"z")
    idx = FileIndex(tmp_path / "idx.sqlite3")
    rb = Rebuilder(idx, tosort=tmp_path / "tosort", dry_run=True)
    moved = rb.sweep_orphans([stray], [roms])
    idx.close()
    assert moved == 1                # policzone
    assert (stray / "x.zip").exists()   # ale NIC nie przeniesione (dry-run)


def test_clean_skips_sources_pending_purge(tmp_path):
    """Źródła gry skonwertowanej prosto ze źródła (np. luźne .pcm MSU-1 po
    spakowaniu do <gra>.zip) są zaplanowane do SKASOWANIA — sprzątanie NIE może
    ich przenieść do ToSort (duplikaty GB w ToSort). Inne nieznane pliki dalej
    idą do ToSort."""
    from chd_buddy.core.fileindex import FileIndex
    from chd_buddy.core.rebuilder import Rebuilder
    tdir = tmp_path / "roms" / "SNESMSU1"
    gdir = tdir / "Gra (MSU1)"
    gdir.mkdir(parents=True)
    src = gdir / "Gra_(MSU1)-1.pcm"; src.write_bytes(b"PCM")
    junk = gdir / "manifest.bml"; junk.write_bytes(b"BML")
    tosort = tmp_path / "tosort"; tosort.mkdir()
    idx = FileIndex(tmp_path / "idx.sqlite3")
    idx.scan(tmp_path / "roms")
    rb = Rebuilder(idx, tosort=tosort, dry_run=False, log=lambda m: None)
    rb.add_pending_purge([src])
    rb._clean_dir(tdir)
    assert src.is_file()                                   # czeka na kasowanie
    assert not junk.exists()                               # nieznany → ToSort
    assert any(p.name == "manifest.bml" for p in tosort.rglob("*"))


def test_archive_empty_marker_have_without_member_scan_blowup(tmp_path: Path):
    """Pusty znacznik (size=0, SHA-1 pustego pliku — jak w DSi) w <gra>.zip:
    gra kompletna = HAVE. Członków pytamy WYŁĄCZNIE archiwum-kandydata (ma
    wszystkie niepuste ROM-y) — NIE każde archiwum z jakimkolwiek pustym wpisem
    (regresja: DSi ~5 min dopasowania przez milion zapytań members_of)."""
    import zipfile
    from chd_buddy.core.matcher import match_game
    dat_root = tmp_path / "dats"; rom_root = tmp_path / "roms"
    sfc = b"SNES-ROM-DANE" * 100
    empty_sha1 = "da39a3ee5e6b4b0d3255bfef95601890afd80709"
    dat_root.mkdir(parents=True)
    (dat_root / "msu.dat").write_text(
        '<?xml version="1.0"?><datafile><header><name>msu</name></header>'
        '<game name="gra (msu1)">'
        f'<rom name="gra (msu1).sfc" {_rom_attrs(sfc)}/>'
        f'<rom name="gra (msu1).msu" size="0" crc="00000000" sha1="{empty_sha1}"/>'
        '</game></datafile>', encoding="utf-8")
    tdir = rom_root / "msu"; tdir.mkdir(parents=True)
    with zipfile.ZipFile(tdir / "gra (msu1).zip", "w") as z:
        z.writestr("gra (msu1).sfc", sfc)
        z.writestr("gra (msu1).msu", b"")
    # obce archiwa z PUSTYM wpisem (dawniej łapane po SHA-1 pustego pliku)
    other = rom_root / "inne"; other.mkdir()
    for n in range(5):
        with zipfile.ZipFile(other / f"obce{n}.zip", "w") as z:
            z.writestr(f"obce{n}.bin", f"X{n}".encode() * 50)
            z.writestr(f"obce{n}.msu", b"")
    idx = FileIndex(tmp_path / "idx.sqlite3"); idx.scan(rom_root, full=True)
    e = DatStore(dat_root, rom_root).discover()[0]
    e.store_format = "zip"
    asked: list = []
    orig = idx.members_of
    idx.members_of = lambda a: (asked.append(str(a)), orig(a))[1]
    sts = match_game(e, e.games[0], idx, {})
    assert all(s.state == RomState.HAVE for s in sts)
    assert asked and all("obce" not in a for a in asked)   # tylko kandydat


def test_parent_chd_skipped_as_converted_still_claimed_child_links(tmp_path):
    r"""Gra rodzica już na CHD, zgłoszona przez konwersję jako obsłużona
    (converted_games) — placement ją pomija, ale plik NADAL należy do rodzica.
    Dziecko ma dostać LINK, a NIE przenieść CHD z katalogu rodzica (podgląd
    PS2: 1090 x „PRZENIEŚ ROMS\ps2\… -> No-intro\…" wbrew hierarchii)."""
    from chd_buddy.core.datfile import DatGame, DatRom
    from chd_buddy.core.datstore import DatEntry
    from chd_buddy.core.matcher import DatReport, RomStatus
    from chd_buddy.core.rebuilder import Rebuilder
    rom = DatRom(name="Gra (USA).iso", size=10, sha1="a" * 40)
    game = DatGame(name="Gra (USA)", roms=[rom])
    pdir = tmp_path / "ROMS" / "ps2"; pdir.mkdir(parents=True)
    cdir = tmp_path / "No-intro" / "ps2"; cdir.mkdir(parents=True)
    chd = pdir / "Gra (USA).chd"; chd.write_bytes(b"CHD")
    idx = FileIndex(tmp_path / "idx.sqlite3"); idx.scan(tmp_path / "ROMS")
    pe = DatEntry(dat_path=tmp_path / "p.dat",
                  name="Sony - PlayStation 2 - Datfile", target_dir=pdir)
    ce = DatEntry(dat_path=tmp_path / "c.dat",
                  name="Sony - PlayStation 2 (No-intro)", target_dir=cdir)
    pe.games = ce.games = [game]
    pe.store_format = ce.store_format = "chd"
    prep = DatReport(pe); crep = DatReport(ce)
    prep.statuses.append(RomStatus(pe, game.name, rom, RomState.HAVE_CHD,
                                   source_path=str(chd), via_chd=True,
                                   canonical_override=str(chd)))
    crep.statuses.append(RomStatus(ce, game.name, rom, RomState.ELSEWHERE,
                                   source_path=str(chd), via_chd=True,
                                   canonical_override=str(cdir / chd.name)))
    logs: list = []
    rb = Rebuilder(idx, tosort=None, dry_run=True, log=logs.append)
    rb.run([prep], converted_games={f"{id(pe)}::{game.name}"})
    rb.run([crep])
    assert not any(m.startswith("PRZENIEŚ") for m in logs), logs
    assert any(m.startswith("LINK") for m in logs), logs


def _ps2_parent_child(tmp_path, where: str):
    from chd_buddy.core.datfile import DatGame, DatRom
    from chd_buddy.core.datstore import DatEntry
    from chd_buddy.core.matcher import DatReport, RomStatus
    rom = DatRom(name="Gra (USA).iso", size=10, sha1="a" * 40)
    game = DatGame(name="Gra (USA)", roms=[rom])
    pdir = tmp_path / "ROMS" / "ps2"; pdir.mkdir(parents=True)
    cdir = tmp_path / "No-intro" / "ps2"; cdir.mkdir(parents=True)
    src_dir = pdir if where == "parent" else cdir
    chd = src_dir / "Gra (USA).chd"; chd.write_bytes(b"CHD")
    idx = FileIndex(tmp_path / "idx.sqlite3"); idx.scan(tmp_path)
    pe = DatEntry(dat_path=tmp_path / "p.dat",
                  name="Sony - PlayStation 2 - Datfile", target_dir=pdir)
    ce = DatEntry(dat_path=tmp_path / "c.dat",
                  name="Sony - PlayStation 2 (Retool)", target_dir=cdir)
    pe.games = ce.games = [game]
    pe.store_format = ce.store_format = "chd"
    owner = ce if where == "parent" else pe          # DAT, który tego pliku SZUKA
    rep = DatReport(owner)
    rep.statuses.append(RomStatus(
        owner, game.name, rom, RomState.ELSEWHERE, source_path=str(chd),
        via_chd=True, canonical_override=str(owner.target_dir / chd.name)))
    return idx, pe, ce, rep


def test_file_in_parent_dir_child_links_without_any_claim(tmp_path):
    """Dedup wg hierarchii: CHD leży w katalogu rodzica (DAT wyżej w
    hierarchii tej platformy) — dziecko LINKUJE, nawet gdy rodzic w tym
    przebiegu w ogóle nie był przetwarzany (brak rezerwacji)."""
    from chd_buddy.core.rebuilder import Rebuilder
    idx, pe, ce, rep = _ps2_parent_child(tmp_path, "parent")
    logs: list = []
    rb = Rebuilder(idx, tosort=None, dry_run=True, log=logs.append)
    rb.set_hierarchy([pe, ce])
    rb.run([rep])
    assert not any(m.startswith("PRZENIEŚ") for m in logs), logs
    assert any(m.startswith("LINK") for m in logs), logs


def test_file_in_child_dir_parent_may_take_it(tmp_path):
    """Kierunek odwrotny bez zmian: plik w katalogu dziecka, rodzic go szuka
    → rodzic go PRZENOSI do siebie (fizyczny u rodzica)."""
    from chd_buddy.core.rebuilder import Rebuilder
    idx, pe, ce, rep = _ps2_parent_child(tmp_path, "child")
    logs: list = []
    rb = Rebuilder(idx, tosort=None, dry_run=True, log=logs.append)
    rb.set_hierarchy([pe, ce])
    rb.run([rep])
    assert not any(m.startswith("LINK") for m in logs), logs
    assert any(m.startswith("PRZENIEŚ") for m in logs), logs


def _subfolder_single_setup(tmp_path):
    dat_root = tmp_path / "dats"; rom_root = tmp_path / "roms"
    tosort = tmp_path / "tosort"
    data = b"SINGLE-FILE-GAME" * 100
    _write_dat(dat_root / "GC" / "gc.dat", "Konsola",
               {"Gierka (USA)": {"Gierka (USA).rvz": data}})
    entries = DatStore(dat_root, rom_root).discover()
    tdir = entries[0].target_dir
    f = tdir / "Gierka (USA)" / "Gierka (USA).rvz"
    f.parent.mkdir(parents=True); f.write_bytes(data)
    idx = FileIndex(tmp_path / "idx.sqlite3"); idx.scan(rom_root)
    return entries, idx, tosort, f, data


def test_flatten_preview_does_not_sweep_source_to_tosort(tmp_path):
    """PODGLĄD spłaszczania: plik ma być pokazany RAZ (NAZWA), a nie dodatkowo
    jako TOSORT spod starej ścieżki (w podglądzie plik się nie przenosi)."""
    entries, idx, tosort, f, _ = _subfolder_single_setup(tmp_path)
    logs = []
    rb = Rebuilder(idx, tosort=tosort, dry_run=True, log=logs.append)
    rb.run(match_store(entries, idx), clean=True)
    assert sum(m.startswith("NAZWA") for m in logs) == 1
    assert not [m for m in logs if "TOSORT" in m or "NIEZNANY" in m], logs
    assert f.exists()


def test_flatten_failed_move_keeps_file_in_collection(tmp_path, monkeypatch):
    """Nieudane przeniesienie (błąd sieci/zajęty plik) → plik ZOSTAJE pod starą
    ścieżką; sprzątanie NIE może zmieść poprawnej gry do ToSort."""
    import chd_buddy.core.fileops as fo
    entries, idx, tosort, f, data = _subfolder_single_setup(tmp_path)

    real_move = fo.move_with_progress

    def fail(src, dst, *a, **k):            # pada TYLKO spłaszczenie; do ToSort działa
        if tosort not in Path(dst).parents:
            raise OSError(59, "nieoczekiwany błąd sieci")
        return real_move(src, dst, *a, **k)
    monkeypatch.setattr(fo, "move_with_progress", fail)
    import chd_buddy.core.rebuilder as rbm
    monkeypatch.setattr(rbm, "_retry_locked", lambda fn, *a, **k: fn())
    rb = Rebuilder(idx, tosort=tosort, dry_run=False, log=lambda m: None)
    rb.run(match_store(entries, idx), clean=True)
    assert f.read_bytes() == data
    assert not tosort.exists() or not any(tosort.rglob("*.rvz"))


def test_flatten_parent_child_links_to_new_flat_path(tmp_path):
    """Rodzic (ROMS) ma grę jednoplikową w podfolderze, dziecko (No-intro) tę
    samą treść. Naprawa: rodzic SPŁASZCZA plik, a dziecko linkuje do NOWEJ,
    płaskiej ścieżki — nie do starej z podfolderu (której już nie ma; link by
    się nie utworzył i dziecko zostałoby puste do następnej naprawy)."""
    from chd_buddy.core import folder_order as fo
    from chd_buddy.core.dirrules import DirRules
    dat = tmp_path / "dats"; rom = tmp_path / "roms"
    data = b"NKIT-RVZ-GC" * 300
    for tier in ("ROMS", "No-intro"):
        _write_dat(dat / tier / "gc.dat", "Nintendo - GameCube",
                   {"Gra (USA)": {"Gra (USA).rvz": data}})
    fo.save_order(dat, {"": ["ROMS", "No-intro"]})
    rules = DirRules(dat)
    entries = DatStore(dat, rom, use_cache=False).discover()
    from chd_buddy.core.dirrules import apply_rule_targets
    apply_rule_targets(entries, rules, rom)
    parent = next(e for e in entries if "ROMS" in str(e.target_dir))
    old = parent.target_dir / "Gra (USA)" / "Gra (USA).rvz"
    old.parent.mkdir(parents=True); old.write_bytes(data)
    idx = FileIndex(tmp_path / "idx.sqlite3"); idx.scan(rom)
    logs = []
    rb = Rebuilder(idx, tosort=tmp_path / "tosort", dry_run=False, log=logs.append)
    rb.set_hierarchy(entries, rules)
    st = rb.run(match_store(entries, idx), rules=lambda e: rules.for_entry(e),
                dedup_roots=[rom])
    flat = parent.target_dir / "Gra (USA).rvz"
    child = next(e for e in entries if e is not parent).target_dir / "Gra (USA).rvz"
    assert flat.read_bytes() == data and not old.parent.exists()
    assert child.exists() and same_file(flat, child), logs
    assert st.errors == 0 and st.copied == 0, logs


def test_empty_rom_with_empty_sums_never_matches_other_empty_file(tmp_path):
    """TeknoParrot „Missing in Action" (0 B, sumy PUSTEGO pliku) dopasowywał
    przerwany 0 B zip z ToSort („przenieś Splinter Cell (Disc 2).zip"). Pusty
    znacznik: jest albo „do utworzenia", nigdy „gdzie indziej"."""
    from chd_buddy.core.datfile import DatRom
    from chd_buddy.core.datstore import DatEntry
    from chd_buddy.core.matcher import RomState, match_rom
    ts = tmp_path / "ToSort"; ts.mkdir()
    (ts / "Splinter Cell (Disc 2).zip").write_bytes(b"")          # przerwane
    (ts / "bios.bin").write_bytes(b"BIOS" * 8)
    with FileIndex(tmp_path / "idx.sqlite3") as idx:
        idx.scan(ts, full=True)
        e = DatEntry(dat_path=tmp_path / "tp.dat", name="TeknoParrot",
                     target_dir=tmp_path / "tp")
        mia = DatRom("Missing in Action", size=0, crc="00000000",
                     md5="d41d8cd98f00b204e9800998ecf8427e",
                     sha1="da39a3ee5e6b4b0d3255bfef95601890afd80709")
        s = match_rom(e, "Shining Force", mia, idx)
        assert s.state == RomState.CREATABLE and not s.source_path
        # rozmiar 0 w DAT-cie, ale PRAWDZIWE sumy (BIOS „System") → po treści
        from chd_buddy.core.fileindex import hash_file
        crc, md5, sha1 = hash_file(ts / "bios.bin")
        s = match_rom(e, "bios", DatRom("bios.bin", size=0, crc=crc, sha1=sha1), idx)
        assert s.state == RomState.ELSEWHERE


def test_dedup_phase_skips_mutable_files(tmp_path: Path):
    """0.6.93: faza kopie→linki nie łączy gamelist.xml z jego kopią zapasową
    (dir2dat RetroBata obejmuje cały folder) — obie zostają osobnymi plikami."""
    dat_root = tmp_path / "dats"; rom_root = tmp_path / "roms"
    data = b"<gameList/>" * 30
    _write_dat(dat_root / "S" / "s.dat", "Zestaw S",
               {"gamelist": {"gamelist.xml": data},
                "gamelist.xml": {"gamelist.xml.backup1": data}})
    d = rom_root / "S" / "Zestaw S"; d.mkdir(parents=True)
    (d / "gamelist.xml").write_bytes(data)
    (d / "gamelist.xml.backup1").write_bytes(data)
    idx = FileIndex(tmp_path / "idx.sqlite3"); idx.scan(rom_root)
    entries = DatStore(dat_root, rom_root).discover()
    reports = match_store(entries, idx)
    rb = Rebuilder(idx, dry_run=False)
    st = rb.run(reports, dedup_roots=[rom_root])
    assert not same_file(d / "gamelist.xml", d / "gamelist.xml.backup1")
    assert st.deduped == 0 and st.linked == 0
