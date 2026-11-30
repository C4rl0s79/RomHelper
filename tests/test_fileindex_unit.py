import hashlib
import tempfile
import unittest
import zlib
from pathlib import Path

from chd_buddy.core.fileindex import FileIndex


class TestFileIndex(unittest.TestCase):
    def test_scan_and_lookup(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            roms = root / "roms"
            roms.mkdir()
            data = b"rom-bytes-for-index"
            f = roms / "demo.nes"
            f.write_bytes(data)
            expected_sha1 = hashlib.sha1(data).hexdigest()
            expected_crc = f"{zlib.crc32(data) & 0xFFFFFFFF:08x}"

            idx = FileIndex(root / "idx.sqlite3")
            try:
                idx.scan(roms)
                by_sha1 = list(idx.find_sha1(expected_sha1))
                self.assertEqual(len(by_sha1), 1)
                self.assertEqual(Path(by_sha1[0]["path"]).resolve(), f.resolve())

                by_crc = list(idx.find_crc(expected_crc, len(data)))
                self.assertEqual(len(by_crc), 1)
            finally:
                idx.close()


if __name__ == "__main__":
    unittest.main()
