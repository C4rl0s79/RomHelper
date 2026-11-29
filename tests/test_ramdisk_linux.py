import os
import tempfile
import unittest
from pathlib import Path

from chd_buddy.core import ramdisk


class TestRamdiskCrossPlatform(unittest.TestCase):
    def test_sanitize_letter_and_label(self):
        self.assertEqual(ramdisk._sanitize_letter("r:; rm -rf"), "R")
        self.assertEqual(ramdisk._sanitize_letter("123"), "R")
        self.assertEqual(ramdisk._sanitize_label("CHD;Buddy!"), "CHDBuddy")

    def test_posix_ramdisk_lifecycle_and_dead_pid_sweep(self):
        if os.name == "nt":
            self.skipTest("POSIX tmpfs test")
        with tempfile.TemporaryDirectory() as td:
            old_env = os.environ.get("ROMHELPER_RAMDISK_DIR")
            os.environ["ROMHELPER_RAMDISK_DIR"] = td
            ramdisk._ACTIVE = None
            try:
                stale = Path(td) / "chdbuddy_ram_99999999"
                stale.mkdir()
                self.assertTrue(ramdisk.available())
                root = ramdisk.create(size_gb=1)
                self.assertIsNotNone(root)
                self.assertTrue(root.is_dir())
                self.assertFalse(stale.exists())
                self.assertEqual(ramdisk.active_root(), root)
                ramdisk.remove()
                self.assertFalse(root.exists())
                self.assertIsNone(ramdisk.active_root())
            finally:
                if old_env is None:
                    os.environ.pop("ROMHELPER_RAMDISK_DIR", None)
                else:
                    os.environ["ROMHELPER_RAMDISK_DIR"] = old_env
                ramdisk._ACTIVE = None


if __name__ == "__main__":
    unittest.main()
