import io
import tempfile
import unittest
from pathlib import Path

from chd_buddy.core.torrentzip import (
    torrentzip_status,
    tz_sort_key,
    write_torrentzip,
)


class TestTorrentZip(unittest.TestCase):
    def test_sort_key_order(self):
        names = ["b.bin", "A.bin", "a.bin", "B.bin"]
        self.assertEqual(sorted(names, key=tz_sort_key), ["A.bin", "a.bin", "B.bin", "b.bin"])

    def test_write_and_verify_torrentzip(self):
        with tempfile.TemporaryDirectory() as td:
            out = Path(td) / "game.zip"
            entries = [
                ("track02.bin", lambda: io.BytesIO(b"second track data")),
                ("track01.bin", lambda: io.BytesIO(b"first track data")),
            ]
            write_torrentzip(out, entries)
            self.assertTrue(out.is_file())
            self.assertEqual(torrentzip_status(out), 1)


if __name__ == "__main__":
    unittest.main()
