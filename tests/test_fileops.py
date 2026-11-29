import tempfile
import unittest
from pathlib import Path

from chd_buddy.core.fileops import atomic_write_text, copy_with_progress, move_with_progress, replace_rw, unlink_rw


class TestFileOps(unittest.TestCase):
    def test_atomic_write_and_replace(self):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "cfg.json"
            atomic_write_text(p, '{"a": 1}')
            self.assertEqual(p.read_text(encoding="utf-8"), '{"a": 1}')
            src = Path(td) / "cfg_new.json"
            src.write_text('{"a": 2}', encoding="utf-8")
            replace_rw(src, p)
            self.assertEqual(p.read_text(encoding="utf-8"), '{"a": 2}')
            unlink_rw(p)
            self.assertFalse(p.exists())

    def test_copy_and_move(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            src = root / "src.bin"
            src.write_bytes(b"payload-12345")
            dst_copy = root / "copy.bin"
            copy_with_progress(src, dst_copy)
            self.assertEqual(dst_copy.read_bytes(), b"payload-12345")
            dst_move = root / "sub" / "moved.bin"
            move_with_progress(dst_copy, dst_move)
            self.assertFalse(dst_copy.exists())
            self.assertEqual(dst_move.read_bytes(), b"payload-12345")


if __name__ == "__main__":
    unittest.main()
