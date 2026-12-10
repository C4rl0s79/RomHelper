"""storage.same_volume — także dwa udziały UNC na TYM SAMYM serwerze (Finding 6)."""
from __future__ import annotations

import os

import pytest

import chd_buddy.core.storage as sv

_win_only = pytest.mark.skipif(os.name != "nt", reason="semantyka UNC/splitdrive tylko na Windows")


def test_unc_server_parse():
    # czysta logika łańcuchowa — niezależna od OS
    assert sv._unc_server(r"\\nas\share\x") == "nas"
    assert sv._unc_server("//nas/share/x") == "nas"
    assert sv._unc_server(r"C:\x") == ""
    assert sv._unc_server("/home/user") == ""


@_win_only
def test_same_volume_same_unc_server_true():
    # różne udziały, ten sam serwer → True (wołający spróbuje rename; os.rename
    # nie kopiuje bajtów, więc przy różnych woluminach padnie i wołający się wycofa)
    assert sv.same_volume(r"\\nas\media\ps2", r"\\nas\dump\ToSort") is True


@_win_only
def test_same_volume_diff_unc_server_false():
    assert sv.same_volume(r"\\nasa\a\x", r"\\nasb\b\y") is False


@_win_only
def test_same_volume_same_drive_letter_true():
    assert sv.same_volume(r"D:\a", r"D:\b\c") is True
