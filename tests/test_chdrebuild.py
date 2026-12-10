"""Testy równoległej odbudowy kontenerów CHD (rebuild_bad_chds przez StagePipeline).

Atrapy zastępują chdman/fixer/scratch — sprawdzamy ORKIESTRACJĘ: równoległość,
finalize/indeks TYLKO w wątku właściciela (SQLite jednowątkowe), łagodne
przerwanie (pre-set cancel = nic nie ruszone)."""
from __future__ import annotations

import threading
import types
from pathlib import Path

from chd_buddy.core import chdrebuild, fileindex, fixer, ramdisk
from chd_buddy.core.models import MediaType


def test_scratch_tmp_never_falls_back_to_nas(tmp_path, monkeypatch):
    """Scratch odbudowy: RAM-dysk gdy się mieści; gdy NIE (i brak lokalnego
    fallbacku) → None (POMIŃ), NIGDY „obok pliku" na NAS. Regresja: scratch DVD
    na SMB zwieszał potok i sypał createdvd kod 1."""
    from chd_buddy.core import chdrebuild, ramdisk, scratch
    logs: list = []
    # RAM-dysk istnieje, ale ma za mało miejsca na potrzebę
    ram = tmp_path / "ram"; ram.mkdir()
    monkeypatch.setattr(ramdisk, "active_root", lambda: ram)
    monkeypatch.setattr(scratch, "_free", lambda p: 1 * 1024**3)
    # plik „na NAS" (obok pliku) — nie wolno tam spaść
    nas = tmp_path / "nas"; nas.mkdir()
    chd = nas / "Gra.chd"; chd.write_bytes(b"x")
    out = chdrebuild._scratch_tmp(chd, need=20 * 1024**3,
                                  log=logs.append, fallback=None)
    assert out is None                                  # POMINIĘTE, nie NAS
    assert any("POMIJAM" in m for m in logs)
    assert not any(str(nas) in m and "obok" in m.lower() for m in logs)


class _Rom:
    def __init__(self, name, sha1, size):
        self.name, self.sha1, self.size = name, sha1, size


class _Game:
    def __init__(self, name, roms, media):
        self.name, self.roms, self.media = name, roms, media

    @property
    def data_roms(self):
        return [r for r in self.roms
                if not r.name.lower().endswith((".cue", ".gdi", ".toc"))]


class _Entry:
    def __init__(self, target_dir, games):
        self.target_dir, self.games = target_dir, games

    def load(self):
        return self


class _Chd:                                    # tylko .info() jest używane w pre-checku
    def info(self, path):
        return types.SimpleNamespace(is_cd_typed=True, metadata_tags=[])


class _RecIndex:
    def __init__(self):
        self.calls: list = []
        self.threads: set = set()

    def record_file(self, p, crc, md5, sha1):
        self.calls.append(("record", str(p)))
        self.threads.add(threading.get_ident())

    def set_data_sha1(self, p, v):
        self.calls.append(("data_sha1", str(p)))
        self.threads.add(threading.get_ident())

    def set_bad_container(self, p, v):
        self.calls.append(("bad_container", str(p), v))
        self.threads.add(threading.get_ident())

    def all_under(self, root):
        # jak prawdziwy indeks po skanie: fizyczne pliki pod katalogiem
        from pathlib import Path as _P
        r = _P(root)
        return ([{"path": str(p)} for p in r.rglob("*") if p.is_file()]
                if r.is_dir() else [])

    def identified_chds_under(self, root):
        # jak prawdziwy indeks po skanie: CHD z ustalonym odciskiem TREŚCI
        # (0.7.09: CHD gry w katalogu docelowym wybierany po treści)
        from pathlib import Path as _P
        r = _P(root)
        return ([{"path": str(p), "data_sha1": _PROFILES[str(p)]}
                 for p in r.rglob("*.chd") if str(p) in _PROFILES]
                if r.is_dir() else [])


_PROFILES: dict = {}               # ścieżka CHD → odcisk treści (fałszywy indeks)


def _prof(game) -> str:
    from chd_buddy.core.datfile import game_profile
    return game_profile(game.data_roms)


def _settings():
    return types.SimpleNamespace(compression_preset="default", convert_workers=4,
                                 scratch_dir="", chdman_path=None, threads=4)


def _patch_fakes(tmp_path, monkeypatch, build_threads):
    ram = tmp_path / "ram"
    ram.mkdir(exist_ok=True)
    monkeypatch.setattr(ramdisk, "active_root", lambda: ram)

    def fake_scratch(chd_path, need, log, fallback=None):
        d = tmp_path / ("scr_" + chd_path.stem)
        d.mkdir(parents=True, exist_ok=True)
        return d
    monkeypatch.setattr(chdrebuild, "_scratch_tmp", fake_scratch)

    def fake_prep_dvd(chd_path, game_name, iso_rom, tmp, chd, log, dp, local=None):
        split = tmp / "split"
        split.mkdir(exist_ok=True)
        iso = split / iso_rom.name
        iso.write_bytes(b"ISO")
        return iso, ""
    monkeypatch.setattr(chdrebuild, "_prep_dvd", fake_prep_dvd)

    def fake_create(chd, src, media, dst_dir, settings, compression=None,
                    log=None, cancel_event=None, on_progress=None, **kw):
        build_threads.append(threading.get_ident())
        (Path(dst_dir) / (Path(src).stem + ".chd")).write_bytes(b"CHD")
        return types.SimpleNamespace(ok=True, message="", dst=None)
    monkeypatch.setattr(fixer, "create_from_source", fake_create)

    def fake_place(new, dst, detail=None):
        Path(dst).parent.mkdir(parents=True, exist_ok=True)
        Path(dst).write_bytes(Path(new).read_bytes())
    monkeypatch.setattr(chdrebuild, "_place_final", fake_place)
    monkeypatch.setattr(fileindex, "hash_file", lambda p, **kw: ("crc", "md5", "s1"))


def _make_entry(tmp_path, n=4):
    tdir = tmp_path / "ps2"
    tdir.mkdir(exist_ok=True)
    games = []
    for i in range(n):
        iso = _Rom(f"Game{i}.iso", f"{i:040x}", 100)
        games.append(_Game(f"Game{i}", [iso], MediaType.DVD))
        (tdir / f"Game{i}.chd").write_bytes(b"OLD")
        _PROFILES[str(tdir / f"Game{i}.chd")] = f"{i:040x}"
    return _Entry(tdir, games), tdir


def test_rebuild_pipeline_parallel_owner_finalize(tmp_path, monkeypatch):
    build_threads: list = []
    _patch_fakes(tmp_path, monkeypatch, build_threads)
    entry, tdir = _make_entry(tmp_path, 4)
    idx = _RecIndex()

    st = chdrebuild.rebuild_bad_chds([entry], lib=None, chd=_Chd(),
                                     settings=_settings(), index=idx,
                                     dry_run=False)

    assert st.rebuilt == 4 and st.errors == 0
    # nowe kontenery podmienione
    for i in range(4):
        assert (tdir / f"Game{i}.chd").read_bytes() == b"CHD"
    # BUILD biegł na wątkach ROBOCZYCH (nie właściciela) → równolegle
    assert build_threads
    assert all(t != threading.get_ident() for t in build_threads)
    # INDEKS (finalize) dotknięty WYŁĄCZNIE w wątku właściciela (SQLite 1-wątek)
    assert idx.threads == {threading.get_ident()}
    # flaga bad_container wyzerowana dla każdej gry
    assert sum(1 for c in idx.calls
               if c[0] == "bad_container" and c[2] == 0) == 4


def test_rebuild_preset_cancel_feeds_nothing(tmp_path, monkeypatch):
    """Przerwanie PRZED startem = właściciel nie podaje żadnego zadania; żaden
    plik nie ruszony (łagodne: stop feedu, a nie ubijanie w locie)."""
    build_threads: list = []
    _patch_fakes(tmp_path, monkeypatch, build_threads)
    entry, tdir = _make_entry(tmp_path, 3)
    idx = _RecIndex()
    cancel = threading.Event()
    cancel.set()

    st = chdrebuild.rebuild_bad_chds([entry], lib=None, chd=_Chd(),
                                     settings=_settings(), index=idx,
                                     dry_run=False, cancel=cancel)

    assert st.rebuilt == 0
    assert build_threads == []
    for i in range(3):
        assert (tdir / f"Game{i}.chd").read_bytes() == b"OLD"   # nietknięte


def test_cd_layout_ok_skipped_without_reading_header(tmp_path, monkeypatch):
    """Gra CD z układem ścieżek już POTWIERDZONYM (layout_ok=1 w indeksie) jest
    pomijana BEZ czytania nagłówka z NAS; niesprawdzona jest sprawdzana, a po
    potwierdzeniu dostaje layout_ok=1 (kolejny przebieg ją pominie). Regresja:
    każda odbudowa czytała setki nagłówków PSX/Saturn/Dreamcast z NAS."""
    from chd_buddy.core.fileindex import FileIndex
    tdir = tmp_path / "psx"
    tdir.mkdir()
    games = []
    for i in range(2):
        roms = [_Rom(f"G{i} (Track 1).bin", f"{i:039x}a", 10),
                _Rom(f"G{i} (Track 2).bin", f"{i:039x}b", 10),
                _Rom(f"G{i}.cue", f"{i:039x}c", 1)]
        games.append(_Game(f"G{i}", roms, MediaType.CD))
        (tdir / f"G{i}.chd").write_bytes(b"CHD")
    entry = _Entry(tdir, games)
    idx = FileIndex(tmp_path / "idx.sqlite3")
    for i in range(2):
        idx.record_file(tdir / f"G{i}.chd", "c", "m", "s")
        idx.set_data_sha1(tdir / f"G{i}.chd", _prof(games[i]))
    idx.set_layout_ok(tdir / "G0.chd", 1)            # G0 już potwierdzona

    probed: list = []

    def fake_tracks(chd, path):
        probed.append(Path(path).name)
        return 2                                     # układ zgodny z DAT
    monkeypatch.setattr(chdrebuild, "_chd_cd_tracks", fake_tracks)
    logs: list = []
    # realna naprawa: niepotwierdzony G1 (nagłówek nieznany w indeksie) jest
    # sprawdzany odczytem; podgląd nagłówków nie czyta (osobny test)
    st = chdrebuild.rebuild_bad_chds([entry], lib=None, chd=_Chd(),
                                     settings=_settings(), index=idx,
                                     dry_run=False, log=logs.append)
    assert probed == ["G1.chd"]                      # G0 bez czytania nagłówka
    assert st.rebuilt == 0 and st.ok_layout == 2
    assert idx.lookup(tdir / "G1.chd")["layout_ok"] == 1   # zapamiętane
    assert any("do SPRAWDZENIA" in m and "1 już potwierdzonych" in m
               for m in logs)
    # zmiana pliku (nowy wpis z naprawy) → znów niesprawdzony
    idx.record_file(tdir / "G0.chd", "c2", "m2", "s2")
    assert idx.lookup(tdir / "G0.chd")["layout_ok"] == -1


def test_preview_uses_header_from_index_never_reads(tmp_path, monkeypatch):
    """PODGLĄD nie czyta nagłówków z NAS: układ znany z indeksu (zapisany przy
    skanie) rozstrzyga OK/ODBUDOWA, nieznany jest tylko liczony."""
    from chd_buddy.core.fileindex import FileIndex
    tdir = tmp_path / "psx"
    tdir.mkdir()
    games = []
    for i in range(3):
        roms = [_Rom(f"G{i} (Track 1).bin", f"{i:039x}a", 10),
                _Rom(f"G{i} (Track 2).bin", f"{i:039x}b", 10),
                _Rom(f"G{i}.cue", f"{i:039x}c", 1)]
        games.append(_Game(f"G{i}", roms, MediaType.CD))
        (tdir / f"G{i}.chd").write_bytes(b"CHD")
    entry = _Entry(tdir, games)
    idx = FileIndex(tmp_path / "idx.sqlite3")
    for i in range(3):
        idx.record_file(tdir / f"G{i}.chd", "c", "m", "s")
        idx.set_data_sha1(tdir / f"G{i}.chd", _prof(games[i]))
    idx.set_chd_header(tdir / "G0.chd", 2, 1)      # zgodny z DAT (2 tory)
    idx.set_chd_header(tdir / "G1.chd", 1, 1)      # sklejony → do odbudowy
    # G2: nagłówek nieznany
    probed: list = []
    monkeypatch.setattr(chdrebuild, "_chd_cd_tracks",
                        lambda chd, p: probed.append(p) or 2)
    logs: list = []
    st = chdrebuild.rebuild_bad_chds([entry], lib=None, chd=_Chd(),
                                     settings=_settings(), index=idx,
                                     dry_run=True, log=logs.append)
    assert probed == []                              # zero odczytów nagłówka
    assert st.ok_layout == 1 and st.rebuilt == 1
    assert idx.lookup(tdir / "G0.chd")["layout_ok"] == 1
    assert any("ODBUDOWA" in m and "G1.chd" in m for m in logs)
    assert any("1 bez zapisanego nagłówka" in m for m in logs)


def test_preview_bad_container_flag_is_verdict_without_header(tmp_path, monkeypatch):
    """Zły kontener stwierdzony sondą CHD (bad_container=1), ale BEZ zapisanego
    typu nagłówka: podgląd MA go pokazać do odbudowy (dawniej „nieznany" →
    503 złe CHD PS2 znikały z podglądu: „0 do sprawdzenia")."""
    from chd_buddy.core.fileindex import FileIndex
    tdir = tmp_path / "ps2"
    tdir.mkdir()
    games = [_Game("Gra", [_Rom("Gra.iso", "a" * 40, 10)], MediaType.DVD)]
    (tdir / "Gra.chd").write_bytes(b"CHD")
    entry = _Entry(tdir, games)
    idx = FileIndex(tmp_path / "idx.sqlite3")
    idx.record_file(tdir / "Gra.chd", "c", "m", "s")
    idx.set_data_sha1(tdir / "Gra.chd", "a" * 40)
    idx.set_bad_container(tdir / "Gra.chd", 1)
    logs: list = []
    st = chdrebuild.rebuild_bad_chds([entry], lib=None, chd=_Chd(),
                                     settings=_settings(), index=idx,
                                     dry_run=True, log=logs.append)
    assert st.rebuilt == 1, logs
    assert any("ODBUDOWA" in m and "Gra.chd" in m for m in logs)


def test_tosort_bad_chd_listed_once_across_dats(tmp_path):
    """Zły CHD w ToSort widzi KAŻDY DAT tej platformy (ROMS/REDUMP/1G1R) przez
    extra_roots — wspólny `seen` przebiegu: jeden plik = jedna odbudowa
    (podgląd pokazywał 69 plików ToSort po 2–3 razy)."""
    from chd_buddy.core.fileindex import FileIndex
    tosort = tmp_path / "ToSort"; tosort.mkdir()
    games = [_Game("Gra", [_Rom("Gra.iso", "a" * 40, 10)], MediaType.DVD)]
    entries = []
    for d in ("ROMS", "REDUMP"):
        t = tmp_path / d; t.mkdir()
        entries.append(_Entry(t, games))
    chd = tosort / "Gra.chd"; chd.write_bytes(b"CHD")
    idx = FileIndex(tmp_path / "idx.sqlite3")
    idx.record_file(chd, "c", "m", "s")
    idx.set_data_sha1(chd, "a" * 40)
    idx.set_bad_container(chd, 1)
    seen: set = set()
    got = []
    for e in entries:
        st = chdrebuild.rebuild_bad_chds([e], lib=None, chd=_Chd(),
                                         settings=_settings(), index=idx,
                                         extra_roots=[tosort], dry_run=True,
                                         log=lambda m: None, seen=seen)
        got.append(st.rebuilt)
    assert got == [1, 0]
