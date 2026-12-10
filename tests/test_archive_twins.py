"""Archiwum z ROM-ami-BLIŹNIAKAMI (ta sama treść pod różnymi nazwami — typowe
w DAT-ach arcade): członek dobierany po NAZWIE spośród tych o tej samej
sumie. Wcześniej brany był dowolny → poprawny zip wyglądał na „złe nazwy"
i był przepakowywany w KAŻDEJ naprawie (angelkds, alpha1v…)."""
from __future__ import annotations

import types

from chd_buddy.core.fileindex import FileIndex
from chd_buddy.core.matcher import _archives_with_game

SHA_A = "a" * 40
SHA_B = "b" * 40


def _rom(name, sha1, crc):
    return types.SimpleNamespace(name=name, sha1=sha1, crc=crc, size=4, md5="")


class _Idx:
    """Wiersze członków w KOLEJNOŚCI, która wcześniej psuła wynik."""

    def __init__(self, rows):
        self.rows = rows

    def find_member_sha1(self, sha1):
        return [r for r in self.rows if r["sha1"] == sha1]

    def find_member_crc(self, crc, size):
        return []


def test_twin_roms_map_to_own_names_in_any_order():
    rows = [  # bliźniaki: 11437 i 11445 mają tę samą treść
        {"archive": "z.zip", "name": "epr-11445", "sha1": SHA_A,
         "crc32": "a520b628", "size": 4, "md5": ""},
        {"archive": "z.zip", "name": "epr-11437", "sha1": SHA_A,
         "crc32": "a520b628", "size": 4, "md5": ""},
        {"archive": "z.zip", "name": "epr-11428", "sha1": SHA_B,
         "crc32": "90daacd2", "size": 4, "md5": ""},
    ]
    game = types.SimpleNamespace(roms=[
        _rom("epr-11437", SHA_A, "a520b628"),
        _rom("epr-11445", SHA_A, "a520b628"),
        _rom("epr-11428", SHA_B, "90daacd2")])
    for order in (rows, list(reversed(rows))):
        per = _archives_with_game(game, _Idx(order))
        assert per["z.zip"] == {0: "epr-11437", 1: "epr-11445",
                                2: "epr-11428"}


def test_copy_members(tmp_path):
    import zipfile
    src = tmp_path / "a.zip"
    with zipfile.ZipFile(src, "w") as z:
        z.writestr("x.bin", b"XX")
    dst = tmp_path / "b.zip"
    dst.write_bytes(src.read_bytes())
    idx = FileIndex(tmp_path / "idx.sqlite3")
    idx.scan(tmp_path, full=True)
    idx._db.execute("INSERT INTO members(archive, name, size) VALUES (?, ?, 1)",
                    (str(dst), "stary.bin"))              # stary skład
    idx.copy_members(src, dst)
    assert [m["name"] for m in idx.members_of(dst)] == ["x.bin"]


def test_backslash_names_in_dat_match_zip_slashes():
    """DAT (Flux) ma ścieżki z „\\", zip z „/" — to TE SAME nazwy."""
    from chd_buddy.core.matcher import _zname
    rows = [
        {"archive": "z.zip", "name": "disk1/b.raw", "sha1": SHA_A,
         "crc32": "11111111", "size": 4, "md5": ""},
        {"archive": "z.zip", "name": "disk1/a.raw", "sha1": SHA_A,
         "crc32": "11111111", "size": 4, "md5": ""},
    ]
    game = types.SimpleNamespace(roms=[_rom(r"disk1\a.raw", SHA_A, "11111111"),
                                       _rom(r"disk1\b.raw", SHA_A, "11111111")])
    per = _archives_with_game(game, _Idx(rows))["z.zip"]
    assert [_zname(per[i]) for i in (0, 1)] == ["disk1/a.raw", "disk1/b.raw"]
    assert _zname(r"disk1\a.raw") == _zname("disk1/a.raw")
