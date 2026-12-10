"""link_is_broken/link_target po CELU (readlink), nie po podążaniu — dla SMB R2R."""
from __future__ import annotations

import os
from pathlib import Path

from chd_buddy.core import linker


def test_link_broken_uses_target_not_following(tmp_path: Path, monkeypatch):
    parent = tmp_path / "ROMS" / "gra.zip"
    parent.parent.mkdir(parents=True)
    parent.write_bytes(b"DATA")
    child = tmp_path / "1G1R" / "gra.zip"

    # SMB z wyłączoną oceną R2R: readlink zwraca cel, ale podążanie za linkiem
    # by nie działało — sprawdzamy WYŁĄCZNIE logikę po celu.
    monkeypatch.setattr(os, "readlink", lambda p: str(parent))
    assert linker.link_target(child) == str(parent)
    assert linker.link_is_broken(child) is False           # cel istnieje

    monkeypatch.setattr(os, "readlink", lambda p: str(tmp_path / "brak.zip"))
    assert linker.link_is_broken(child) is True            # cel nie istnieje

    def _boom(p):
        raise OSError("nie link")
    monkeypatch.setattr(os, "readlink", _boom)
    assert linker.link_is_broken(child) is False           # nie zgaduj „zerwany"


def test_link_target_relative_resolved(tmp_path: Path, monkeypatch):
    child = tmp_path / "sub" / "link.zip"
    rel = os.path.join("..", "ROMS", "gra.zip")
    monkeypatch.setattr(os, "readlink", lambda p: rel)
    tgt = linker.link_target(child)
    assert tgt.endswith("gra.zip") and "ROMS" in tgt
    assert os.path.isabs(tgt)                     # rozwiązany względem katalogu linku
