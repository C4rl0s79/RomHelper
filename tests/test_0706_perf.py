"""0.7.06: przepakowanie TorrentZip z jednym odczytem i zapisem (RAM), pula
przepakowań w naprawie, dopasowanie bez przeglądania cudzych archiwów,
zapytania „pod katalogiem" po indeksie ścieżki."""
from __future__ import annotations

import builtins
import hashlib
import io
import os
import threading
import time
import zipfile
from pathlib import Path

import pytest

from chd_buddy.core import datfile
from chd_buddy.core.convert import repack_zip
from chd_buddy.core.datfile import DatGame, DatRom
from chd_buddy.core.datstore import DatEntry
from chd_buddy.core.fileindex import FileIndex, hash_file
from chd_buddy.core.linker import same_file
from chd_buddy.core.matcher import RomState, _archives_with_game, match_game
from chd_buddy.core.rebuilder import Rebuilder
from chd_buddy.core.repair import repair_collection
from chd_buddy.core.torrentzip import torrentzip_status, write_torrentzip
from tests.test_torrentzip import _world


def _plain_zip(path: Path, members: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        for n, d in members.items():
            z.writestr(n, d)


# --- TorrentZip: zapis jednym ciągiem -----------------------------------------

@pytest.mark.tz_real
def test_torrentzip_written_without_seeks_same_bytes(tmp_path, monkeypatch):
    """Na NAS każdy `seek` w pliku docelowym to osobna runda SMB — plik
    docelowy dostaje JEDEN ciągły zapis; bajty jak przy budowie w pamięci."""
    entries = [("b.bin", b"B" * 70000), ("A.bin", b"A" * 300), ("c.bin", b"")]
    mem = io.BytesIO()
    write_torrentzip(mem, entries)
    out = tmp_path / "x.zip"
    seeks = []
    real_open = builtins.open

    class _Spy:
        def __init__(self, f):
            self._f = f

        def seek(self, *a):
            seeks.append(a)
            return self._f.seek(*a)

        def __getattr__(self, n):
            return getattr(self._f, n)

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return self._f.__exit__(*a)

    def spy_open(p, mode="r", *a, **k):
        f = real_open(p, mode, *a, **k)
        return _Spy(f) if str(p) == str(out) and "w" in mode else f

    monkeypatch.setattr(builtins, "open", spy_open)
    write_torrentzip(out, entries)
    monkeypatch.undo()
    assert seeks == []
    assert out.read_bytes() == mem.getvalue()
    assert torrentzip_status(out) == 1


# --- repack_zip w RAM ---------------------------------------------------------

@pytest.mark.tz_real
def test_repack_reads_zip_once_and_returns_sums(tmp_path, monkeypatch):
    z = tmp_path / "Gra.zip"
    _plain_zip(z, {"Gra.nes": b"N" * 5000, "Inne.bin": b"I" * 77})
    opened = []
    real_open = builtins.open

    def spy_open(p, mode="r", *a, **k):
        if os.path.normcase(str(p)) == os.path.normcase(str(z)):
            opened.append(mode)
        return real_open(p, mode, *a, **k)

    monkeypatch.setattr(builtins, "open", spy_open)
    r = repack_zip(z, method="deflate")
    monkeypatch.undo()
    assert r.ok, r.message
    assert opened == ["rb"]                      # jeden odczyt, zapis przez tmp
    assert torrentzip_status(z) == 1
    assert r.tz == 1 and r.sums == hash_file(z)  # sumy NOWEGO pliku
    with zipfile.ZipFile(z) as zf:
        assert zf.read("Gra.nes") == b"N" * 5000


@pytest.mark.tz_real
def test_large_zip_streamed_reads_source_once(tmp_path, monkeypatch):
    """Zip większy niż limit RAM (MSU-1 do 1,2 GB): źródło czytane RAZ (sumy
    członków przy kompresji), sumy nowego pliku bez ponownego odczytu."""
    import random
    from chd_buddy.core import convert
    rnd = random.Random(3)
    big = bytes(rnd.getrandbits(8) for _ in range(300_000))
    z = tmp_path / "Duza (MSU1).zip"
    _plain_zip(z, {"track-1.pcm": big, "gra.sfc": b"S" * 9000, "gra.msu": b""})
    monkeypatch.setattr(convert, "RAM_REPACK_MAX", 0)
    read_bytes = [0]
    real_open = builtins.open

    class _Count:
        def __init__(self, f):
            self._f = f

        def read(self, *a):
            b = self._f.read(*a)
            read_bytes[0] += len(b)
            return b

        def __getattr__(self, n):
            return getattr(self._f, n)

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return self._f.__exit__(*a)

    def spy_open(p, mode="r", *a, **k):
        f = real_open(p, mode, *a, **k)
        if os.path.normcase(str(p)) == os.path.normcase(str(z)) and "r" in mode:
            return _Count(f)
        return f

    size = z.stat().st_size
    monkeypatch.setattr(builtins, "open", spy_open)
    r = repack_zip(z, method="deflate")
    monkeypatch.undo()
    assert r.ok, r.message
    assert read_bytes[0] < 1.3 * size, (read_bytes[0], size)
    assert r.sums == hash_file(z) and r.tz == 1
    assert torrentzip_status(z) == 1
    with zipfile.ZipFile(z) as zf:
        assert zf.read("track-1.pcm") == big and zf.read("gra.msu") == b""


@pytest.mark.tz_real
def test_repack_already_torrentzip_untouched_with_sums(tmp_path):
    z = tmp_path / "t.zip"
    write_torrentzip(z, [("a", b"1" * 10)])
    before = z.read_bytes()
    r = repack_zip(z, method="deflate")
    assert r.ok and z.read_bytes() == before
    assert r.sums == hash_file(z) and r.tz == 1


def test_repack_broken_zip_fails_and_leaves_file(tmp_path):
    z = tmp_path / "zly.zip"
    z.write_bytes(b"PK\x03\x04 to nie jest zip" * 10)
    before = z.read_bytes()
    r = repack_zip(z, method="deflate")
    assert not r.ok
    assert z.read_bytes() == before
    assert not list(tmp_path.glob("*.chdbuddy_repack.zip"))


# --- naprawa: pula przepakowań ------------------------------------------------

@pytest.mark.tz_real
def test_repair_repacks_in_pool_without_rereading(tmp_path, monkeypatch):
    """Przepakowania w wątkach puli; indeks dostaje sumy z wyniku (bez
    ponownego czytania nowego pliku) i tz=1; dzieci przepięte."""
    roms, z, rom, st, opts = _world(tmp_path)
    threads = []
    real_io = Rebuilder._repack_io

    def spy_io(self, path, cands, on_progress):
        threads.append(threading.current_thread().name)
        return real_io(self, path, cands, on_progress)

    monkeypatch.setattr(Rebuilder, "_repack_io", spy_io)
    import chd_buddy.core.fileindex as fi
    hashed = []
    real_hash = fi.hash_file

    def spy_hash(p, *a, **k):
        hashed.append(str(p))
        return real_hash(p, *a, **k)

    logs: list = []
    with FileIndex(tmp_path / "idx.sqlite3") as idx:
        idx.scan(roms, full=True)
        monkeypatch.setattr(fi, "hash_file", spy_hash)
        repair_collection(opts, st, None, idx, log=logs.append)
        row = idx.lookup(z)
        assert row["tz"] == 1
        assert row["sha1"] == hashlib.sha1(z.read_bytes()).hexdigest()
    assert threads and all(t.startswith("repack") for t in threads), threads
    assert str(z) not in hashed, hashed
    assert torrentzip_status(z) == 1, logs
    child = roms / "No-intro" / "Nintendo - Nintendo Entertainment System" / "Gra (USA).zip"
    assert same_file(child, z), logs


@pytest.mark.tz_real
def test_link_to_zip_being_repacked_points_to_new_file(tmp_path, monkeypatch):
    """Link do zipa, którego przepakowanie trwa w tle, czeka na nie — inaczej
    wskazywałby STARY plik (druga kopia fizyczna, stara treść)."""
    d = tmp_path / "roms" / "nes"
    z = d / "Gra.zip"
    _plain_zip(z, {"Gra.nes": b"G" * 4000})
    real_io = Rebuilder._repack_io

    def slow_io(self, path, cands, on_progress):
        time.sleep(0.3)
        return real_io(self, path, cands, on_progress)

    monkeypatch.setattr(Rebuilder, "_repack_io", slow_io)
    with FileIndex(tmp_path / "idx.sqlite3") as idx:
        idx.scan(tmp_path / "roms", full=True)
        rb = Rebuilder(idx, dry_run=False, log=lambda m: None)
        rb._repack_bad_zip(z, reason="tz")
        assert rb._repack_jobs                     # w tle
        child = tmp_path / "roms" / "kopia" / "Gra.zip"
        rb._link_submit(child, z)
        rb._link_drain()
        rb._repack_drain()
    assert torrentzip_status(z) == 1
    assert same_file(child, z)


# --- dopasowanie --------------------------------------------------------------

def test_shared_member_does_not_pull_foreign_archives(tmp_path):
    """DSi: `titlePass.txt` (ta sama treść) w archiwum KAŻDEJ gry — kandydaci
    to tylko archiwa z najrzadszym plikiem gry; wynik dopasowania bez zmian."""
    shared = b"PASSWORD"
    root = tmp_path / "roms" / "dsi"
    for k in range(5):
        _plain_zip(root / f"Gra {k}.zip", {"titlePass.txt": shared,
                                           f"gra{k}.app": f"APP-{k}-".encode() * 500})
    with FileIndex(tmp_path / "idx.sqlite3") as idx:
        idx.scan(tmp_path / "roms", full=True)
        def rom(n, data):
            import zlib
            return DatRom(name=n, size=len(data),
                          crc=f"{zlib.crc32(data) & 0xFFFFFFFF:08x}",
                          sha1=hashlib.sha1(data).hexdigest())
        app = b"APP-3-" * 500
        game = DatGame(name="Gra 3", roms=[rom("titlePass.txt", shared),
                                           rom("gra3.app", app)])
        per = _archives_with_game(game, idx)
        assert [Path(a).name for a in per] == ["Gra 3.zip"]
        entry = DatEntry(dat_path=tmp_path / "d.dat", name="DSi", target_dir=root)
        entry.games = [game]
        sts = match_game(entry, game, idx)
        assert {s.state for s in sts} == {RomState.HAVE}


def test_absent_rom_fast_path_same_states(tmp_path, monkeypatch):
    """ROM bez żadnej sumy w indeksie → brak bez wyszukiwań; ROM obecny tylko
    jako członek archiwum (po CRC) → dalej „gdzie indziej"."""
    import zlib
    data = b"CZLONEK-" * 300
    _plain_zip(tmp_path / "roms" / "x" / "paczka.zip", {"inna_nazwa.bin": data})
    with FileIndex(tmp_path / "idx.sqlite3") as idx:
        idx.scan(tmp_path / "roms", full=True)
        entry = DatEntry(dat_path=tmp_path / "d.dat", name="D",
                         target_dir=tmp_path / "roms" / "d")
        here = DatRom(name="a.bin", size=len(data),
                      crc=f"{zlib.crc32(data) & 0xFFFFFFFF:08x}")
        gone = DatRom(name="b.bin", size=5, crc="12345678",
                      sha1="0" * 40, md5="1" * 32)
        game = DatGame(name="G", roms=[here, gone])
        entry.games = [game]
        idx.build_match_cache()
        calls = []
        for f in ("find_sha1", "find_md5", "find_crc", "find_member_sha1",
                  "find_member_crc"):
            real = getattr(idx, f)
            monkeypatch.setattr(idx, f, lambda *a, _r=real, _f=f, **k: (
                calls.append((_f, a)), _r(*a, **k))[1])
        sts = {s.rom.name: s for s in match_game(entry, game, idx)}
        idx.drop_match_cache()
    assert sts["b.bin"].state == RomState.MISSING
    assert sts["a.bin"].state == RomState.ELSEWHERE
    assert sts["a.bin"].member == "inna_nazwa.bin"
    # wyszukiwania match_rom (plik po MD5 / CRC) dla nieobecnego — żadnych
    assert not [c for c in calls if c[0] in ("find_md5", "find_crc")
                and ("12345678" in c[1] or "1" * 32 in c[1])], calls


def test_convert_progress_counts_conversions_not_dat_games(tmp_path, monkeypatch):
    """0.7.07: pasek „konwersja X/Y" liczy gry DO KONWERSJI, nie pozycję w
    DAT-ach katalogu („650/3545" przy 534 realnych)."""
    import chd_buddy.core.scratch as sc
    from chd_buddy.core.convert import convert_from_source
    from chd_buddy.core.datstore import DatStore
    from chd_buddy.core.matcher import match_store
    from tests.test_datcache import _write_dat
    dat_root, rom_root, tosort = tmp_path / "dats", tmp_path / "roms", tmp_path / "ts"
    scratch = tmp_path / "ram"; scratch.mkdir(); tosort.mkdir()
    monkeypatch.setattr(sc, "pick_scratch_root",
                        lambda need, prefer=None, log=None, fallback=None: scratch)
    games = {f"Gra {k} (USA)": {f"Gra {k} (USA).nes": f"ROM-{k}-".encode() * 300}
             for k in range(6)}
    _write_dat(dat_root / "nes.dat", "Nintendo - Nintendo Entertainment System",
               games)
    for k in (1, 4):                              # źródło tylko dla 2 z 6 gier
        (tosort / f"Gra {k} (USA).nes").write_bytes(f"ROM-{k}-".encode() * 300)
    idx = FileIndex(tmp_path / "idx.sqlite3"); idx.scan(tosort)
    reports = match_store(DatStore(dat_root, rom_root).discover(), idx)

    def rules_fn(e):
        from chd_buddy.core.dirrules import DEFAULT_RULES
        r = dict(DEFAULT_RULES); r["format"] = "zip"; return r
    seen = []
    st, done, _ = convert_from_source(reports, rules_fn, {"settings": None},
                                      index=idx,
                                      on_progress=lambda i, n, t: seen.append((i, n, t)))
    assert st.converted == 2
    conv = [x for x in seen if "(ze źródła)" in x[2]]
    assert [(i, n) for i, n, _ in conv] == [(1, 2), (2, 2)], seen
    # okno dopisuje „(X/Y)" samo: „… Gra 4 (USA) · sprawdzono gier 5/6 (2/2)"
    assert conv[-1][2] == "konwersja (ze źródła): Gra 4 (USA) · sprawdzono gier 5/6"


def test_child_purge_of_already_deleted_source_is_not_error(tmp_path):
    """0.7.07: rodzic po konwersji skasował źródło w ToSort; dziecko (statusy
    ze startu naprawy) próbuje drugi raz → nie „nie skasowano … WinError 3",
    wpis indeksu znika."""
    from types import SimpleNamespace
    from chd_buddy.core.convert import _defer_or_purge_game_sources
    d = tmp_path / "ToSort" / "psp" / "Gra (USA)"
    d.mkdir(parents=True)
    iso = d / "Gra (USA).iso"
    iso.write_bytes(b"ISO" * 1000)
    with FileIndex(tmp_path / "idx.sqlite3") as idx:
        idx.scan(tmp_path / "ToSort", full=True)
        sts = [SimpleNamespace(source_path=str(iso))]
        logs: list = []
        _defer_or_purge_game_sources(sts, set(), [], idx, False, logs.append)  # rodzic
        assert not iso.exists() and any("KASUJ źródło" in m for m in logs)
        idx._db.execute("INSERT INTO files(path, size, sha1) VALUES (?, 3000, 'x')",
                        (str(iso),))                 # stary wpis (jak po starcie)
        logs2: list = []
        _defer_or_purge_game_sources(sts, set(), [], idx, False, logs2.append)  # dziecko
        assert not [m for m in logs2 if "nie skasowano" in m], logs2
        assert idx.lookup(iso) is None


def _readonly(p: Path) -> None:
    import stat
    os.chmod(p, stat.S_IREAD)


@pytest.mark.tz_real
def test_readonly_zip_repacked(tmp_path):
    """0.7.07 (user: „A, zdejmuj atrybut"): zip ReadOnly przepakowany, nie
    „[WinError 5] Odmowa dostępu"."""
    z = tmp_path / "Super Mario Bros. (World).zip"
    _plain_zip(z, {"Super Mario Bros. (World).nes": b"SMB" * 9000})
    _readonly(z)
    r = repack_zip(z, method="deflate")
    assert r.ok, r.message
    assert torrentzip_status(z) == 1


def test_readonly_file_deleted_and_hardlink_replaced(tmp_path):
    from chd_buddy.core.fileindex import unlink_tracked
    from chd_buddy.core.linker import replace_with_hardlink
    a = tmp_path / "a.bin"; a.write_bytes(b"A" * 100); _readonly(a)
    assert unlink_tracked(a) is True and not a.exists()
    tgt = tmp_path / "cel.bin"; tgt.write_bytes(b"T" * 100)
    old = tmp_path / "stary.bin"; old.write_bytes(b"T" * 100); _readonly(old)
    assert replace_with_hardlink(old, tgt) is None
    assert same_file(old, tgt)


def _inplace_world(tmp_path, monkeypatch, files: dict):
    """DAT „snes" z grami = podane pliki LUZEM w katalogu docelowym."""
    import chd_buddy.core.scratch as sc
    from chd_buddy.core.datstore import DatStore
    from chd_buddy.core.matcher import match_store
    from tests.test_datcache import _write_dat
    dat_root, rom_root = tmp_path / "dats", tmp_path / "roms"
    scratch = tmp_path / "ram"; scratch.mkdir()
    monkeypatch.setattr(sc, "pick_scratch_root",
                        lambda need, prefer=None, log=None, fallback=None: scratch)
    _write_dat(dat_root / "snes.dat", "snes",
               {Path(n).stem: {n: d} for n, d in files.items()})
    entries = DatStore(dat_root, rom_root).discover()
    target = entries[0].target_dir
    target.mkdir(parents=True)
    for n, d in files.items():
        (target / n).write_bytes(d)
    idx = FileIndex(tmp_path / "idx.sqlite3"); idx.scan(rom_root, full=True)
    return idx, match_store(entries, idx), target


def _zip_rules(e):
    from chd_buddy.core.dirrules import DEFAULT_RULES
    r = dict(DEFAULT_RULES); r["format"] = "zip"; return r


def test_inplace_conversion_skips_non_rom_files(tmp_path, monkeypatch):
    """0.7.07: DAT dir2dat folderu frontendu — `.pak`/`.ips`/`.ini` nie są
    pakowane do zipów; ROM `.sfc` tak."""
    from chd_buddy.core.convert import convert_reports
    idx, reports, target = _inplace_world(tmp_path, monkeypatch, {
        "Gra (USA).sfc": b"SFC" * 4000, "extras.pak": b"PAK" * 100,
        "Gra (pgr 0).ips": b"IPS" * 50, "Settings.ini": b"[x]\n"})
    logs: list = []
    st = convert_reports(reports, _zip_rules, {"settings": None}, index=idx,
                         log=logs.append)
    assert st.converted == 1, logs
    assert (target / "Gra (USA).zip").is_file()
    for n in ("extras.pak", "Gra (pgr 0).ips", "Settings.ini"):
        assert (target / n).is_file() and not (target / (Path(n).stem + ".zip")).exists()


def test_inplace_conversion_shown_in_preview(tmp_path, monkeypatch):
    """0.7.07: podgląd pokazuje konwersję w miejscu i nic nie zmienia."""
    from chd_buddy.core.convert import convert_reports
    idx, reports, target = _inplace_world(tmp_path, monkeypatch,
                                          {"Gra (USA).sfc": b"S" * 5000})
    logs: list = []
    convert_reports(reports, _zip_rules, {"settings": None}, index=idx,
                    log=logs.append, dry_run=True)
    assert any(m.startswith("KONWERSJA→ZIP") for m in logs), logs
    assert (target / "Gra (USA).sfc").is_file()
    assert not (target / "Gra (USA).zip").exists()


def test_rebuilder_calls_after_place_in_preview(tmp_path):
    from chd_buddy.core.rebuilder import Rebuilder
    called = []
    with FileIndex(tmp_path / "idx.sqlite3") as idx:
        rb = Rebuilder(idx, dry_run=True, log=lambda m: None)
        rb.run([], after_place=lambda: called.append(1))
    assert called == [1]


@pytest.mark.tz_real
def test_loose_rom_in_child_links_parent_zip_without_packing(tmp_path):
    """0.7.07 (user): luźny `.sfc` w niższym DAT-cie (RetroBat, format zip)
    o sumie równej ROM-owi w zipie DAT-u wyżej (ROMS\\snes) → hardlink do tego
    zipa, BEZ pakowania; luźny plik znika (treść jest w kolekcji)."""
    import json
    from chd_buddy.core import folder_order as fo
    from chd_buddy.core.repair import RepairOptions
    from chd_buddy.core.settings import Settings
    from tests.test_rebuilder import _write_dat
    dats, roms, ts, retro = (tmp_path / "dats", tmp_path / "roms",
                             tmp_path / "ToSort", tmp_path / "retro")
    roms.mkdir(); ts.mkdir()
    rom = b"SNES-GRA-" * 4000
    _write_dat(dats / "ROMS" / "snes.dat",
               "Nintendo - Super Nintendo Entertainment System",
               {"Gra (USA)": {"Gra (USA).sfc": rom}})
    _write_dat(dats / "Arcade1TB" / "snes.dat", "snes",
               {"Gra (USA)": {"Gra (USA).sfc": rom}})
    fo.save_order(dats, {"": ["ROMS", "Arcade1TB"]})
    (dats / "_reguly.json").write_text(json.dumps(
        {"ROMS": {"format": "zip", "naming": "es"},
         "Arcade1TB": {"format": "zip", "naming": "es",
                       "rom_root": str(retro).replace("\\", "/")}}),
        encoding="utf-8")
    parent = roms / "ROMS" / "snes" / "Gra (USA).zip"
    parent.parent.mkdir(parents=True)
    write_torrentzip(parent, [("Gra (USA).sfc", rom)])
    child_dir = retro / "snes"
    child_dir.mkdir(parents=True)
    (child_dir / "Gra (USA).sfc").write_bytes(rom)
    st = Settings(dat_root=str(dats), rom_root=str(roms), tosort_dir=str(ts),
                  ramdisk_enabled=False, zip_method="deflate")
    opts = RepairOptions(dats=str(dats), roms=str(roms), tosort=str(ts),
                         tosorts=[str(ts)], dry=False, clean=True)
    logs: list = []
    with FileIndex(tmp_path / "idx.sqlite3") as idx:
        idx.scan(roms, full=True); idx.scan(retro, full=True)
        repair_collection(opts, st, None, idx, log=logs.append)
    assert same_file(child_dir / "Gra (USA).zip", parent), logs
    assert not (child_dir / "Gra (USA).sfc").exists(), logs
    assert not [m for m in logs if "KONWERSJA" in m], logs
    # 0.7.10: log mówi, GDZIE jest treść (zip), a nie „gra na CHD"
    assert not [m for m in logs if "na CHD" in m], logs
    assert any("KASUJ luźny" in m and "Gra (USA).zip" in m for m in logs), logs


def test_disc_image_never_zipped(tmp_path, monkeypatch):
    """0.7.07 (user): obraz płyty (iso/cue/gdi…) nigdy do zipa, także gdy
    katalog ma format zip."""
    from chd_buddy.core.convert import convert_reports
    idx, reports, target = _inplace_world(tmp_path, monkeypatch, {
        "Mario Kart Arcade GP.iso": b"ISO" * 5000})
    st = convert_reports(reports, _zip_rules, {"settings": None}, index=idx)
    assert st.converted == 0
    assert (target / "Mario Kart Arcade GP.iso").is_file()
    assert not (target / "Mario Kart Arcade GP.zip").exists()


def test_auto_format_unknown_system_disc_keep_cart_zip(tmp_path):
    from chd_buddy.core.dirrules import resolve_format
    disc = DatEntry(dat_path=tmp_path / "triforce.dat", name="triforce",
                    target_dir=tmp_path / "t")
    disc.games = [DatGame(name="MK", roms=[DatRom(name="MK.iso", size=10)])]
    cart = DatEntry(dat_path=tmp_path / "foo.dat", name="foo",
                    target_dir=tmp_path / "f")
    cart.games = [DatGame(name="G", roms=[DatRom(name="G.rom", size=10)])]
    assert resolve_format("auto", disc) == "keep"
    assert resolve_format("auto", cart) == "zip"


@pytest.mark.tz_real
def test_preview_linked_game_not_converted(tmp_path):
    """0.7.07: gra zaspokojona zipem DAT-u wyżej (link) — podgląd pokazuje
    LINK, nie KONWERSJA (podgląd = wykonanie)."""
    import json
    from chd_buddy.core import folder_order as fo
    from chd_buddy.core.repair import RepairOptions
    from chd_buddy.core.settings import Settings
    from tests.test_rebuilder import _write_dat
    dats, roms, ts, retro = (tmp_path / "dats", tmp_path / "roms",
                             tmp_path / "ToSort", tmp_path / "retro")
    roms.mkdir(); ts.mkdir()
    rom = b"SNES-GRA-" * 4000
    _write_dat(dats / "ROMS" / "snes.dat",
               "Nintendo - Super Nintendo Entertainment System",
               {"Gra (USA)": {"Gra (USA).sfc": rom}})
    _write_dat(dats / "Arcade1TB" / "snes.dat", "snes",
               {"Gra (USA)": {"Gra (USA).sfc": rom}})
    fo.save_order(dats, {"": ["ROMS", "Arcade1TB"]})
    (dats / "_reguly.json").write_text(json.dumps(
        {"ROMS": {"format": "zip", "naming": "es"},
         "Arcade1TB": {"format": "zip", "naming": "es",
                       "rom_root": str(retro).replace("\\", "/")}}),
        encoding="utf-8")
    parent = roms / "ROMS" / "snes" / "Gra (USA).zip"
    parent.parent.mkdir(parents=True)
    write_torrentzip(parent, [("Gra (USA).sfc", rom)])
    (retro / "snes").mkdir(parents=True)
    (retro / "snes" / "Gra (USA).sfc").write_bytes(rom)
    st = Settings(dat_root=str(dats), rom_root=str(roms), tosort_dir=str(ts),
                  ramdisk_enabled=False, zip_method="deflate")
    opts = RepairOptions(dats=str(dats), roms=str(roms), tosort=str(ts),
                         tosorts=[str(ts)], dry=True, clean=True)
    logs: list = []
    with FileIndex(tmp_path / "idx.sqlite3") as idx:
        idx.scan(roms, full=True); idx.scan(retro, full=True)
        repair_collection(opts, st, None, idx, log=logs.append)
    assert not [m for m in logs if "KONWERSJA" in m], logs
    assert any("LINK" in m and "Gra (USA).zip" in m for m in logs), logs
    assert (retro / "snes" / "Gra (USA).sfc").is_file()     # podgląd nic nie zmienia


def test_data_roms_without_pathlib(monkeypatch):
    game = DatGame(name="g", roms=[DatRom(name=n) for n in (
        "g (Track 01).bin", "g.CUE", "dir/g.gdi", ".cue", "x\\t.raw", "a.")])
    want = [r.name for r in game.roms
            if Path(r.name).suffix.lower() not in (".cue", ".gdi")]

    def boom(*a, **k):
        raise AssertionError("pathlib w data_roms")

    monkeypatch.setattr(datfile, "Path", boom)
    assert [r.name for r in game.data_roms] == want


# --- zapytania „pod katalogiem" -----------------------------------------------

def test_all_under_uses_path_index_and_same_rows(tmp_path):
    for rel in ("psx/a.bin", "psx/sub/b.bin", "psx2/c.bin", "PSX3/d.bin", "ps/e.bin"):
        p = tmp_path / "r" / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(rel.encode())
    with FileIndex(tmp_path / "idx.sqlite3") as idx:
        idx.scan(tmp_path / "r", full=True)
        sqls: list = []
        idx._db.set_trace_callback(sqls.append)
        got = sorted(Path(r["path"]).name for r in idx.all_under(tmp_path / "r" / "psx"))
        n = idx.count_under(tmp_path / "r" / "psx")
        idx._db.set_trace_callback(None)
        assert got == ["a.bin", "b.bin"] and n == 2
        assert sqls and not [s for s in sqls if "substr(path, 1" in s], sqls
        plan = idx._db.execute(
            "EXPLAIN QUERY PLAN SELECT * FROM files WHERE missing=0 "
            "AND path >= ? AND path < ?", ("a", "b")).fetchall()
        assert any("INDEX" in str(tuple(r)).upper() for r in plan), plan
