"""Testy indeksu plików (fileindex) i linkera (mirror)."""
from __future__ import annotations

import os
import time
from pathlib import Path

import pytest

from chd_buddy.core.fileindex import FileIndex, hash_file
from chd_buddy.core.linker import (
    is_link,
    mirror_tree,
)


def _can_symlink(tmp_path: Path) -> bool:
    probe_target = tmp_path / "_probe_target.txt"
    probe_target.write_text("x", encoding="utf-8")
    probe_link = tmp_path / "_probe_link.txt"
    try:
        os.symlink(probe_target, probe_link)
    except OSError:
        return False
    finally:
        if probe_link.exists() or probe_link.is_symlink():
            probe_link.unlink(missing_ok=True)
        probe_target.unlink(missing_ok=True)
    return True


def _write(p: Path, content: bytes) -> None:
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(content)


@pytest.fixture()
def idx(tmp_path: Path) -> FileIndex:
    with FileIndex(tmp_path / "index.sqlite3") as fi:
        yield fi


# --- hash_file ----------------------------------------------------------------

def test_hash_file_known_values(tmp_path: Path):
    f = tmp_path / "a.bin"
    f.write_bytes(b"abc")
    crc, md5, sha1 = hash_file(f)
    assert crc == "352441c2"
    assert md5 == "900150983cd24fb0d6963f7d28e17f72"
    assert sha1 == "a9993e364706816aba3e25717850c26c9cd0d89d"


# --- skan przyrostowy -----------------------------------------------------------

def test_scan_incremental(idx: FileIndex, tmp_path: Path):
    root = tmp_path / "roms"
    _write(root / "ps2" / "game1.iso", b"AAAA" * 100)
    _write(root / "ps2" / "game2.iso", b"BBBB" * 100)
    _write(root / "ps1" / "game3.bin", b"CCCC" * 100)

    st1 = idx.scan(root)
    assert st1.hashed == 3
    assert st1.unchanged == 0

    # drugi skan: nic się nie zmieniło => zero haszowania
    st2 = idx.scan(root)
    assert st2.hashed == 0
    assert st2.unchanged == 3

    # modyfikacja jednego pliku => tylko on jest przeliczany
    target = root / "ps2" / "game1.iso"
    target.write_bytes(b"ZZZZ" * 200)
    os.utime(target, ns=(time.time_ns(), time.time_ns() + 10**9))
    st3 = idx.scan(root)
    assert st3.hashed == 1
    assert st3.unchanged == 2

    # --full wymusza przeliczenie wszystkiego
    st4 = idx.scan(root, full=True)
    assert st4.hashed == 3


def test_scan_marks_missing_and_restores(idx: FileIndex, tmp_path: Path):
    root = tmp_path / "roms"
    keep = root / "keep.iso"
    gone = root / "gone.iso"
    _write(keep, b"K" * 64)
    _write(gone, b"G" * 64)
    idx.scan(root)

    payload = gone.read_bytes()
    gone.unlink()
    st = idx.scan(root)
    assert st.missing == 1
    row = idx.lookup(gone)
    assert row is not None and row["missing"] == 1

    # plik wraca (ten sam rozmiar+mtime nie jest gwarantowany => może być hash)
    _write(gone, payload)
    idx.scan(root)
    row = idx.lookup(gone)
    assert row is not None and row["missing"] == 0


def test_scan_ext_filter(idx: FileIndex, tmp_path: Path):
    root = tmp_path / "roms"
    _write(root / "a.iso", b"1" * 10)
    _write(root / "b.txt", b"2" * 10)
    st = idx.scan(root, exts={"iso"})
    assert st.hashed == 1
    assert st.filtered == 1
    assert idx.lookup(root / "b.txt") is None


def test_scan_max_size_skips_big_raw_but_keeps_archives(idx: FileIndex, tmp_path: Path):
    """SIZE CAP: nowy plik surowy > limitu jest pomijany (nie czytany), ale
    archiwa i pliki mieszczące się w limicie są indeksowane normalnie."""
    root = tmp_path / "roms"
    _write(root / "small.sfc", b"S" * 100)
    _write(root / "huge.iso", b"H" * 5000)      # płyta > limit
    import zipfile
    zp = root / "set.zip"                          # duże archiwum > limit
    with zipfile.ZipFile(zp, "w") as zf:
        zf.writestr("a.sfc", b"A" * 5000)
    st = idx.scan(root, max_size=1000)
    assert idx.lookup(root / "small.sfc") is not None
    assert idx.lookup(root / "huge.iso") is None   # pominięty przez cap
    assert idx.lookup(zp) is not None              # archiwum NIE capowane
    assert st.filtered >= 1


def test_scan_oversize_moves_foreign_to_tosort(idx: FileIndex, tmp_path: Path):
    """Plik ponad limit (obcy dla platformy) na TYM SAMYM woluminie ląduje OD
    RAZU w ToSort (rename, bez hashowania); mały ROM zostaje na miejscu."""
    plat = tmp_path / "roms" / "snes"
    tosort = tmp_path / "tosort"
    tosort.mkdir(parents=True)
    _write(plat / "mario.sfc", b"S" * 100)
    _write(plat / "obcy.iso", b"H" * 5000)      # za duży → obcy
    st = idx.scan(plat, max_size=1000, oversize_to=str(tosort))
    assert (plat / "mario.sfc").exists()          # ROM został
    assert not (plat / "obcy.iso").exists()       # przeniesiony
    assert (tosort / "obcy.iso").exists()         # w ToSort
    assert st.oversize_moved == 1
    assert idx.lookup(plat / "obcy.iso") is None  # nie zaindeksowany (bez hasha)


def test_scan_max_size_keeps_known_big_file(idx: FileIndex, tmp_path: Path):
    """Znany (już zindeksowany) duży plik NIE jest oznaczany jako brakujący, gdy
    kolejny skan ma niższy limit — zostaje w indeksie, po prostu nie hashowany."""
    root = tmp_path / "roms"
    big = root / "big.iso"
    _write(big, b"B" * 5000)
    idx.scan(root)                                 # bez limitu → zindeksowany
    assert idx.lookup(big) is not None
    st = idx.scan(root, max_size=1000)             # teraz z niskim limitem
    row = idx.lookup(big)
    assert row is not None and row["missing"] == 0  # nadal znany, nie „brak"
    assert st.missing == 0


def test_scan_parallel_matches_serial(tmp_path: Path):
    """Skan równoległy (workers>1) daje IDENTYCZNE sumy co serialny — zapis do
    SQLite w jednym wątku, hashowanie w puli."""
    import zipfile
    root = tmp_path / "roms"
    for i in range(12):
        _write(root / f"g{i}.bin", bytes([i]) * (1000 + i))
    with zipfile.ZipFile(root / "set.zip", "w") as zf:
        zf.writestr("a.sfc", b"A" * 500)
        zf.writestr("b.sfc", b"B" * 700)

    with FileIndex(tmp_path / "serial.sqlite3") as s:
        s.scan(root, workers=1)
        ser = {r["path"].rsplit(os.sep, 1)[-1]: (r["crc32"], r["md5"], r["sha1"])
               for r in s._db.execute("SELECT path,crc32,md5,sha1 FROM files")}
    with FileIndex(tmp_path / "par.sqlite3") as p:
        st = p.scan(root, workers=4)
        par = {r["path"].rsplit(os.sep, 1)[-1]: (r["crc32"], r["md5"], r["sha1"])
               for r in p._db.execute("SELECT path,crc32,md5,sha1 FROM files")}
        mem = p._db.execute("SELECT COUNT(*) FROM members").fetchone()[0]
    assert ser == par and len(par) == 13     # 12 binów + zip
    assert mem == 2                           # członkowie archiwum policzeni
    assert st.hashed == 13


def test_prune_ghosts_skips_scanned_roots(tmp_path: Path):
    """prune_ghosts POMIJA wpisy pod świeżo skanowanymi katalogami (skan już je
    obsłużył) i sprawdza tylko te SPOZA — PO KATALOGACH (nie per plik!): duch =
    zniknięty KATALOG/korzeń. Redukuje lexists z liczby PLIKÓW do liczby
    KATALOGÓW (na NAS 100k+ lexists per plik = cisza i minuty)."""
    scanned = tmp_path / "roms"
    gone = tmp_path / "old"
    _write(scanned / "a.bin", b"A" * 50)
    _write(gone / "b.bin", b"B" * 50)
    with FileIndex(tmp_path / "i.sqlite3") as fi:
        fi.scan(scanned)
        fi.scan(gone)
        (scanned / "a.bin").unlink()          # plik pod skanowanym korzeniem
        import shutil
        shutil.rmtree(gone)                   # CAŁY katalog 'old' znika (duch)
        # prune z pominięciem 'scanned' → a.bin NIE sprawdzony (zostaje 0),
        # katalog 'old' zniknął → b.bin (spoza) oznaczony jako duch
        n = fi.prune_ghosts(skip_roots=[str(scanned)])
        a = fi.lookup(scanned / "a.bin")
        b = fi.lookup(gone / "b.bin")
    assert a is not None and a["missing"] == 0      # pominięty (pod skan. root)
    assert b is not None and b["missing"] == 1      # katalog zniknął → duch
    assert n == 1


def test_prune_ghosts_dir_alive_keeps_entry(tmp_path: Path):
    """Sprawdzanie PO KATALOGACH: pojedynczy skasowany plik, którego KATALOG
    wciąż istnieje, NIE jest oznaczany jako duch przez prune_ghosts (złapie go
    skan tego katalogu, `_mark_missing`). To świadomy kompromis: unikamy lexists
    per plik na NAS."""
    scanned = tmp_path / "roms"
    other = tmp_path / "inne"
    _write(scanned / "a.bin", b"A" * 50)
    _write(other / "b.bin", b"B" * 50)
    _write(other / "c.bin", b"C" * 50)       # katalog 'inne' NIE znika
    with FileIndex(tmp_path / "i.sqlite3") as fi:
        fi.scan(scanned)
        fi.scan(other)
        (other / "b.bin").unlink()           # tylko plik, katalog zostaje
        n = fi.prune_ghosts(skip_roots=[str(scanned)])
        b = fi.lookup(other / "b.bin")
    assert b is not None and b["missing"] == 0      # katalog żyje → nie duch
    assert n == 0


def test_hash_file_cancel_aborts(tmp_path: Path):
    """hash_file sprawdza cancel co blok — „Przerwij" działa też w środku pliku."""
    import threading

    from chd_buddy.core.fileindex import HashAborted, hash_file
    f = tmp_path / "big.bin"
    f.write_bytes(b"X" * 10000)
    ev = threading.Event()
    ev.set()
    with pytest.raises(HashAborted):
        hash_file(f, cancel=ev)


def test_scan_parallel_reports_slots(tmp_path: Path):
    """Skan równoległy raportuje postęp per SLOT (0..workers-1) i zwalnia je
    (total<0) — GUI pokazuje po pasku na każdy równolegle liczony plik."""
    root = tmp_path / "roms"
    for i in range(6):
        _write(root / f"g{i}.bin", bytes([i]) * 3000)
    calls: list = []
    with FileIndex(tmp_path / "i.sqlite3") as fi:
        fi.scan(root, workers=3,
                slot_progress=lambda s, d, t, n: calls.append((s, t, n)))
    assert calls
    assert any(t < 0 for _s, t, _n in calls)          # sloty zwalniane
    assert all(0 <= s < 3 for s, _t, _n in calls)     # sloty w zakresie 0..2


def test_storage_kind_override_and_workers():
    from chd_buddy.core.storage import storage_kind, workers_for_kind
    ov = {r"Z:\ROMS": "nas", r"D:\roms": "ssd"}
    assert storage_kind(r"Z:\ROMS\ps2", ov) == "nas"      # prefiks
    assert storage_kind(r"D:\roms\snes", ov) == "ssd"
    assert workers_for_kind("nas", 8, 4, 1) == 8
    assert workers_for_kind("ssd", 8, 4, 1) == 4
    assert workers_for_kind("hdd", 8, 4, 1) == 1          # HDD zawsze 1


def test_scan_skips_temp_artifacts(idx: FileIndex, tmp_path: Path):
    """Żywe pliki tymczasowe naprawy/ekstrakcji nie trafiają do indeksu
    (regresja: dry-run planował rename .rtcheck.img trwającego retype'u)."""
    root = tmp_path / "roms"
    _write(root / "gra.iso", b"OK" * 50)
    _write(root / "chdbuddy_ab12" / "gra.chd.rtcheck.img", b"TMP" * 50)
    _write(root / "inne.rtcheck.img", b"TMP2" * 50)
    _write(root / "chdbuddy_tmp_3.lnk", b"L")
    st = idx.scan(root)
    assert st.seen == 1 and st.hashed == 1
    assert idx.lookup(root / "gra.iso") is not None
    assert idx.lookup(root / "inne.rtcheck.img") is None
    assert idx.lookup(root / "chdbuddy_ab12" / "gra.chd.rtcheck.img") is None


def test_find_sha1_and_duplicates(idx: FileIndex, tmp_path: Path):
    root = tmp_path / "roms"
    _write(root / "dat_a" / "same.iso", b"XYZ" * 1000)
    _write(root / "dat_b" / "kopia.iso", b"XYZ" * 1000)
    _write(root / "dat_a" / "inny.iso", b"QQQ" * 1000)
    idx.scan(root)

    _, _, sha1 = hash_file(root / "dat_a" / "same.iso")
    hits = idx.find_sha1(sha1)
    assert len(hits) == 2

    groups = idx.duplicate_groups()
    assert len(groups) == 1
    assert len(groups[0].paths) == 2


# --- linker: mirror -------------------------------------------------------------

def test_mirror_tree_sync_and_stale(tmp_path: Path):
    if not _can_symlink(tmp_path):
        pytest.skip("brak uprawnień do symlinków (tryb dewelopera/admin)")
    src = tmp_path / "server"
    dst = tmp_path / "retrobat"
    _write(src / "PS2" / "Gra (Disc 1).chd", b"a")
    _write(src / "PS2" / "Gra (Disc 2).chd", b"b")
    _write(src / "PS1" / "Inna.chd", b"c")
    (src / "PS2" / "images").mkdir()

    st = mirror_tree(src, dst)
    assert st.created == 3
    assert is_link(dst / "PS2" / "Gra (Disc 1).chd")
    assert (dst / "PS2" / "Gra (Disc 1).chd").read_bytes() == b"a"
    # wykluczone katalogi nie są linkowane
    assert not (dst / "PS2" / "images").exists()

    # zwykły plik użytkownika w celu jest nietykalny
    normal = dst / "PS2" / "notatki.txt"
    normal.write_text("moje", encoding="utf-8")
    # plik znika ze źródła => jego link znika przy sync
    (src / "PS2" / "Gra (Disc 2).chd").unlink()
    st2 = mirror_tree(src, dst)
    assert st2.removed_stale == 1
    assert not (dst / "PS2" / "Gra (Disc 2).chd").exists()
    assert normal.read_text(encoding="utf-8") == "moje"

    # sync jest idempotentny
    st3 = mirror_tree(src, dst)
    assert st3.created == 0
    assert st3.skipped_existing == 2


def test_mirror_dry_run_changes_nothing(tmp_path: Path):
    src = tmp_path / "server"
    dst = tmp_path / "retrobat"
    _write(src / "PS2" / "Gra.chd", b"a")
    st = mirror_tree(src, dst, dry_run=True)
    assert st.created == 1
    assert not dst.exists()


def test_rename_carries_archive_members(tmp_path: Path):
    """Po przeniesieniu ZIP-a `index.rename` MUSI przenieść też członków —
    inaczej następny skan wypakowywałby całą zawartość od nowa (wolny „skan po
    fix", choć plik ruszył sam program). Regresja: rename ruszał tylko `files`."""
    import zipfile
    src = tmp_path / "src"; src.mkdir()
    zp = src / "Gra (USA).zip"
    data = b"ROM-KARTRIDZ" * 200
    with zipfile.ZipFile(zp, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("Gra (USA).nes", data)
    idx = FileIndex(tmp_path / "idx.sqlite3")
    idx.scan(src)                                  # zaindeksuj plik + członków
    mem = idx.members_of(zp)
    assert mem and mem[0]["sha1"], "skan nie zapisał członków z SHA-1"

    # symulacja przenosin do kolekcji (rebuilder woła os.replace + index.rename)
    dst_dir = tmp_path / "roms" / "NES"; dst_dir.mkdir(parents=True)
    dst = dst_dir / "Gra (USA).zip"
    os.replace(zp, dst)                            # ten sam wolumin → mtime zachowany
    idx.rename(zp, dst)

    # członkowie POSZLI za plikiem; brak osieroconych pod starą ścieżką
    assert [dict(r) for r in idx.members_of(dst)], "członkowie nie przeniesieni"
    assert not idx.members_of(zp), "osieroceni członkowie pod starą ścieżką"
    # wpis pliku aktualny (mtime = plik na dysku) → skan uzna za świeży
    row = idx.lookup(dst)
    assert row is not None and row["mtime_ns"] == os.lstat(dst).st_mtime_ns
    assert row["sha1"]                             # sumy zachowane (bez re-hashu)

    # PONOWNY skan: plik świeży, członkowie z SHA-1 → NIE re-indeksuje
    before = [(r["name"], r["sha1"]) for r in idx.members_of(dst)]
    stats = idx.scan(tmp_path / "roms")
    after = [(r["name"], r["sha1"]) for r in idx.members_of(dst)]
    assert before == after                         # członkowie nietknięci


def test_scan_skip_dirs_not_rewalked_nor_missing(idx: FileIndex, tmp_path: Path):
    """skip_dirs: skan gołego rodzica NIE schodzi w poddrzewo już przeskanowane
    osobno (Faza 1) i NIE oznacza jego plików jako brakujące — pokrycie reszty
    rodzica zostaje. Odwzorowanie dwufazowego skanu, gdzie rodzic (No-Intro)
    zawiera katalogi platform przeskanowane wcześniej priorytetowo."""
    parent = tmp_path / "No-Intro"
    sub = parent / "Apple - II (A2R)"        # przeskanowane osobno w Fazie 1
    other = parent / "Bandai - WonderSwan"   # tylko w rodzicu (Faza 2)
    _write(sub / "a.zip", b"A" * 64)
    _write(sub / "b.zip", b"B" * 64)
    _write(other / "c.zip", b"C" * 64)

    st1 = idx.scan(sub)                        # Faza 1
    assert st1.seen == 2

    st2 = idx.scan(parent, skip_dirs=[sub])    # Faza 2 z pominięciem poddrzewa
    assert st2.seen == 1, "rodzic wszedł ponownie w poddrzewo Fazy 1"
    assert st2.missing == 0
    for p in (sub / "a.zip", sub / "b.zip", other / "c.zip"):
        row = idx.lookup(p)
        assert row is not None and row["missing"] == 0, p

    # skasowany plik POZA poddrzewem → prawidłowo missing
    (other / "c.zip").unlink()
    st3 = idx.scan(parent, skip_dirs=[sub])
    assert st3.missing == 1
    assert idx.lookup(other / "c.zip")["missing"] == 1
    # skasowany plik W poddrzewie NIE jest degradowany przez skan rodzica
    (sub / "a.zip").unlink()
    idx.scan(parent, skip_dirs=[sub])
    assert idx.lookup(sub / "a.zip")["missing"] == 0, \
        "skan rodzica z pominięciem nie może oznaczać plików poddrzewa jako brak"



def test_scan_stores_chd_header_and_backfills_once(tmp_path):
    """Skan zapisuje układ z nagłówka CHD (liczba ścieżek CD, typ kontenera)
    z TEGO SAMEGO odczytu co profil zawartości; istniejący wpis bez nagłówka
    dostaje go przy następnym skanie — tylko raz."""
    from chd_buddy.core.fileindex import FileIndex
    root = tmp_path / "psx"
    root.mkdir()
    (root / "G.chd").write_bytes(b"CHD" * 10)
    calls: list = []

    def old_prober(p):
        calls.append(p.name)
        return "d" * 40                     # stary próbnik: sam SHA-1

    def new_prober(p):
        calls.append(p.name)
        return ("d" * 40, 3, 1)
    idx = FileIndex(tmp_path / "idx.sqlite3")
    idx.scan(root, chd_prober=old_prober)
    assert idx.chd_header(root / "G.chd") == (-1, -1)
    idx.scan(root, chd_prober=new_prober)           # backfill nagłówka
    assert idx.chd_header(root / "G.chd") == (3, 1)
    calls.clear()
    idx.scan(root, chd_prober=new_prober)           # już znany → bez odczytu
    assert calls == []


def test_scan_hardlinked_zip_borrows_members_without_opening(tmp_path, monkeypatch):
    """Hardlink-zip z sumami, ale BEZ członków w indeksie (linki z naprawy
    0.6.81 przed poprawką): skan bierze członków z bliźniaka (ta sama suma
    całego pliku), NIE otwiera zipa na NAS."""
    import zipfile
    from chd_buddy.core import fileindex as fi
    a = tmp_path / "ROMS" / "gra.zip"; a.parent.mkdir()
    with zipfile.ZipFile(a, "w") as z:
        z.writestr("gra.nes", b"DANE" * 500)
    b = tmp_path / "No-intro" / "gra.zip"; b.parent.mkdir()
    os.link(a, b)
    with FileIndex(tmp_path / "idx.sqlite3") as idx:
        idx.scan(tmp_path / "ROMS", full=True)
        row = idx.lookup(a)
        idx.record_file(b, row["crc32"], row["md5"], row["sha1"])   # bez członków
        assert not idx._db.execute("SELECT 1 FROM members WHERE archive=?",
                                   (str(b),)).fetchone()

        def boom(*a_, **k):
            raise AssertionError("skan nie może otwierać zipa-bliźniaka")
        monkeypatch.setattr(fi.FileIndex, "_index_members", staticmethod(boom))
        st = idx.scan(tmp_path / "No-intro")
        assert st.unchanged == 1 and st.hashed == 0
        names = [r[0] for r in idx._db.execute(
            "SELECT name FROM members WHERE archive=?", (str(b),))]
        assert names == ["gra.nes"]


def test_scan_new_hardlink_path_adopted_without_reading(tmp_path, monkeypatch):
    """Nowa ścieżka będąca hardlinkiem znanego pliku (np. po zmianie katalogów
    DAT-ów) — sumy przejęte po identyfikatorze pliku, bez czytania danych."""
    from chd_buddy.core import fileindex as fi
    a = tmp_path / "ROMS" / "gra.bin"; a.parent.mkdir()
    a.write_bytes(b"X" * 5000)
    with FileIndex(tmp_path / "idx.sqlite3") as idx:
        idx.scan(tmp_path / "ROMS", full=True)
        b = tmp_path / "Nowy katalog" / "inna nazwa.bin"; b.parent.mkdir()
        os.link(a, b)

        def boom(*a_, **k):
            raise AssertionError("skan nie może czytać hardlinku znanego pliku")
        monkeypatch.setattr(fi, "hash_file", boom)
        st = idx.scan(tmp_path / "Nowy katalog")
        assert st.adopted == 1 and st.hashed == 0
        r = idx.lookup(b)
        assert r["sha1"] == idx.lookup(a)["sha1"] and r["link_of"]
        # zwykła KOPIA (inny plik fizyczny) — liczona normalnie, nie przejmowana
        c = tmp_path / "Nowy katalog" / "kopia.bin"; c.write_bytes(b"X" * 5000)
        os.utime(c, ns=(a.stat().st_atime_ns, a.stat().st_mtime_ns))
        monkeypatch.undo()
        st2 = idx.scan(tmp_path / "Nowy katalog")
        assert st2.hashed == 1


def test_members_survive_when_hardlink_target_disappears(tmp_path, monkeypatch):
    """Hardlink bez członków w indeksie, a jego cel ZNIKA: (1) usunięty przez
    program (remove_path) — członkowie przechodzą na bliźniaka; (2) zniknął
    poza programem (wpis missing=1) — skan pożycza członków z brakującego
    wpisu. W obu razach bliźniak NIE jest otwierany na NAS."""
    import zipfile
    from chd_buddy.core import fileindex as fi
    for mode in ("remove_path", "missing"):
        d = tmp_path / mode
        a = d / "ROMS" / "gra.zip"; a.parent.mkdir(parents=True)
        with zipfile.ZipFile(a, "w") as z:
            z.writestr("gra.nes", b"DANE" * 500)
        b = d / "No-intro" / "gra inna nazwa.zip"; b.parent.mkdir()
        os.link(a, b)
        with FileIndex(d / "idx.sqlite3") as idx:
            idx.scan(d / "ROMS", full=True)
            row = idx.lookup(a)
            idx.record_file(b, row["crc32"], row["md5"], row["sha1"])   # bez członków
            if mode == "remove_path":
                os.unlink(a); idx.remove_path(a)
            else:
                os.unlink(a); idx.scan(d / "ROMS")                    # a → missing
            monkeypatch.setattr(fi.FileIndex, "_index_members",
                                staticmethod(lambda *a_, **k: (_ for _ in ()).throw(
                                    AssertionError("nie wolno otwierać zipa"))))
            idx.scan(d / "No-intro")
            names = [r[0] for r in idx._db.execute(
                "SELECT name FROM members WHERE archive=?", (str(b),))]
            assert names == ["gra.nes"], mode
            monkeypatch.undo()


def test_symlinks_converted_to_hardlinks_broken_removed(tmp_path):
    """Kolekcja ma mieć wyłącznie hardlinki: znany symlink z istniejącym celem
    na tym samym woluminie → hardlink (+ wpis w indeksie z danymi celu),
    zerwany symlink → usunięty. Plik docelowy nietknięty."""
    import pytest
    from chd_buddy.core.linker import remove_broken_links, same_file, is_link
    root = tmp_path / "roms"
    a = root / "ROMS" / "gra.bin"; a.parent.mkdir(parents=True)
    a.write_bytes(b"DANE" * 300)
    s = root / "1G1R" / "gra.bin"; s.parent.mkdir()
    b = root / "1G1R" / "zerwany.bin"
    try:
        os.symlink(a, s); os.symlink(root / "ROMS" / "nie_ma.bin", b)
    except OSError:
        pytest.skip("brak uprawnień do symlinków")
    with FileIndex(tmp_path / "idx.sqlite3") as idx:
        idx.scan(root, full=True)
        assert idx.lookup(s)["is_link"] == 1
        n = remove_broken_links([root], index=idx, log=lambda m: None)
        assert n == 1 and not os.path.lexists(b)
        assert not is_link(s) and same_file(s, a) and s.read_bytes() == a.read_bytes()
        r = idx.lookup(s)
        assert r is not None and r["is_link"] == 0 and r["sha1"] == idx.lookup(a)["sha1"]
    assert a.read_bytes() == b"DANE" * 300


def test_symlink_conversion_logic_without_privilege(tmp_path, monkeypatch):
    """Ta sama logika bez uprawnień do symlinków: „symlink" symulowany
    (wpis is_link w indeksie + podmienione link_target/remove_link)."""
    from chd_buddy.core import linker
    root = tmp_path / "roms"
    a = root / "ROMS" / "gra.bin"; a.parent.mkdir(parents=True)
    a.write_bytes(b"DANE" * 300)
    s = root / "1G1R" / "gra.bin"; s.parent.mkdir(); s.write_bytes(b"")
    b = root / "1G1R" / "zerwany.bin"; b.write_bytes(b"")
    targets = {os.path.normcase(str(s)): str(a),
               os.path.normcase(str(b)): str(root / "ROMS" / "nie_ma.bin")}
    monkeypatch.setattr(linker, "link_target",
                        lambda p: targets.get(os.path.normcase(str(p))))
    monkeypatch.setattr(linker, "remove_link",
                        lambda p: (os.unlink(p), True)[1])
    with FileIndex(tmp_path / "idx.sqlite3") as idx:
        idx.scan(root / "ROMS", full=True)
        for p in (s, b):
            idx._db.execute("INSERT INTO files(path, size, mtime_ns, is_link, "
                            "missing, scanned_at) VALUES (?, 0, 0, 1, 0, '')",
                            (str(p),))
        idx._db.commit()
        n = linker.remove_broken_links([root], index=idx, log=lambda m: None)
        assert n == 1 and not b.exists()
        assert linker.same_file(s, a) and s.read_bytes() == a.read_bytes()
        r = idx.lookup(s)
        assert r["is_link"] == 0 and r["sha1"] == idx.lookup(a)["sha1"]


def test_hardlink_chd_keeps_probe_and_scan_does_not_run_chdman(tmp_path):
    """Hardlink CHD dziedziczy CAŁĄ wiedzę o treści (profil, układ ścieżek,
    kontener); skan nie woła chdman na NAS dla świeżych linków — dawniej
    record_hardlink gubił cd_tracks/layout_ok/bad_container i skan sondował
    1344 CHD PS1/PS2 pojedynczo (29.09)."""
    a = tmp_path / "ROMS" / "gra.chd"; a.parent.mkdir()
    a.write_bytes(b"CHD" * 1000)
    b = tmp_path / "REDUMP" / "gra.chd"; b.parent.mkdir()
    calls = []

    def prober(p):
        calls.append(str(p))
        return "d" * 40
    with FileIndex(tmp_path / "idx.sqlite3") as idx:
        idx.scan(tmp_path / "ROMS", full=True)
        idx._db.execute("UPDATE files SET data_sha1=?, cd_tracks=3, cd_typed=1, "
                        "layout_ok=1, bad_container=0 WHERE path=?",
                        ("d" * 40, str(a)))
        idx._db.commit()
        os.link(a, b)
        idx.record_hardlink(b, a)
        r = idx.lookup(b)
        assert (r["data_sha1"], r["cd_tracks"], r["cd_typed"], r["layout_ok"],
                r["bad_container"]) == ("d" * 40, 3, 1, 1, 0)
        # stary wpis bez sondy (linki sprzed poprawki) → skan pożycza od bliźniaka
        idx._db.execute("UPDATE files SET cd_tracks=-1, cd_typed=-1, layout_ok=-1, "
                        "bad_container=-1 WHERE path=?", (str(b),))
        idx._db.commit()
        st = idx.scan(tmp_path / "REDUMP", chd_prober=prober)
        assert st.hashed == 0 and calls == []
        r = idx.lookup(b)
        assert (r["cd_tracks"], r["layout_ok"], r["bad_container"]) == (3, 1, 0)


def test_parallel_walk_same_as_serial(tmp_path):
    """Równoległe listowanie katalogów (NAS) daje DOKŁADNIE te same wpisy co
    szeregowe: pomija katalogi z skip_dirs i pliki tymczasowe kombajnu; skan
    równoległy zapisuje ten sam indeks."""
    from chd_buddy.core.fileindex import _walk
    root = tmp_path / "R"
    for i in range(30):
        d = root / f"gra{i}" / "sub"
        d.mkdir(parents=True)
        (d.parent / f"gra{i}.cue").write_text("c")
        (d / f"t{i}.bin").write_bytes(b"x" * i)
    (root / "gra0" / "x.chdbuddy_move_tmp").write_bytes(b"t")
    skip = {os.path.normcase(str(root / "gra5"))}
    ser = sorted(str(p) for p, _, _ in _walk(root, skip, None, 1))
    par = sorted(str(p) for p, _, _ in _walk(root, skip, None, 8))
    assert ser == par and len(ser) == 58
    assert not any("chdbuddy_move_tmp" in p for p in par)
    with FileIndex(tmp_path / "a.sqlite3") as a, \
            FileIndex(tmp_path / "b.sqlite3") as b:
        a.scan(root, workers=1)
        st = b.scan(root, workers=8)
        q = "SELECT path, sha1 FROM files ORDER BY path"
        assert ([tuple(r) for r in a._db.execute(q)]
                == [tuple(r) for r in b._db.execute(q)])
        assert st.seen == 60


def test_deep_probe_uses_twin_knowledge_no_chdman(tmp_path):
    """Faza sondy CHD (po skanie) NIE pyta chdman o hardlink/kopię, której
    treść indeks zna od bliźniaka — dawniej poprawiony był tylko skan, a
    sonda mieliła 2942 hardlinki REDUMP (3DO/PS1/Saturn/DC) po NAS (29.09)."""
    from chd_buddy.core.matcher import deep_probe_chds
    a = tmp_path / "ROMS" / "gra.chd"; a.parent.mkdir()
    a.write_bytes(b"CHD" * 1000)
    b = tmp_path / "REDUMP" / "gra.chd"; b.parent.mkdir()
    os.link(a, b)

    class NoChd:
        def info(self, p):
            raise AssertionError(f"chdman info na {p} — bliźniak zna wynik")
    with FileIndex(tmp_path / "idx.sqlite3") as idx:
        idx.scan(tmp_path / "ROMS", full=True)
        idx._db.execute("UPDATE files SET data_sha1=?, bad_container=0, "
                        "cd_tracks=4, cd_typed=1, layout_ok=1, chd_sha1=? "
                        "WHERE path=?", ("e" * 40, "f" * 40, str(a)))
        idx._db.commit()
        r = idx.lookup(a)
        idx.record_file(b, r["crc32"], r["md5"], r["sha1"])
        # symulacja starego wpisu linku: nic nie wie o sondzie
        idx._db.execute("UPDATE files SET data_sha1='', bad_container=-1, "
                        "cd_tracks=-1, cd_typed=-1, layout_ok=-1 WHERE path=?",
                        (str(b),))
        idx._db.commit()
        deep_probe_chds(idx, [], NoChd(), roots=[tmp_path / "REDUMP"],
                        workers=4)
        r = idx.lookup(b)
        assert (r["data_sha1"], r["bad_container"], r["cd_tracks"],
                r["layout_ok"], r["chd_sha1"]) == ("e" * 40, 0, 4, 1, "f" * 40)
        assert idx.fill_from_twins() == 0      # nic już do uzupełnienia


def test_in_place_replacement_relinks_hardlinks(tmp_path):
    """Podmiana pliku W MIEJSCU (przepakowanie ZIP, odbudowa CHD) tworzy NOWY
    plik — jego dawne hardlinki (dzieci) wskazywałyby starą treść. Wspólne
    hardlink_twins (przed) + relink_twins (po) przepinają je na nowy plik i
    zapisują indeks bez NAS."""
    from chd_buddy.core.linker import hardlink_twins, relink_twins, same_file
    from chd_buddy.core.fileindex import hash_file
    a = tmp_path / "ROMS" / "gra.zip"; a.parent.mkdir()
    a.write_bytes(b"STARA" * 500)
    b = tmp_path / "1G1R" / "gra.zip"; b.parent.mkdir()
    c = tmp_path / "inna" / "gra.zip"; c.parent.mkdir()
    os.link(a, b)
    c.write_bytes(b"STARA" * 500)                   # osobna kopia, NIE hardlink
    with FileIndex(tmp_path / "idx.sqlite3") as idx:
        idx.scan(tmp_path, full=True)
        twins = hardlink_twins(a, idx)
        assert [os.path.normcase(t) for t in twins] == [os.path.normcase(str(b))]
        new = tmp_path / "nowa.tmp"; new.write_bytes(b"NOWA" * 700)
        os.replace(new, a)                          # podmiana w miejscu
        idx.record_file(a, *hash_file(a))
        assert not same_file(b, a)
        assert relink_twins(a, twins, idx) == 1
        assert same_file(b, a) and b.read_bytes() == b"NOWA" * 700
        assert idx.lookup(b)["sha1"] == idx.lookup(a)["sha1"]
        assert c.read_bytes() == b"STARA" * 500      # cudza kopia nietknięta


def test_atomic_write_backup_never_empty(tmp_path, monkeypatch):
    """Przerwanie w trakcie robienia kopii `.bak` nie może jej wyzerować
    (30.09: `_reguly.json.bak` = 0 B po zamknięciu programu w trakcie zapisu)."""
    import shutil
    from chd_buddy.core import fileops
    p = tmp_path / "_reguly.json"
    fileops.atomic_write_text(p, '{"a": 1}', backup=True)
    fileops.atomic_write_text(p, '{"a": 2}', backup=True)
    assert (tmp_path / "_reguly.json.bak").read_text() == '{"a": 1}'

    def boom(src, dst, *a, **k):            # przerwanie W TRAKCIE kopiowania
        open(dst, "w").close()
        raise OSError("przerwane")
    monkeypatch.setattr(shutil, "copy2", boom)
    fileops.atomic_write_text(p, '{"a": 3}', backup=True)
    assert (tmp_path / "_reguly.json.bak").read_text() == '{"a": 1}'   # stara, pełna
    assert p.read_text() == '{"a": 3}'


def test_deep_probe_reads_header_once_per_content(tmp_path):
    """Pierwszy skan po 0.6.90: `chd_sha1` nie ma NIKT — sonda czytała nagłówek
    KAŻDEGO hardlinka (>15 000 zamiast ~5700). Jedna treść = jeden odczyt,
    reszta dostaje wynik od bliźniaka."""
    from types import SimpleNamespace
    from chd_buddy.core.matcher import deep_probe_chds
    a = tmp_path / "ROMS" / "g.chd"; a.parent.mkdir()
    a.write_bytes(b"CHD" * 500)
    links = [tmp_path / d / "g.chd" for d in ("REDUMP", "1G1R")]
    for l in links:
        l.parent.mkdir()
        os.link(a, l)
    calls: list = []

    class OneChd:
        def info(self, p):
            calls.append(str(p))
            return SimpleNamespace(sha1="ab" * 20, data_sha1="")
    with FileIndex(tmp_path / "idx.sqlite3") as idx:
        idx.scan(tmp_path, full=True)
        idx._db.execute("UPDATE files SET data_sha1='cd', bad_container=0")
        idx._db.commit()
        deep_probe_chds(idx, [], OneChd(), roots=[tmp_path], workers=4)
        assert len(calls) == 1, calls
        got = [r["chd_sha1"] for r in idx._db.execute(
            "SELECT chd_sha1 FROM files WHERE path LIKE '%.chd'")]
        assert got == ["ab" * 20] * 3
