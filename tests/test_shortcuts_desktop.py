"""Skróty .desktop (Linux): cytowanie Exec= i wykrywanie emulatorów.

Testy chodzą też na Windows (tam rozwijamy), więc ścieżki przepuszczamy przez
`_as_written` — `str(Path(...))` daje inny separator, a backslash jest znakiem
escape'owanym. Reguły formatu sprawdzamy na `_desktop_quote`, niezależnie od OS.
"""
from pathlib import Path

import pytest

from chd_buddy.core import shortcuts as sc


def _as_written(p) -> str:
    """Ścieżka tak, jak trafia do pliku .desktop (backslash podwojony)."""
    return str(p).replace("\\", "\\\\")


def _spec(**kw) -> sc.ShortcutSpec:
    base = dict(
        title="Gran Turismo 2",
        lnk_path=Path("/roms/PS1/shortcuts/Gran Turismo 2.desktop"),
        target=Path("/usr/bin/duckstation-qt"),
        arguments='-batch -fullscreen -- "/roms/PS1/Gran Turismo 2.chd"',
        workdir=Path("/usr/bin"),
        icon=None,
    )
    base.update(kw)
    return sc.ShortcutSpec(**base)


def _exec_line(body: str) -> str:
    for line in body.splitlines():
        if line.startswith("Exec="):
            return line[len("Exec="):]
    raise AssertionError("brak linii Exec=")


# --- cytowanie pojedynczego argumentu ---------------------------------------------

@pytest.mark.parametrize("znak", ['"', "`", "$"])
def test_znaki_specjalne_powloki_dostaja_backslash(znak):
    assert sc._desktop_quote(f"/roms/Gra {znak} tytul.chd") == \
        f'"/roms/Gra \\{znak} tytul.chd"'


def test_backslash_jest_podwajany():
    assert sc._desktop_quote("/roms/a\\b") == '"/roms/a\\\\b"'


def test_procent_w_exec_jest_podwojony():
    """Pojedynczy % w Exec= to pole typu %f — literał musi być %%."""
    assert sc._desktop_quote("/roms/Sim City 100% Ed.chd") == \
        '"/roms/Sim City 100%% Ed.chd"'


def test_procent_w_name_zostaje_pojedynczy():
    body = sc._desktop_body(_spec(title="Sim City 100% Edition"))
    assert "Name=Sim City 100% Edition" in body


# --- cały plik .desktop -----------------------------------------------------------

def test_exec_kazdy_argument_w_osobnym_cudzyslowie():
    body = sc._desktop_body(_spec())
    assert _exec_line(body) == (
        f'"{_as_written(Path("/usr/bin/duckstation-qt"))}" '
        '"-batch" "-fullscreen" "--" "/roms/PS1/Gran Turismo 2.chd"')


def test_flatpak_prefix_zostaje_osobnymi_argumentami():
    body = sc._desktop_body(_spec(
        target=Path("/usr/bin/flatpak"),
        arguments='run org.duckstation.DuckStation -batch -- "/roms/a.chd"'))
    assert _exec_line(body) == (
        f'"{_as_written(Path("/usr/bin/flatpak"))}" "run" '
        '"org.duckstation.DuckStation" "-batch" "--" "/roms/a.chd"')


def test_spacja_w_sciezce_roma_nie_rozbija_argumentu():
    body = sc._desktop_body(_spec(
        arguments='-- "/roms/PS1/Gran Turismo 2 (Disc 1).chd"'))
    assert '"/roms/PS1/Gran Turismo 2 (Disc 1).chd"' in _exec_line(body)


def test_naglowek_i_stale_klucze():
    body = sc._desktop_body(_spec())
    assert body.startswith("[Desktop Entry]\nType=Application\n")
    assert "Terminal=false" in body
    assert "Categories=Game;" in body
    assert body.endswith("\n")


def test_path_i_icon_tylko_gdy_istnieja(tmp_path):
    ikona = tmp_path / "gra.png"
    ikona.write_bytes(b"x")
    body = sc._desktop_body(_spec(workdir=tmp_path, icon=ikona))
    assert f"Path={_as_written(tmp_path)}" in body
    assert f"Icon={_as_written(ikona)}" in body
    # nieistniejący workdir nie trafia do pliku (puste Path= psuje uruchamianie)
    body2 = sc._desktop_body(_spec(workdir=Path("/nie/ma/takiego"), icon=None))
    assert "Path=" not in body2
    assert "Icon=" not in body2


def test_niedomkniety_cudzyslow_konczy_bledem_zamiast_zlym_poleceniem():
    with pytest.raises(ValueError):
        sc._desktop_body(_spec(arguments='-- "/roms/PS1/urwane.chd'))


def test_zapis_wsadowy_ustawia_bit_wykonywalny(tmp_path):
    """Bez chmod +x GNOME/KDE pokazują skrót jako plik tekstowy."""
    import os
    cel = tmp_path / "shortcuts" / "Gra.desktop"
    stats = sc.ShortcutStats()
    sc._write_desktop_batch([_spec(lnk_path=cel)], stats, lambda m: None)
    assert stats.created == 1 and stats.failed == 0
    assert cel.is_file() and cel.read_text(encoding="utf-8").startswith(
        "[Desktop Entry]")
    if os.name != "nt":                # chmod na Windows nie rusza bitu x
        assert os.stat(cel).st_mode & 0o111
    # nie zostają pliki tymczasowe
    assert not list(cel.parent.glob(".chdbuddy_tmp_*"))


def test_blad_zapisu_liczy_sie_jako_failed(tmp_path):
    stats = sc.ShortcutStats()
    logi: list[str] = []
    zly = _spec(lnk_path=tmp_path / "Gra.desktop",
                arguments='-- "/roms/urwane.chd')
    sc._write_desktop_batch([zly], stats, logi.append)
    assert stats.created == 0 and stats.failed == 1
    assert logi and "Gra.desktop" in logi[0]
    assert not (tmp_path / "Gra.desktop").exists()


# --- rejestr emulatorów -----------------------------------------------------------

def test_launch_prefix_tylko_dla_flatpaka(monkeypatch):
    monkeypatch.setattr(sc, "IS_WIN", False)
    assert sc.launch_prefix("PCSX2", Path("/usr/bin/flatpak")) == \
        "run net.pcsx2.PCSX2 "
    assert sc.launch_prefix("PCSX2", Path("/usr/bin/pcsx2-qt")) == ""
    # emulator bez wydania flatpakowego nie dostaje prefiksu
    assert sc.launch_prefix("shadPS4", Path("/usr/bin/flatpak")) == ""


def test_launch_prefix_nieaktywny_na_windows(monkeypatch):
    monkeypatch.setattr(sc, "IS_WIN", True)
    assert sc.launch_prefix("PCSX2", Path("C:/x/flatpak")) == ""


def test_pick_icon_woli_png_na_linuksie(tmp_path, monkeypatch):
    (tmp_path / "Gra.ico").write_bytes(b"x")
    (tmp_path / "Gra.png").write_bytes(b"x")
    monkeypatch.setattr(sc, "IS_WIN", False)
    assert sc._pick_icon(tmp_path, "Gra").suffix == ".png"
    monkeypatch.setattr(sc, "IS_WIN", True)
    assert sc._pick_icon(tmp_path, "Gra").suffix == ".ico"
    assert sc._pick_icon(tmp_path, "Brak") is None


def test_spec_args_retroarch_rozni_sie_per_system(monkeypatch):
    ra = next(s for s in sc.EMULATORS if s.name == "RetroArch")
    monkeypatch.setattr(sc, "IS_WIN", True)
    assert "_libretro.dll" in sc.spec_args(ra)
    monkeypatch.setattr(sc, "IS_WIN", False)
    assert sc.spec_args(ra) == '-L "{core}" "{rom}"'
    # emulator bez nix_args używa wspólnego szablonu
    dolphin = next(s for s in sc.EMULATORS if s.name == "Dolphin")
    assert sc.spec_args(dolphin) == dolphin.args


def test_kazdy_emulator_ma_komplet_danych_dla_linuksa():
    """Poza Xenią (brak wydania natywnego) każdy wpis musi dać się znaleźć."""
    for spec in sc.EMULATORS:
        if spec.name == "Xenia":
            assert not spec.nix_globs and not spec.nix_bins
            continue
        assert spec.nix_globs, f"{spec.name}: brak nix_globs"
        assert spec.nix_bins, f"{spec.name}: brak nix_bins"
