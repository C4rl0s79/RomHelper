"""Testy cache parsowania DAT-ów i cache stanu raportu."""
from __future__ import annotations

import hashlib
import zlib
from pathlib import Path

from chd_buddy.core.datcache import (
    DatParseCache,
    load_report_states,
    save_report_states,
)
from chd_buddy.core.datstore import DatStore
from chd_buddy.core.fileindex import FileIndex
from chd_buddy.core.matcher import RomState, match_reports, match_store


def _rom_attrs(content: bytes) -> str:
    return (f'size="{len(content)}" crc="{zlib.crc32(content) & 0xFFFFFFFF:08x}" '
            f'sha1="{hashlib.sha1(content).hexdigest()}"')


def _write_dat(path: Path, name: str, games: dict) -> None:
    parts = ['<?xml version="1.0"?><datafile>',
             f"<header><name>{name}</name></header>"]
    for game, roms in games.items():
        parts.append(f'<game name="{game}">')
        for rn, content in roms.items():
            parts.append(f'<rom name="{rn}" {_rom_attrs(content)}/>')
        parts.append("</game>")
    parts.append("</datafile>")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(parts), encoding="utf-8")


def test_discover_skips_corrupt_dat(tmp_path: Path):
    """Uszkodzony/pusty/nie-DAT plik NIE wywala skanu — jest pomijany, a dobre
    DAT-y wczytują się normalnie (regresja: ParseError 'line 1, column 0')."""
    dat_root = tmp_path / "dats"; rom_root = tmp_path / "roms"
    _write_dat(dat_root / "good.dat", "System Dobry",
               {"Gra": {"g.iso": b"x" * 40}})
    (dat_root / "empty.dat").write_bytes(b"")                 # pusty
    (dat_root / "garbage.dat").write_text("ala ma kota\n")    # nie-DAT
    logs: list = []
    entries = DatStore(dat_root, rom_root, use_cache=False).discover(
        log=logs.append)
    names = [e.name for e in entries]
    assert "System Dobry" in names                # dobry wczytany
    assert len(entries) == 1                       # dwa złe pominięte
    assert any("POMIJAM" in m for m in logs)
    assert any("empty.dat" in m for m in logs)


def test_discover_reads_clrmamepro_dat(tmp_path: Path):
    """DAT w formacie ClrMamePro (np. libretro BIOS) jest wczytywany."""
    dat_root = tmp_path / "dats"; rom_root = tmp_path / "roms"
    dat_root.mkdir(parents=True)
    (dat_root / "System.dat").write_text(
        'clrmamepro (\n\tname "System"\n\tdescription "BIOS"\n'
        '\tversion "v1.0"\n)\n\n'
        'game (\n\tname "System"\n'
        '\trom ( name "bios.bin" size 512 crc 1234abcd '
        'sha1 0123456789abcdef0123456789abcdef01234567 )\n)\n',
        encoding="utf-8")
    entries = DatStore(dat_root, rom_root, use_cache=False).discover()
    assert len(entries) == 1 and entries[0].name == "System"
    g = entries[0].games[0]
    assert len(g.roms) == 1 and g.roms[0].name == "bios.bin"
    assert g.roms[0].crc == "1234abcd" and g.roms[0].size == 512


def test_parse_cache_incremental(tmp_path: Path):
    """Cache parsowania: niezmieniony DAT z cache, zmieniony parsowany od nowa."""
    dat = tmp_path / "a.dat"
    _write_dat(dat, "System A", {"Gra": {"g.iso": b"x" * 40}})
    cache_file = tmp_path / "datcache"     # katalog cache (plik per DAT)

    c1 = DatParseCache(cache_file)
    assert c1.get(dat) is None            # pusty cache
    name, games = c1.parse(dat)           # parsuje + dokłada
    assert name == "System A" and len(games) == 1
    c1.save()

    c2 = DatParseCache(cache_file)
    assert c2.get(dat) is not None        # trafienie w cache (plik niezmieniony)

    # zmiana pliku => cache nieaktualny
    import time
    time.sleep(0.01)
    _write_dat(dat, "System A", {"Gra": {"g.iso": b"x" * 40},
                                 "Gra 2": {"g2.iso": b"y" * 40}})
    c3 = DatParseCache(cache_file)
    assert c3.get(dat) is None            # sig się nie zgadza
    _n, games2 = c3.parse(dat)
    assert len(games2) == 2


def test_datstore_uses_cache(tmp_path: Path, monkeypatch):
    """DatStore.discover z cache zwraca ten sam wynik i drugi raz nie parsuje."""
    import chd_buddy.core.datcache as dc
    monkeypatch.setattr(dc, "cache_dir", lambda: tmp_path / "datcache")
    dat_root = tmp_path / "dats"
    rom_root = tmp_path / "roms"
    _write_dat(dat_root / "a.dat", "System A", {"G": {"g.iso": b"x" * 40}})

    calls = {"n": 0}
    orig = dc.parse_dat                    # cache woła datcache.parse_dat

    def counting(path):
        calls["n"] += 1
        return orig(path)

    monkeypatch.setattr(dc, "parse_dat", counting)
    e1 = DatStore(dat_root, rom_root).discover()
    assert calls["n"] == 1                # sparsowano raz
    e2 = DatStore(dat_root, rom_root).discover()
    assert calls["n"] == 1                # drugi raz z cache (bez parsowania)
    assert e1[0].rom_count == e2[0].rom_count


def test_cache_is_per_dat_in_sqlite(tmp_path: Path, monkeypatch):
    """Każdy DAT ma osobny wiersz w SQLite; zmiana jednego nie unieważnia drugiego."""
    import chd_buddy.core.datcache as dc

    cdir = tmp_path / "datcache"
    da = tmp_path / "a.dat"
    db = tmp_path / "b.dat"
    _write_dat(da, "System A", {"GA": {"a.iso": b"a" * 40}})
    _write_dat(db, "System B", {"GB": {"b.iso": b"b" * 40}})

    with DatParseCache(cdir) as c:
        c.parse(da)
        c.parse(db)
        assert (cdir / "chd_buddy_cache.sqlite3").is_file()

    import time
    time.sleep(0.01)
    _write_dat(da, "System A", {"GA": {"a.iso": b"a" * 40},
                                "GA2": {"a2.iso": b"z" * 40}})

    parsed: list[str] = []
    orig_parse = dc.parse_dat

    def tracking_parse(p):
        parsed.append(Path(p).name)
        return orig_parse(p)

    monkeypatch.setattr(dc, "parse_dat", tracking_parse)
    with DatParseCache(cdir) as c2:
        assert c2.get(da) is None             # A nieaktualny → reparsuje
        assert c2.get(db) is not None         # B nienaruszony w SQLite
        c2.parse(da)
        c2.parse(db)
    assert parsed == ["a.dat"]


def test_prune_keeps_other_tables_and_files(tmp_path: Path):
    """prune() usuwa wyłącznie nieaktualne wpisy z `parsed_dats`; inne tabele
    w `chd_buddy_cache.sqlite3` (np. `dat_set_hashes`) oraz obce pliki w katalogu
    zostają nietknięte."""
    import os
    from chd_buddy.core.cachedb import CacheDB

    cdir = tmp_path / "datcache"
    da = tmp_path / "a.dat"
    db = tmp_path / "b.dat"
    _write_dat(da, "System A", {"GA": {"a.iso": b"a" * 40}})
    _write_dat(db, "System B", {"GB": {"b.iso": b"b" * 40}})

    with DatParseCache(cdir) as c:
        c.parse(da)
        c.parse(db)
        extra_file = cdir / "notes.txt"
        extra_file.write_bytes(b"keep")
        cdb = CacheDB(c.db_path)
        try:
            cdb.save_dat_set_hashes({"k1": (1, 2, "deadbeef")}, {"k1"})
        finally:
            cdb.close()

        c.prune({str(Path(os.path.abspath(da)))})
        assert extra_file.exists()            # obcy plik nietknięty
        assert c.get(db) is None              # sierota DAT usunięta z parsed_dats
        assert c.get(da) is not None          # aktualny DAT zostaje

    cdb2 = CacheDB(cdir)
    try:
        assert cdb2.load_dat_set_hashes() == {"k1": (1, 2, "deadbeef")}
    finally:
        cdb2.close()


def test_cache_auto_recovers_corrupt_sqlite_db(tmp_path: Path):
    """Uszkodzony plik `chd_buddy_cache.sqlite3` jest automatycznie odbudowywany
    bez przerywania pracy (zastępuje dawną migrację monolitu .pkl)."""
    cdir = tmp_path / "datcache"
    cdir.mkdir(parents=True)
    db_file = cdir / "chd_buddy_cache.sqlite3"
    db_file.write_bytes(b"corrupt-not-sqlite-header")

    dat = tmp_path / "a.dat"
    _write_dat(dat, "System A", {"G": {"g.iso": b"x" * 40}})

    with DatParseCache(cdir) as c:
        assert c.get(dat) is None
        name, games = c.parse(dat)
        assert name == "System A" and len(games) == 1

    with DatParseCache(cdir) as c2:
        hit = c2.get(dat)
        assert hit is not None and hit[0] == "System A"


def test_match_reports_from_index_matches_store(tmp_path: Path):
    """match_reports (wspólny etap 'dopasowanie' skanu i naprawy) odtwarza raport
    WYŁĄCZNIE z indeksu — te same stany co match_store. Podstawa wznawiania
    naprawy: gra obecna w indeksie = HAVE (wypada z przepisu), brakująca = MISSING."""
    dat_root = tmp_path / "dats"; rom_root = tmp_path / "roms"
    data = b"MAM" * 40
    _write_dat(dat_root / "a.dat", "System A",
               {"Gra 1": {"Gra 1.iso": data},
                "Gra 2": {"Gra 2.iso": b"NIE-MAM" * 40}})
    (rom_root / "System A").mkdir(parents=True)
    (rom_root / "System A" / "Gra 1.iso").write_bytes(data)   # tylko Gra 1 obecna
    idx = FileIndex(tmp_path / "idx.sqlite3")
    idx.scan(rom_root)
    entries = DatStore(dat_root, rom_root).discover()

    reports = match_reports(entries, idx)
    assert len(reports) == 1
    by_game = {s.game: s.state for s in reports[0].statuses}
    assert by_game["Gra 1"] == RomState.HAVE       # w indeksie → wypada z naprawy
    assert by_game["Gra 2"] == RomState.MISSING    # brak → zostaje w przepisie

    # wierność względem match_store (ta sama ścieżka dopasowania)
    idx.build_match_cache()
    ref = match_store(entries, idx)
    idx.drop_match_cache()
    assert {(s.game, s.rom.name, s.state) for s in reports[0].statuses} == \
           {(s.game, s.rom.name, s.state) for s in ref[0].statuses}


def test_report_state_cache_roundtrip(tmp_path: Path):
    """Zapis/odczyt zwartego stanu raportu (per DAT → {gra: {rom: RomState}})."""
    dat_root = tmp_path / "dats"
    rom_root = tmp_path / "roms"
    data = b"MAM" * 40
    _write_dat(dat_root / "a.dat", "System A",
               {"Gra 1": {"Gra 1.iso": data},
                "Gra 2": {"Gra 2.iso": b"NIE-MAM" * 40}})
    (rom_root / "System A").mkdir(parents=True)
    (rom_root / "System A" / "Gra 1.iso").write_bytes(data)
    idx = FileIndex(tmp_path / "idx.sqlite3")
    idx.scan(rom_root)
    entries = DatStore(dat_root, rom_root).discover()
    reports = match_store(entries, idx)

    p = tmp_path / "report_states"
    save_report_states(reports, p)
    saved_at, loaded = load_report_states(p)
    assert saved_at is not None
    dat_key = [k for k in loaded if k.endswith("a.dat")][0]
    states = loaded[dat_key]
    # v2: status z polami state/source_path/member/via_chd
    assert states["Gra 1"]["gra 1.iso"].state == RomState.HAVE
    assert states["Gra 2"]["gra 2.iso"].state == RomState.MISSING
    assert hasattr(states["Gra 1"]["gra 1.iso"], "source_path")


def test_report_state_cache_keeps_disabled_dats(tmp_path: Path):
    """Odznaczony DAT nie jest skanowany — jego zapamiętany stan NIE może zniknąć
    przy zapisie raportu z pozostałych DAT-ów (regresja: po ponownym zaznaczeniu
    DAT „nie pamiętał" wyniku)."""
    dat_root = tmp_path / "dats"
    rom_root = tmp_path / "roms"
    _write_dat(dat_root / "a.dat", "System A", {"Gra A": {"Gra A.bin": b"A" * 64}})
    _write_dat(dat_root / "b.dat", "System B", {"Gra B": {"Gra B.bin": b"B" * 64}})
    rom_root.mkdir(parents=True)
    idx = FileIndex(tmp_path / "idx.sqlite3")
    entries = DatStore(dat_root, rom_root).discover()
    reports = match_store(entries, idx)
    p = tmp_path / "report_states"
    save_report_states(reports, p)                       # skan obu

    only_a = [r for r in reports if r.entry.dat_path.name == "a.dat"]
    save_report_states(only_a, p)                        # b wyłączony
    _, loaded = load_report_states(p)
    assert any(k.endswith("a.dat") for k in loaded)
    assert any(k.endswith("b.dat") for k in loaded)      # zapamiętany dalej

    (dat_root / "b.dat").unlink()                        # DAT usunięty z dysku
    save_report_states(only_a, p)
    # filtr po DAT-ach ODKRYTYCH w pamięci (known_keys) — bez isfile per plik
    # (na NAS to ~45 s seryjnych rund SMB, zamrażało GUI)
    import os
    known = {str(Path(os.path.abspath(e.dat_path)))
             for e in DatStore(dat_root, rom_root).discover()}
    _, loaded = load_report_states(p, known_keys=known)
    assert not any(k.endswith("b.dat") for k in loaded)
    assert any(k.endswith("a.dat") for k in loaded)


def test_load_report_states_does_not_stat_dat_files(tmp_path: Path, monkeypatch):
    """load_report_states NIE może sprawdzać istnienia plików DAT (isfile) — DAT-y
    leżą na NAS, 600+ rund SMB = ~45 s zamrożenia wątku GUI (start/przerwanie/
    koniec skanu)."""
    import os
    dat_root = tmp_path / "dats"; rom_root = tmp_path / "roms"
    _write_dat(dat_root / "a.dat", "System A", {"Gra A": {"Gra A.bin": b"A" * 64}})
    rom_root.mkdir(parents=True)
    idx = FileIndex(tmp_path / "idx.sqlite3")
    reports = match_store(DatStore(dat_root, rom_root).discover(), idx)
    p = tmp_path / "report_states"
    save_report_states(reports, p)

    def _boom(*a, **k):
        raise AssertionError("load_report_states nie może wołać os.path.isfile")
    monkeypatch.setattr(os.path, "isfile", _boom)
    _, loaded = load_report_states(p)
    assert any(k.endswith("a.dat") for k in loaded)


def test_report_states_default_sqlite_and_stale_flag(tmp_path: Path, monkeypatch):
    """Domyślna ścieżka `report_cache_path()` zapisuje stany i znacznik
    nieaktualności w `chd_buddy_cache.sqlite3` (zamiast dawnych plików .pkl)."""
    import chd_buddy.core.cachedb as cdb
    import chd_buddy.core.datcache as dc

    monkeypatch.setattr(cdb, "app_base_dir", lambda: tmp_path)
    dat_root = tmp_path / "dats"
    rom_root = tmp_path / "roms"
    data = b"OK" * 32
    _write_dat(dat_root / "x.dat", "System X", {"G": {"g.bin": data}})
    (rom_root / "System X").mkdir(parents=True)
    (rom_root / "System X" / "g.bin").write_bytes(data)

    idx = FileIndex(tmp_path / "idx.sqlite3")
    try:
        idx.scan(rom_root)
        reports = match_store(DatStore(dat_root, rom_root, use_cache=False).discover(), idx)
    finally:
        idx.close()

    dc.mark_report_states_stale()
    assert dc.report_states_stale() is True

    dc.save_report_states(reports)
    assert dc.report_states_stale() is False
    assert (tmp_path / "chd_buddy_cache.sqlite3").is_file()

    saved_at, loaded = dc.load_report_states()
    assert saved_at
    key = [k for k in loaded if k.endswith("x.dat")][0]
    assert loaded[key]["G"]["g.bin"].state == RomState.HAVE
