import tempfile
import unittest
from pathlib import Path

from chd_buddy.core.scratch import pick_scratch_root


class TestScratch(unittest.TestCase):
    def test_pick_scratch_and_resilient(self):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td)
            picked = pick_scratch_root(preferred=p)
            self.assertIsNotNone(picked)
            self.assertTrue(Path(picked).is_dir())


if __name__ == "__main__":
    unittest.main()
