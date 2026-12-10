"""Porównania ścieżek „czy leży w katalogu" (core/paths.py)."""
from __future__ import annotations

from chd_buddy.core.paths import (dir_key, dir_prefix, dir_prefixes, is_under,
                                  under_any)


def test_is_under_case_and_separators():
    assert is_under(r"C:\A\b\c.txt", r"C:\a\B")
    assert is_under("C:/a/b/c.txt", "C:/a/b/")             # końcowy separator
    assert is_under(r"C:\a\b", r"C:\a\b")                 # sam katalog
    assert not is_under(r"C:\a\bc\x", r"C:\a\b")          # nie prefiks nazwy


def test_prefixes_and_under_any():
    pre = dir_prefixes([r"Z:\ROMS\ToSort", "", None, "Z:/Inne/"])
    assert pre == [dir_prefix(r"Z:\ROMS\ToSort"), dir_prefix(r"Z:\Inne")]
    assert all(p.endswith("\\") for p in pre)
    assert under_any(r"z:\roms\tosort\gra.zip", pre)
    assert not under_any(r"Z:\ROMS\ToSortX\gra.zip", pre)
    assert dir_key("Z:/ROMS/") == dir_key(r"z:\roms")
