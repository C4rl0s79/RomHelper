import tempfile
import unittest
from pathlib import Path

from chd_buddy.core.fileops import atomic_write_text, copy_file, move_file


class TestFileOps(unittest.TestCase):
    def test_atomic_write_and_backup(self):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "cfg.json"
            atomic_write_text(p, '{"a": 1}', backup=True)
            self.assertEqual(p.read_text(encoding="utf-8"), '{"a": 1}')
            atomic_write_text(p, '{"a": 2}', backup=True)
            self.assertEqual(p.read_text(encoding="utf-8"), '{"a": 2}')
            bak = p.with_name(p.name + ".bak")
            self.assertTrue(bak.is_file())
            self.assertEqual(bak.read_text(encoding="utf-8"), '{"a": 1}')

    def test_copy_and_move(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            src = root / "src.bin"
            src.write_bytes(b"payload-12345")
            dst_copy = root / "copy.bin"
            copy_file(src, dst_copy)
            self.assertEqual(dst_copy.read_bytes(), b"payload-12345")
            dst_move = root / "sub" / "moved.bin"
            move_file(dst_copy, dst_move)
            self.assertFalse(dst_copy.exists())
            self.assertEqual(dst_move.read_bytes(), b"payload-12345")


if __name__ == "__main__":
    unittest.main()
