import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from chd_buddy.core.datcache import (
    DatParseCache,
    LazyReportStates,
    LazyStates,
    load_counts,
    load_report_states,
    mark_report_states_stale,
    report_states_stale,
    save_report_states,
)
from chd_buddy.core.datfile import DatGame, DatRom
from chd_buddy.core.matcher import RomState
from chd_buddy.core.snapshot import load_snapshot, save_snapshot, update_snapshot


class TestDatCacheAndSnapshot(unittest.TestCase):
    def test_parse_cache_roundtrip_and_prune(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td).resolve()
            dat_a = root / "a.dat"
            dat_b = root / "b.dat"
            dat_a.write_text("a", encoding="utf-8")
            dat_b.write_text("b", encoding="utf-8")
            c = DatParseCache(path=root / "cache")
            try:
                games = [
                    DatGame(
                        name="Game A",
                        roms=[DatRom(name="a.bin", size=10, crc="01020304")],
                        disks=[DatRom(name="disc.chd", sha1="aa" * 20, disk=True)],
                    )
                ]
                c.put(dat_a, "System A", games)
                c.put(dat_b, "System B", games)
                hit = c.get(dat_a)
                self.assertIsNotNone(hit)
                self.assertEqual(hit[0], "System A")
                self.assertEqual(hit[1][0].name, "Game A")
                self.assertEqual(len(hit[1][0].disks), 1)
                self.assertEqual(hit[1][0].disks[0].name, "disc.chd")
                c.prune({str(dat_a.resolve())})
                self.assertIsNotNone(c.get(dat_a))
                self.assertIsNone(c.get(dat_b))
            finally:
                c.close()

    def test_report_states_counts_and_stale(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td).resolve()
            rc = root / "reports"
            dat_p = root / "sys.dat"
            dat_p.write_text("x", encoding="utf-8")
            st_ok = SimpleNamespace(
                game="G1",
                rom=SimpleNamespace(name="g1.bin"),
                state=SimpleNamespace(value="have"),
                note="",
            )
            rep = SimpleNamespace(
                entry=SimpleNamespace(dat_path=dat_p),
                statuses=[st_ok],
            )
            save_report_states([rep], path=rc)
            self.assertFalse(report_states_stale(path=rc))
            saved_at, states = load_report_states(path=rc, known_keys=[str(dat_p.resolve())])
            self.assertTrue(saved_at)
            self.assertIn(str(dat_p.resolve()), states)
            self.assertEqual(states[str(dat_p.resolve())]["G1"]["g1.bin"].state, RomState.HAVE)
            self.assertIs(LazyStates, LazyReportStates)
            lazy = LazyStates(path=rc, any_saved=True)
            self.assertEqual(lazy[str(dat_p.resolve())]["G1"]["g1.bin"].state, RomState.HAVE)
            _, counts = load_counts([str(dat_p.resolve())], path=rc)
            self.assertEqual(counts[str(dat_p.resolve())], (1, 1, 0, 0))
            mark_report_states_stale(path=rc)
            self.assertTrue(report_states_stale(path=rc))

    def test_snapshot_save_load_update(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            sp = root / "snap.db"
            dat_root = root / "dats"
            rom_root = root / "roms"
            dat_root.mkdir()
            rom_root.mkdir()
            entry = SimpleNamespace(
                dat_path=dat_root / "s.dat",
                target_dir=rom_root / "s",
                name="System S",
                subdir_per_game=False,
                store_format="zip",
                meta={},
                game_count=3,
                rom_count=5,
                cache_sig=(123, 456),
            )
            self.assertTrue(save_snapshot([entry], dat_root, rom_root, skip={"a": True}, path=sp))
            loaded = load_snapshot(dat_root, rom_root, path=sp)
            self.assertIsNotNone(loaded)
            self.assertEqual(len(loaded["entries"]), 1)
            self.assertEqual(len(loaded.entries), 1)
            self.assertEqual(loaded["skip"], {"a": True})
            self.assertEqual(loaded.skip, {"a": True})
            update_snapshot(path=sp, skip={"a": False, "b": True})
            loaded2 = load_snapshot(dat_root, rom_root, path=sp)
            self.assertEqual(loaded2["skip"], {"a": False, "b": True})

    def test_corrupt_cache_db_auto_recovers(self):
        from chd_buddy.core.cachedb import CacheDB
        with tempfile.TemporaryDirectory() as td:
            bad = Path(td) / "corrupt.sqlite3"
            bad.write_bytes(b"NOT A VALID SQLITE FILE")
            db = CacheDB(bad)
            try:
                db.set_meta("probe", "ok")
                self.assertEqual(db.get_meta("probe"), "ok")
            finally:
                db.close()

    def test_no_pickle_imports_in_core(self):
        import ast
        core_dir = Path(__file__).resolve().parent.parent / "chd_buddy" / "core"
        offenders = []
        for py in core_dir.glob("*.py"):
            tree = ast.parse(py.read_text(encoding="utf-8"), filename=str(py))
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for a in node.names:
                        if a.name == "pickle":
                            offenders.append(py.name)
                elif isinstance(node, ast.ImportFrom) and node.module == "pickle":
                    offenders.append(py.name)
        self.assertEqual(offenders, [], f"pickle still imported in: {offenders}")


if __name__ == "__main__":
    unittest.main()
