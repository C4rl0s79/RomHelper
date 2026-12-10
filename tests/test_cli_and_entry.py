"""Testy punktu wejścia `main.py` (BUG-04) oraz CLI (BUG-05, BUG-06)."""
from __future__ import annotations

import runpy
from pathlib import Path
from types import SimpleNamespace

import pytest

from chd_buddy import cli
from chd_buddy.core.chdman import CHDMan, CHDManLaunchError
from chd_buddy.core.settings import Settings


def test_main_py_direct_script_bootstrap_no_relative_import_error(monkeypatch):
    """BUG-04: bezpośrednie uruchomienie `chd_buddy/main.py` nie rzuca ImportError."""
    import chd_buddy.main as main_mod

    called = {"n": 0}
    monkeypatch.setattr(main_mod, "main", lambda: (called.__setitem__("n", called["n"] + 1), 0)[1])
    main_path = Path(main_mod.__file__).resolve()

    with pytest.raises(SystemExit) as exc_info:
        runpy.run_path(str(main_path), run_name="__main__")

    assert exc_info.value.code == 0
    assert called["n"] == 1


def test_maybe_deep_probe_runs_on_scan_level_full(monkeypatch):
    """BUG-05: `--scan-level full` uruchamia deep_probe_chds nawet bez `--chd-deep`."""
    import chd_buddy.core.matcher as matcher_mod

    calls: list = []
    monkeypatch.setattr(cli, "_make_chdman", lambda s: object())
    monkeypatch.setattr(matcher_mod, "deep_probe_chds", lambda *a, **k: (calls.append((a, k)), 3)[1])

    args_full = SimpleNamespace(scan_level="full", chd_deep=False, roms="R", tosort=None)
    cli._maybe_deep_probe(object(), [], args_full, Settings())
    assert len(calls) == 1

    calls.clear()
    args_norm = SimpleNamespace(scan_level="normal", chd_deep=False, roms="R", tosort=None)
    cli._maybe_deep_probe(object(), [], args_norm, Settings())
    assert len(calls) == 0


def test_cli_oserror_not_misreported_as_chdman(monkeypatch, capsys):
    """BUG-06: ogólny OSError z podkomendy nie udaje błędu uruchomienia chdman."""
    def _boom(_args, _settings):
        raise PermissionError(13, "Brak uprawnień do pliku CSV")

    monkeypatch.setattr(cli, "cmd_m3u", _boom)
    rc = cli.main(["m3u", "."])
    err = capsys.readouterr().err
    assert rc == 3
    assert "chdman" not in err.lower()
    assert "Brak uprawnień" in err


def test_cli_chdman_launch_error_reports_chdman_hint(tmp_path, monkeypatch, capsys):
    """BUG-06: realny błąd spawnu chdman nadal pokazuje wskazówkę o chdman.exe."""
    fake_bin = tmp_path / "broken_chdman.exe"
    fake_bin.write_bytes(b"not-a-valid-exe")
    chd = CHDMan(fake_bin)

    def _fail_run(*_a, **_k):
        if hasattr(OSError, "winerror"):
            raise OSError(22, "not a valid Win32 application", str(fake_bin), 193)
        raise OSError(193, "not a valid Win32 application")

    monkeypatch.setattr("chd_buddy.core.chdman.subprocess.run", _fail_run)
    with pytest.raises(CHDManLaunchError) as exc_info:
        chd.info(tmp_path / "g.chd")
    # Zachowana zgodność wstecz (np. MainWindow._try_init_chdman łapie OSError)
    # oraz zachowany kod winerror na Windows.
    assert isinstance(exc_info.value, OSError)
    if hasattr(OSError, "winerror"):
        assert exc_info.value.winerror == 193

    def _raise_launch(_args, _settings):
        raise CHDManLaunchError(193, "not a valid Win32 application", str(fake_bin))

    monkeypatch.setattr(cli, "cmd_info", _raise_launch)
    rc = cli.main(["--chdman", str(fake_bin), "info", "g.chd"])
    err = capsys.readouterr().err
    assert rc == 3
    assert "chdman" in err.lower()


def test_cli_rebuild_skips_entries_with_skip_rule(tmp_path, monkeypatch, capsys):
    """FEAT-01: `chd-buddy rebuild` odfiltrowuje DAT-y z regułą `skip: true`."""
    import json

    dats = tmp_path / "dats"
    roms = tmp_path / "roms"
    dats.mkdir()
    roms.mkdir()
    (dats / "keep.dat").write_text(
        '<?xml version="1.0"?><datafile><header><name>KeepSys</name></header>'
        '<game name="G1"><rom name="g1.bin" size="4" crc="00000000" '
        'sha1="0000000000000000000000000000000000000000"/></game></datafile>',
        encoding="utf-8",
    )
    (dats / "skipme.dat").write_text(
        '<?xml version="1.0"?><datafile><header><name>SkipSys</name></header>'
        '<game name="G2"><rom name="g2.bin" size="4" crc="00000000" '
        'sha1="0000000000000000000000000000000000000000"/></game></datafile>',
        encoding="utf-8",
    )
    (dats / "_reguly.json").write_text(
        json.dumps({"SkipSys": {"skip": True}}), encoding="utf-8"
    )

    seen_names: list[str] = []
    import chd_buddy.core.matcher as matcher_mod

    orig_match = matcher_mod.match_store

    def _spy_match(entries, idx):
        seen_names.extend(e.name for e in entries)
        return orig_match(entries, idx)

    monkeypatch.setattr(matcher_mod, "match_store", _spy_match)
    monkeypatch.setattr(cli, "_make_chdman", lambda _s: SimpleNamespace(
        info=lambda _p: SimpleNamespace(data_sha1="", sha1="")))
    rc = cli.main(["rebuild", "--dats", str(dats), "--roms", str(roms),
                   "--db", str(tmp_path / "idx.sqlite3")])
    out = capsys.readouterr().out
    assert rc == 0
    assert seen_names == ["KeepSys"]
    assert "Pominięte regułą skip: SkipSys" in out


def test_assets_linux_png_icon_exists():
    """BUG-08: packaging/linux/install.sh wymaga assets/chd_buddy.png."""
    root = Path(cli.__file__).resolve().parents[1]
    assert (root / "assets" / "chd_buddy.png").is_file()


def test_cli_rebuild_skip_does_not_drop_same_header_name_in_other_dir(tmp_path, monkeypatch):
    """Regresja LOW: dwa DAT-y o tej samej nazwie w różnych podkatalogach — skip
    dla jednego podkatalogu nie wyrzuca drugiego."""
    import json

    dats = tmp_path / "dats"
    roms = tmp_path / "roms"
    (dats / "Keep").mkdir(parents=True)
    (dats / "Skip").mkdir(parents=True)
    roms.mkdir()
    dat_xml = (
        '<?xml version="1.0"?><datafile><header><name>SameSys</name></header>'
        '<game name="G1"><rom name="g1.bin" size="4" crc="00000000" '
        'sha1="0000000000000000000000000000000000000000"/></game></datafile>'
    )
    (dats / "Keep" / "a.dat").write_text(dat_xml, encoding="utf-8")
    (dats / "Skip" / "b.dat").write_text(dat_xml, encoding="utf-8")
    (dats / "_reguly.json").write_text(
        json.dumps({"Skip": {"skip": True}}), encoding="utf-8"
    )

    seen_paths: list[str] = []
    import chd_buddy.core.matcher as matcher_mod

    orig_match = matcher_mod.match_store

    def _spy_match(entries, idx):
        seen_paths.extend(str(e.dat_path) for e in entries)
        return orig_match(entries, idx)

    monkeypatch.setattr(matcher_mod, "match_store", _spy_match)
    monkeypatch.setattr(cli, "_make_chdman", lambda _s: SimpleNamespace(
        info=lambda _p: SimpleNamespace(data_sha1="", sha1="")))
    rc = cli.main(["rebuild", "--dats", str(dats), "--roms", str(roms),
                   "--db", str(tmp_path / "idx.sqlite3")])
    assert rc == 0
    assert len(seen_paths) == 1
    assert "Keep" in seen_paths[0]
