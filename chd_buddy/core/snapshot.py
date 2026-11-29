"""Snapshot kolekcji zapisywany w dedykowanej bazie SQLite (`chd_buddy_cache.sqlite3`)."""
from __future__ import annotations

import os
from datetime import datetime
from pathlib import Path
from typing import Optional

from .cachedb import CacheDB, default_cache_db_path, resolve_cache_db_path

SNAPSHOT_FILENAME = "chd_buddy_cache.sqlite3"
SNAPSHOT_KEY = "default"
SNAPSHOT_VERSION = 1


def snapshot_path() -> Path:
    return default_cache_db_path()


def _norm(p) -> str:
    return os.path.normcase(os.path.abspath(str(p))) if p else ""


def _entry_rec(e) -> dict:
    return {
        "dat_path": str(e.dat_path),
        "target_dir": str(e.target_dir),
        "name": e.name,
        "subdir_per_game": bool(getattr(e, "subdir_per_game", True)),
        "store_format": str(getattr(e, "store_format", "keep") or "keep"),
        "meta": dict(getattr(e, "meta", None) or {}),
        "n_games": int(getattr(e, "game_count", -1)),
        "n_roms": int(getattr(e, "rom_count", -1)),
        "cache_sig": list(getattr(e, "cache_sig", ()) or ()),
    }


def _entry_from(rec: dict):
    from .datstore import DatEntry
    return DatEntry(
        dat_path=Path(rec["dat_path"]),
        name=rec["name"],
        target_dir=Path(rec["target_dir"]),
        subdir_per_game=bool(rec.get("subdir_per_game", True)),
        store_format=str(rec.get("store_format", "keep") or "keep"),
        games=[],
        meta=dict(rec.get("meta") or {}),
        n_games=int(rec.get("n_games", -1)),
        n_roms=int(rec.get("n_roms", -1)),
        cache_sig=tuple(rec.get("cache_sig") or ()),
    )


def save_snapshot(
    entries,
    dat_root,
    rom_root,
    *,
    skip: Optional[dict] = None,
    tosort: Optional[list] = None,
    order=None,
    failed=None,
    path: Optional[Path] = None,
) -> None:
    dr = _norm(dat_root)
    rr = _norm(rom_root)
    payload = {
        "version": SNAPSHOT_VERSION,
        "saved_at": datetime.now().strftime("%Y-%m-%d %H:%M"),
        "dat_root": dr,
        "rom_root": rr,
        "entries": [_entry_rec(e) for e in entries],
        "skip": dict(skip or {}),
        "tosort": [str(x) for x in (tosort or [])],
        "order": list(order) if order is not None else [],
        "failed": list(failed) if failed is not None else [],
    }
    db = CacheDB(path)
    try:
        db.save_snapshot_data(SNAPSHOT_KEY, dr, rr, payload)
    finally:
        db.close()


def load_snapshot(dat_root, rom_root, path: Optional[Path] = None):
    db_path = resolve_cache_db_path(path)
    if not db_path.is_file():
        return None
    db = CacheDB(db_path)
    try:
        data = db.load_snapshot_data(SNAPSHOT_KEY)
    finally:
        db.close()
    if not isinstance(data, dict):
        return None
    if data.get("version") != SNAPSHOT_VERSION:
        return None
    if data.get("dat_root") != _norm(dat_root) or data.get("rom_root") != _norm(rom_root):
        return None
    return {
        "saved_at": data.get("saved_at", ""),
        "entries": [_entry_from(r) for r in data.get("entries", ())],
        "skip": dict(data.get("skip") or {}),
        "tosort": [Path(x) for x in data.get("tosort", ())],
        "order": list(data.get("order") or []),
        "failed": list(data.get("failed") or []),
    }


def update_snapshot(path: Optional[Path] = None, **changes) -> None:
    db_path = resolve_cache_db_path(path)
    if not db_path.is_file():
        return
    db = CacheDB(db_path)
    try:
        data = db.load_snapshot_data(SNAPSHOT_KEY)
        if not isinstance(data, dict):
            return
        for k, v in changes.items():
            if k == "entries":
                data["entries"] = [_entry_rec(e) for e in v]
            elif k == "tosort":
                data["tosort"] = [str(x) for x in (v or [])]
            else:
                data[k] = v
        data["saved_at"] = datetime.now().strftime("%Y-%m-%d %H:%M")
        db.save_snapshot_data(
            SNAPSHOT_KEY,
            str(data.get("dat_root", "")),
            str(data.get("rom_root", "")),
            data,
        )
    finally:
        db.close()
