import tempfile
import unittest
from pathlib import Path

from chd_buddy.core.db import close_all_connections, close_sqlite, open_sqlite


class TestSqliteDb(unittest.TestCase):
    def test_wal_and_busy_timeout_enabled(self):
        with tempfile.TemporaryDirectory() as td:
            db_path = Path(td) / "test.sqlite3"
            con = open_sqlite(db_path)
            try:
                mode = con.execute("PRAGMA journal_mode").fetchone()[0]
                timeout = con.execute("PRAGMA busy_timeout").fetchone()[0]
                self.assertEqual(str(mode).lower(), "wal")
                self.assertGreaterEqual(int(timeout), 10_000)
            finally:
                close_sqlite(con)

    def test_concurrent_read_while_writing_in_wal(self):
        with tempfile.TemporaryDirectory() as td:
            db_path = Path(td) / "wal.sqlite3"
            writer = open_sqlite(db_path)
            reader = open_sqlite(db_path)
            try:
                writer.execute("CREATE TABLE t(id INTEGER PRIMARY KEY, val TEXT)")
                writer.execute("INSERT INTO t VALUES (1, 'committed')")
                writer.commit()
                writer.execute("BEGIN IMMEDIATE")
                writer.execute("INSERT INTO t VALUES (2, 'uncommitted')")
                rows = reader.execute("SELECT id, val FROM t").fetchall()
                self.assertEqual([(r["id"], r["val"]) for r in rows], [(1, "committed")])
                writer.commit()
            finally:
                close_sqlite(reader)
                close_sqlite(writer)

    def test_close_all_connections(self):
        with tempfile.TemporaryDirectory() as td:
            db_path = Path(td) / "multi.sqlite3"
            c1 = open_sqlite(db_path)
            c2 = open_sqlite(db_path)
            closed = close_all_connections(checkpoint=True)
            self.assertGreaterEqual(closed, 2)
            with self.assertRaises(Exception):
                c1.execute("SELECT 1")
            with self.assertRaises(Exception):
                c2.execute("SELECT 1")


if __name__ == "__main__":
    unittest.main()
