"""Snapshot kolekcji zapisywany w dedykowanej bazie SQLite (`chd_buddy_cache.sqlite3`)."""
from __future__ import annotations

import os
from datetime import datetime
from pathlib import Path
from typing import Optional

from .cachedb import CacheDB, db_exists, default_cache_db_path, resolve_cache_db_path
from .diag import log_suppressed

SNAPSHOT_FILENAME = "chd_buddy_cache.sqlite3"
SNAPSHOT_KEY = "default"
SNAPSHOT_VERSION = 2

_EXTRA = ("arcade_format", "_fmt_applied")


class _Snapshot(dict):
    """Słownik snapshotu z dostępem zarówno przez atrybuty (`snap.entries`),
    jak i klucze (`snap["entries"]`)."""

    def __getattr__(self, name: str):
        try:
            return self[name]
        except KeyError:
            raise AttributeError(name) from None


def snapshot_path() -> Path:
    return default_cache_db_path()


def _snap_db_path(path: Optional[Path] = None) -> Path:
    return resolve_cache_db_path(path if path is not None else snapshot_path())


def _norm(p) -> str:
    return os.path.normcase(os.path.abspath(str(p))) if p else ""


def _entry_rec(e) -> dict:
    rec = {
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
    for f in _EXTRA:
        if hasattr(e, f):
            rec[f] = getattr(e, f)
    return rec


def _entry_from(rec: dict):
    from .datstore import DatEntry

    e = DatEntry(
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
    for f in _EXTRA:
        if f in rec:
            setattr(e, f, rec[f])
    return e


def _encode_tosort(tosort) -> list:
    out = []
    for item in tosort or ():
        if isinstance(item, (list, tuple)):
            out.append(list(item))
        else:
            out.append(str(item))
    return out


def _decode_tosort(raw) -> list:
    out = []
    for item in raw or ():
        if isinstance(item, list):
            out.append(tuple(item))
        else:
            out.append(item)
    return out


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
) -> bool:
    dr = _norm(dat_root)
    rr = _norm(rom_root)
    payload = {
        "version": SNAPSHOT_VERSION,
        "saved_at": datetime.now().isoformat(timespec="seconds"),
        "dat_root": dr,
        "rom_root": rr,
        "entries": [_entry_rec(e) for e in entries],
        "skip": dict(skip or {}),
        "tosort": _encode_tosort(tosort),
        "order": order,
        "failed": [str(p) for p in (failed or ())],
    }
    try:
        db = CacheDB(_snap_db_path(path))
        try:
            db.save_snapshot_data(SNAPSHOT_KEY, dr, rr, payload)
        finally:
            db.close()
        return True
    except Exception as _exc:
        log_suppressed("core.snapshot.save_snapshot", _exc)
        return False


def load_snapshot(dat_root, rom_root, path: Optional[Path] = None):
    db_path = _snap_db_path(path)
    if not db_exists(db_path):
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
    try:
        entries = [_entry_from(r) for r in data.get("entries") or ()]
    except (KeyError, TypeError):
        return None
    if not entries:
        return None
    return _Snapshot(
        saved_at=data.get("saved_at", ""),
        entries=entries,
        skip=dict(data.get("skip") or {}),
        tosort=_decode_tosort(data.get("tosort")),
        order=data.get("order"),
        failed=list(data.get("failed") or []),
    )


def update_snapshot(path: Optional[Path] = None, **changes) -> None:
    db_path = _snap_db_path(path)
    if not db_exists(db_path):
        return
    db = CacheDB(db_path)
    try:
        data = db.load_snapshot_data(SNAPSHOT_KEY)
        if not isinstance(data, dict) or data.get("version") != SNAPSHOT_VERSION:
            return
        for k, v in changes.items():
            if k == "skip" and isinstance(v, dict):
                data.setdefault("skip", {}).update(v)
            elif k == "entries":
                data["entries"] = [_entry_rec(e) for e in v]
            elif k == "tosort":
                data["tosort"] = _encode_tosort(v)
            elif k == "failed":
                data["failed"] = [str(p) for p in (v or ())]
            else:
                data[k] = v
        data["saved_at"] = datetime.now().isoformat(timespec="seconds")
        db.save_snapshot_data(
            SNAPSHOT_KEY,
            str(data.get("dat_root", "")),
            str(data.get("rom_root", "")),
            data,
        )
    finally:
        db.close()
