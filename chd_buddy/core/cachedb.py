"""Osobna baza SQLite (`chd_buddy_cache.sqlite3`) na cache DAT-ów, raporty i snapshoty.

Zastępuje wszystkie pliki oparte o `pickle` bezpiecznym, wersjonowanym zapisem
JSON (kompresowanym `zlib`) w SQLite z trybem WAL i automatyczną odbudową
w razie uszkodzenia pliku bazy.
"""
from __future__ import annotations
from .diag import log_suppressed

import json
import os
import sqlite3
import stat as stat_mod
import threading
import zlib
from pathlib import Path
from typing import Any, Iterable, Optional

from .db import close_sqlite, open_sqlite
from .settings import app_base_dir

CACHE_DB_FILENAME = "chd_buddy_cache.sqlite3"
SCHEMA_VERSION = 1

_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS parsed_dats (
    dat_key TEXT PRIMARY KEY,
    mtime_ns INTEGER NOT NULL,
    size INTEGER NOT NULL,
    name TEXT NOT NULL,
    payload BLOB NOT NULL
);
CREATE TABLE IF NOT EXISTS report_states (
    dat_key TEXT PRIMARY KEY,
    saved_at TEXT NOT NULL,
    n_games INTEGER NOT NULL,
    n_ok INTEGER NOT NULL,
    n_fix INTEGER NOT NULL,
    n_miss INTEGER NOT NULL,
    payload BLOB NOT NULL
);
CREATE TABLE IF NOT EXISTS collection_snapshot (
    snap_key TEXT PRIMARY KEY,
    dat_root TEXT NOT NULL,
    rom_root TEXT NOT NULL,
    payload BLOB NOT NULL
);
CREATE TABLE IF NOT EXISTS dat_set_hashes (
    dat_key TEXT PRIMARY KEY,
    mtime_ns INTEGER NOT NULL,
    size INTEGER NOT NULL,
    sha1 TEXT NOT NULL
);
"""

_LOCKS_GUARD = threading.Lock()
_PATH_LOCKS: dict[str, threading.RLock] = {}


def default_cache_db_path() -> Path:
    return app_base_dir() / CACHE_DB_FILENAME


def norm_dat_key(key: Path | str) -> str:
    return os.path.normcase(os.path.abspath(str(key)))


def db_exists(db_path: Path) -> bool:
    """Sprawdza istnienie pliku bazy bez wołania `os.path.isfile`."""
    try:
        return stat_mod.S_ISREG(os.stat(db_path).st_mode)
    except OSError:
        return False


def resolve_cache_db_path(hint: Optional[Path | str] = None) -> Path:
    if hint is None:
        return default_cache_db_path()
    p = Path(hint)
    if p.suffix.lower() in (".sqlite3", ".sqlite", ".db"):
        return p
    if p.is_dir() or not p.suffix:
        return p / CACHE_DB_FILENAME
    return p.with_suffix(".sqlite3")


def _lock_for(db_path: Path) -> threading.RLock:
    key = os.path.normcase(os.path.abspath(str(db_path)))
    with _LOCKS_GUARD:
        lk = _PATH_LOCKS.get(key)
        if lk is None:
            lk = threading.RLock()
            _PATH_LOCKS[key] = lk
        return lk


def encode_json_blob(obj: Any) -> bytes:
    raw = json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return zlib.compress(raw, level=6)


def decode_json_blob(blob: bytes) -> Any:
    return json.loads(zlib.decompress(blob).decode("utf-8"))


def _remove_corrupt_files(db_path: Path) -> None:
    for suffix in ("", "-wal", "-shm"):
        cand = Path(str(db_path) + suffix)
        try:
            cand.unlink(missing_ok=True)
        except OSError as _exc:
            log_suppressed('core.cachedb._remove_corrupt_files', _exc)


class CacheDB:
    """Thread-safe wrapper na `chd_buddy_cache.sqlite3` z auto-odbudową po błędzie."""

    def __init__(self, path: Optional[Path | str] = None, *, log=None):
        self.db_path = resolve_cache_db_path(path)
        self._lock = _lock_for(self.db_path)
        self._log = log
        self._con: Optional[sqlite3.Connection] = None
        self._open_or_recover()

    def _open_or_recover(self) -> None:
        with self._lock:
            self._close_nolock()
            try:
                self._con = open_sqlite(self.db_path, timeout=30.0)
                self._init_schema(self._con)
            except sqlite3.DatabaseError as e:
                if self._log:
                    self._log(f"Uszkodzona baza cache {self.db_path} ({e}) — odbudowuję.")
                self._close_nolock()
                _remove_corrupt_files(self.db_path)
                self._con = open_sqlite(self.db_path, timeout=30.0)
                self._init_schema(self._con)

    def _init_schema(self, con: sqlite3.Connection) -> None:
        con.executescript(_SCHEMA_SQL)
        row = con.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()
        if row is None or str(row["value"]) != str(SCHEMA_VERSION):
            con.execute(
                "INSERT OR REPLACE INTO meta(key, value) VALUES ('schema_version', ?)",
                (str(SCHEMA_VERSION),),
            )
            con.commit()

    def _close_nolock(self) -> None:
        if self._con is not None:
            close_sqlite(self._con, checkpoint=True)
            self._con = None

    def close(self) -> None:
        with self._lock:
            self._close_nolock()

    def _exec(self, fn):
        with self._lock:
            if self._con is None:
                self._open_or_recover()
            try:
                return fn(self._con)
            except sqlite3.DatabaseError:
                self._open_or_recover()
                return fn(self._con)

    def get_meta(self, key: str, default: str = "") -> str:
        def _op(con):
            row = con.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
            return str(row["value"]) if row is not None else default
        return self._exec(_op)

    def set_meta(self, key: str, value: str) -> None:
        def _op(con):
            con.execute("INSERT OR REPLACE INTO meta(key, value) VALUES (?, ?)", (key, value))
            con.commit()
        self._exec(_op)

    def delete_meta(self, key: str) -> None:
        def _op(con):
            con.execute("DELETE FROM meta WHERE key=?", (key,))
            con.commit()
        self._exec(_op)

    def get_parsed_dat(self, dat_key: str, mtime_ns: int, size: int) -> Optional[tuple[str, Any]]:
        nk = norm_dat_key(dat_key)
        def _op(con):
            row = con.execute(
                "SELECT mtime_ns, size, name, payload FROM parsed_dats WHERE dat_key=?",
                (nk,),
            ).fetchone()
            if row is None or row["mtime_ns"] != mtime_ns or row["size"] != size:
                return None
            return str(row["name"]), decode_json_blob(row["payload"])
        try:
            return self._exec(_op)
        except Exception as _exc:
            log_suppressed('core.cachedb.get_parsed_dat', _exc)
            return None

    def put_parsed_dat(self, dat_key: str, mtime_ns: int, size: int, name: str, data: Any) -> None:
        nk = norm_dat_key(dat_key)
        blob = encode_json_blob(data)
        def _op(con):
            con.execute(
                "INSERT OR REPLACE INTO parsed_dats(dat_key, mtime_ns, size, name, payload) "
                "VALUES (?, ?, ?, ?, ?)",
                (nk, int(mtime_ns), int(size), str(name), sqlite3.Binary(blob)),
            )
            con.commit()
        self._exec(_op)

    def prune_parsed_dats(self, present_keys: Iterable[str]) -> int:
        keep = {norm_dat_key(k) for k in present_keys}
        def _op(con):
            rows = con.execute("SELECT dat_key FROM parsed_dats").fetchall()
            stale = [r["dat_key"] for r in rows if r["dat_key"] not in keep]
            if stale:
                con.executemany("DELETE FROM parsed_dats WHERE dat_key=?", [(k,) for k in stale])
                con.commit()
            return len(stale)
        return self._exec(_op)

    def save_report_rows(self, rows: list[tuple[str, str, int, int, int, int, Any]]) -> None:
        encoded = [
            (
                norm_dat_key(k),
                saved_at,
                ng,
                nok,
                nfix,
                nmiss,
                sqlite3.Binary(encode_json_blob({"dat": str(k), "games": games})),
            )
            for (k, saved_at, ng, nok, nfix, nmiss, games) in rows
        ]
        def _op(con):
            con.executemany(
                "INSERT OR REPLACE INTO report_states("
                "dat_key, saved_at, n_games, n_ok, n_fix, n_miss, payload) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                encoded,
            )
            if rows:
                con.execute(
                    "INSERT OR REPLACE INTO meta(key, value) VALUES ('report_saved_at', ?)",
                    (rows[0][1],),
                )
            con.execute("DELETE FROM meta WHERE key='report_stale'")
            con.commit()
        self._exec(_op)

    def get_report_state(self, dat_key: str) -> Optional[tuple[str, Any]]:
        nk = norm_dat_key(dat_key)
        def _op(con):
            row = con.execute(
                "SELECT saved_at, payload FROM report_states WHERE dat_key=?",
                (nk,),
            ).fetchone()
            if row is None:
                return None
            decoded = decode_json_blob(row["payload"])
            if isinstance(decoded, dict) and "games" in decoded and "dat" in decoded:
                return str(row["saved_at"]), decoded["games"]
            return str(row["saved_at"]), decoded
        try:
            return self._exec(_op)
        except Exception as _exc:
            log_suppressed('core.cachedb.get_report_state', _exc)
            return None

    def get_all_report_states(
        self, keys: Optional[Iterable[str]] = None
    ) -> tuple[Optional[str], dict[str, Any]]:
        norm_to_caller = (
            {norm_dat_key(k): str(k) for k in keys} if keys is not None else None
        )
        def _op(con):
            newest: Optional[str] = None
            out: dict[str, Any] = {}
            for r in con.execute("SELECT dat_key, saved_at, payload FROM report_states"):
                nk = str(r["dat_key"])
                if norm_to_caller is not None and nk not in norm_to_caller:
                    continue
                decoded = decode_json_blob(r["payload"])
                if isinstance(decoded, dict) and "games" in decoded and "dat" in decoded:
                    orig_key = str(decoded["dat"])
                    games = decoded["games"]
                else:
                    orig_key = nk
                    games = decoded
                out_key = norm_to_caller[nk] if norm_to_caller is not None else orig_key
                out[out_key] = games
                at = str(r["saved_at"])
                if at and (newest is None or at > newest):
                    newest = at
            return newest, out
        return self._exec(_op)

    def get_all_report_counts(
        self, keys: Optional[Iterable[str]] = None
    ) -> tuple[str, dict[str, tuple[int, int, int, int]]]:
        norm_to_caller = (
            {norm_dat_key(k): str(k) for k in keys} if keys is not None else None
        )
        def _op(con):
            saved_at_row = con.execute(
                "SELECT value FROM meta WHERE key='report_saved_at'"
            ).fetchone()
            saved_at = str(saved_at_row["value"]) if saved_at_row else ""
            out: dict[str, tuple[int, int, int, int]] = {}
            for r in con.execute(
                "SELECT dat_key, saved_at, n_games, n_ok, n_fix, n_miss FROM report_states"
            ):
                nk = str(r["dat_key"])
                if norm_to_caller is not None and nk not in norm_to_caller:
                    continue
                out_key = norm_to_caller[nk] if norm_to_caller is not None else nk
                out[out_key] = (
                    int(r["n_games"]),
                    int(r["n_ok"]),
                    int(r["n_fix"]),
                    int(r["n_miss"]),
                )
                if not saved_at:
                    saved_at = str(r["saved_at"])
            return saved_at, out
        return self._exec(_op)

    def list_report_keys(self) -> list[str]:
        def _op(con):
            return [str(r["dat_key"]) for r in con.execute("SELECT dat_key FROM report_states")]
        return self._exec(_op)

    def save_snapshot_data(self, snap_key: str, dat_root: str, rom_root: str, payload: dict) -> None:
        blob = encode_json_blob(payload)
        def _op(con):
            con.execute(
                "INSERT OR REPLACE INTO collection_snapshot(snap_key, dat_root, rom_root, payload) "
                "VALUES (?, ?, ?, ?)",
                (snap_key, dat_root, rom_root, sqlite3.Binary(blob)),
            )
            con.commit()
        self._exec(_op)

    def load_snapshot_data(self, snap_key: str) -> Optional[dict]:
        def _op(con):
            row = con.execute(
                "SELECT payload FROM collection_snapshot WHERE snap_key=?",
                (snap_key,),
            ).fetchone()
            if row is None:
                return None
            return decode_json_blob(row["payload"])
        try:
            return self._exec(_op)
        except Exception:
            return None

    def load_dat_set_hashes(self) -> dict[str, tuple[int, int, str]]:
        def _op(con):
            out: dict[str, tuple[int, int, str]] = {}
            for r in con.execute("SELECT dat_key, mtime_ns, size, sha1 FROM dat_set_hashes"):
                out[str(r["dat_key"])] = (int(r["mtime_ns"]), int(r["size"]), str(r["sha1"]))
            return out
        return self._exec(_op)

    def save_dat_set_hashes(self, hashes: dict[str, tuple[int, int, str]], present: set[str]) -> None:
        filtered = {k: v for k, v in hashes.items() if k in present}
        def _op(con):
            con.execute("DELETE FROM dat_set_hashes")
            if filtered:
                con.executemany(
                    "INSERT INTO dat_set_hashes(dat_key, mtime_ns, size, sha1) VALUES (?, ?, ?, ?)",
                    [(k, int(v[0]), int(v[1]), str(v[2])) for k, v in filtered.items()],
                )
            con.commit()
        self._exec(_op)
