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

    def test_classic_zlib_and_thread_safety(self):
        from concurrent.futures import ThreadPoolExecutor
        from chd_buddy.core.torrentzip import classic_zlib
        with ThreadPoolExecutor(max_workers=8) as ex:
            libs = list(ex.map(lambda _: classic_zlib(), range(16)))
        self.assertTrue(all(x is libs[0] for x in libs))

    def test_deflater_closes_on_midstream_error(self):
        class FailingStream:
            def __enter__(self):
                return self
            def __exit__(self, *a):
                return False
            def read(self, n=-1):
                raise RuntimeError("boom mid-stream")

        with tempfile.TemporaryDirectory() as td:
            out = Path(td) / "fail.zip"
            with self.assertRaises(RuntimeError):
                write_torrentzip(out, [("a.bin", lambda: FailingStream())])


if __name__ == "__main__":
    unittest.main()
