import hashlib
import io
import tempfile
import unittest
import zlib
from pathlib import Path
from types import SimpleNamespace

from chd_buddy.core.fileindex import FileIndex
from chd_buddy.core.rebuilder import (
    Rebuilder,
    RebuildStats,
    _VerifyingReader,
    _base_title,
    _claim_key,
    _size_ok,
)


class TestRebuilderHelpersAndCleanup(unittest.TestCase):
    def test_base_title_and_stats_summary(self):
        self.assertEqual(_base_title("Super Mario (Japan) [T-En by Foo v1.0]"), "super mario")
        st = RebuildStats(already_ok=3, moved=1, created=2, repacked=1)
        s = st.summary()
        self.assertIn("na miejscu 3", s)
        self.assertIn("puste pliki 2", s)
        self.assertIn("ZIP→deflate 1", s)

    def test_claim_key_combines_all_hashes(self):
        rom = SimpleNamespace(size=128, crc="0a1b2c3d", md5="deadbeef", sha1="ABCDEF")
        st = SimpleNamespace(via_chd=False, via_archive=False, rom=rom)
        key = _claim_key(st)
        self.assertEqual(key, "sums:size=128|crc=0a1b2c3d|md5=deadbeef|sha1=abcdef")

    def test_verifying_reader_valid_and_mismatch(self):
        payload = b"hello rom data"
        good_rom = SimpleNamespace(
            name="game.bin",
            sha1=hashlib.sha1(payload).hexdigest(),
            crc=f"{zlib.crc32(payload) & 0xFFFFFFFF:08x}",
        )
        with _VerifyingReader(io.BytesIO(payload), good_rom) as vr:
            data = b""
            while True:
                chunk = vr.read(5)
                if not chunk:
                    break
                data += chunk
        self.assertEqual(data, payload)

        bad_rom = SimpleNamespace(name="game.bin", sha1="0" * 40, crc="")
        with self.assertRaises(ValueError):
            with _VerifyingReader(io.BytesIO(payload), bad_rom) as vr:
                while vr.read(16):
                    pass

    def test_size_ok(self):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "a.bin"
            p.write_bytes(b"12345")
            self.assertTrue(_size_ok(p, 5))
            self.assertFalse(_size_ok(p, 6))
            self.assertTrue(_size_ok(p, 0))

    def test_clean_dir_tosort_collision_counter_does_not_stack_suffixes(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            target_dir = root / "snes"
            tosort = root / "ToSort"
            target_dir.mkdir()
            (tosort / "snes").mkdir(parents=True)
            (tosort / "snes" / "orphan.bin").write_bytes(b"old0")
            (tosort / "snes" / "orphan_1.bin").write_bytes(b"old1")

            orphan = target_dir / "orphan.bin"
            orphan.write_bytes(b"new_orphan_content")

            idx = FileIndex(root / "index.sqlite3")
            try:
                idx.scan(target_dir)
                reb = Rebuilder(idx, tosort=tosort, dry_run=False, make_links=False)
                reb._canonical = set()
                reb._pending_purge = set()
                reb._del_prefixes = ()
                reb._moved_to_tosort = set()
                reb._wholly_unknown = lambda row: False
                reb._clean_dir(target_dir)

                self.assertTrue((tosort / "snes" / "orphan_2.bin").is_file())
                self.assertFalse((tosort / "snes" / "orphan_1_2.bin").exists())
                self.assertFalse(orphan.exists())
                self.assertEqual(reb.stats.tosorted, 1)
            finally:
                idx.close()


if __name__ == "__main__":
    unittest.main()
