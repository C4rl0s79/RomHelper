"""Cache sparsowanych DAT-ów i stanów raportu oparty o bazę SQLite (`cachedb.py`)."""
from __future__ import annotations
from .diag import log_suppressed

import os
from datetime import datetime
from pathlib import Path
from typing import Optional

from .cachedb import CacheDB, default_cache_db_path, resolve_cache_db_path
from .datfile import DatGame, DatRom, parse_dat, parse_dat_header

CACHE_FILENAME = "chd_buddy_cache.sqlite3"
CACHE_DIRNAME = "dat_parse_cache"
REPORT_CACHE_DIRNAME = "report_state_cache"
CACHE_VERSION = 1

_SHARED_CACHE: Optional["DatParseCache"] = None


def cache_path() -> Path:
    return default_cache_db_path()


def cache_dir() -> Path:
    return default_cache_db_path()


def report_cache_path() -> Path:
    return default_cache_db_path()


def _tmp_for(dst: Path) -> Path:
    return dst.with_name(f"{dst.name}.{os.getpid()}.tmp")


def _drop_tmp(tmp: Path) -> None:
    try:
        tmp.unlink(missing_ok=True)
    except OSError as _exc:
        log_suppressed('core.datcache._drop_tmp', _exc)


def _serialize_games(games: list[DatGame]) -> list[dict]:
    out = []
    for g in games:
        out.append({
            "name": g.name,
            "cloneof": getattr(g, "cloneof", "") or "",
            "romof": getattr(g, "romof", "") or "",
            "isbios": bool(getattr(g, "isbios", False)),
            "isdevice": bool(getattr(g, "isdevice", False)),
            "roms": [
                {
                    "name": r.name,
                    "size": r.size,
                    "crc": r.crc,
                    "md5": r.md5,
                    "sha1": r.sha1,
                    "status": getattr(r, "status", "") or "",
                    "merge": getattr(r, "merge", "") or "",
                }
                for r in g.roms
            ],
        })
    return out


def _deserialize_games(raw: list[dict]) -> list[DatGame]:
    games: list[DatGame] = []
    for gd in raw:
        roms = []
        for rd in gd.get("roms", ()):
            kw = {
                "name": rd["name"],
                "size": rd.get("size"),
                "crc": rd.get("crc") or "",
                "md5": rd.get("md5") or "",
                "sha1": rd.get("sha1") or "",
            }
            if rd.get("status"):
                kw["status"] = rd["status"]
            if rd.get("merge"):
                kw["merge"] = rd["merge"]
            try:
                roms.append(DatRom(**kw))
            except TypeError:
                roms.append(DatRom(
                    name=rd["name"],
                    size=rd.get("size"),
                    crc=rd.get("crc") or "",
                    md5=rd.get("md5") or "",
                    sha1=rd.get("sha1") or "",
                ))
        g_kw = {"name": gd["name"], "roms": roms}
        for attr in ("cloneof", "romof", "isbios", "isdevice"):
            if attr in gd:
                g_kw[attr] = gd[attr]
        try:
            games.append(DatGame(**g_kw))
        except TypeError:
            games.append(DatGame(name=gd["name"], roms=roms))
    return games


def _compact(rep) -> dict:
    games: dict[str, dict] = {}
    for s in rep.statuses:
        val = s.state.value if hasattr(s.state, "value") else str(s.state)
        gmap = games.setdefault(s.game, {})
        gmap[s.rom.name.lower()] = val
    return games


def _expand(games: dict) -> dict:
    return {g: dict(rmap) for g, rmap in games.items()}


def counts_of_compact(games: dict) -> tuple[int, int, int, int]:
    n_games = len(games)
    n_ok = n_fix = n_miss = 0
    for rmap in games.values():
        vals = set(rmap.values())
        if vals and vals <= {"have", "have_chd"}:
            n_ok += 1
        elif "missing" in vals or "no_hash" in vals or not vals:
            n_miss += 1
        else:
            n_fix += 1
    return (n_games, n_ok, n_fix, n_miss)


def mark_report_states_stale(path: Optional[Path] = None) -> None:
    db = CacheDB(path)
    try:
        db.set_meta("report_stale", "1")
    finally:
        db.close()


def report_states_stale(path: Optional[Path] = None) -> bool:
    db_path = resolve_cache_db_path(path)
    if not db_path.is_file():
        return False
    db = CacheDB(db_path)
    try:
        return db.get_meta("report_stale", "") == "1"
    finally:
        db.close()


def save_report_states(reports, path: Optional[Path] = None) -> None:
    saved_at = datetime.now().strftime("%Y-%m-%d %H:%M")
    rows = []
    for rep in reports:
        key = str(Path(os.path.abspath(rep.entry.dat_path)))
        comp = _compact(rep)
        ng, nok, nfix, nmiss = counts_of_compact(comp)
        rows.append((key, saved_at, ng, nok, nfix, nmiss, comp))
    db = CacheDB(path)
    try:
        db.save_report_rows(rows)
    finally:
        db.close()


def load_report_state(key: str, path: Optional[Path] = None) -> Optional[dict]:
    db_path = resolve_cache_db_path(path)
    if not db_path.is_file():
        return None
    db = CacheDB(db_path)
    try:
        hit = db.get_report_state(key)
        if hit is None:
            return None
        return _expand(hit[1])
    finally:
        db.close()


def load_counts(known_keys, path: Optional[Path] = None, build_missing: bool = True):
    db_path = resolve_cache_db_path(path)
    if not db_path.is_file():
        return ("", {})
    key_set = set(known_keys) if known_keys is not None else None
    db = CacheDB(db_path)
    try:
        return db.get_all_report_counts(key_set)
    finally:
        db.close()


class LazyReportStates(dict):
    def __init__(self, known_keys=None, path: Optional[Path] = None, any_saved: bool = False):
        super().__init__()
        self._path = path
        self._known = set(known_keys) if known_keys is not None else None
        self._tried: set[str] = set()
        self._any = bool(any_saved)

    def _ensure(self, key) -> None:
        if dict.__contains__(self, key) or key in self._tried:
            return
        self._tried.add(key)
        if self._known is not None and key not in self._known:
            return
        st = load_report_state(key, path=self._path)
        if st is not None:
            dict.__setitem__(self, key, st)

    def get(self, key, default=None):
        self._ensure(key)
        return dict.get(self, key, default)

    def __getitem__(self, key):
        self._ensure(key)
        return dict.__getitem__(self, key)

    def __contains__(self, key) -> bool:
        self._ensure(key)
        return dict.__contains__(self, key)

    def setdefault(self, key, default=None):
        self._ensure(key)
        return dict.setdefault(self, key, default)

    def __bool__(self) -> bool:
        return self._any or dict.__len__(self) > 0


def states_from_reports(reports) -> dict:
    return {
        str(Path(os.path.abspath(rep.entry.dat_path))): _expand(_compact(rep))
        for rep in reports
    }


def load_report_states(path: Optional[Path] = None, known_keys=None):
    db_path = resolve_cache_db_path(path)
    if not db_path.is_file():
        return ("", {})
    saved_at, counts = load_counts(known_keys, path=db_path)
    if known_keys is not None:
        return (saved_at, LazyReportStates(known_keys, path=db_path, any_saved=bool(counts)))
    db = CacheDB(db_path)
    try:
        out = {}
        for k in db.list_report_keys():
            hit = db.get_report_state(k)
            if hit is not None:
                out[k] = _expand(hit[1])
                if not saved_at:
                    saved_at = hit[0]
        return (saved_at, out)
    finally:
        db.close()


def _sig(path: Path) -> tuple[int, int]:
    st = path.stat()
    return (st.st_mtime_ns, st.st_size)


class DatParseCache:
    def __init__(self, path: Optional[Path] = None, log=None):
        self.db_path = resolve_cache_db_path(path)
        self.dir = self.db_path
        self._db = CacheDB(self.db_path, log=log)

    def close(self) -> None:
        self._db.close()

    def get(self, dat: Path, sig=None) -> Optional[tuple[str, list[DatGame]]]:
        key = str(Path(os.path.abspath(dat)))
        try:
            mtime_ns, size = tuple(sig) if sig is not None else _sig(Path(dat))
        except OSError:
            return None
        hit = self._db.get_parsed_dat(key, int(mtime_ns), int(size))
        if hit is None:
            return None
        name, raw_games = hit
        return (name, _deserialize_games(raw_games))

    def put(self, dat: Path, name: str, games: list[DatGame], sig=None) -> None:
        key = str(Path(os.path.abspath(dat)))
        try:
            mtime_ns, size = tuple(sig) if sig is not None else _sig(Path(dat))
        except OSError:
            return
        self._db.put_parsed_dat(key, int(mtime_ns), int(size), name, _serialize_games(games))

    def parse(self, dat: Path, sig=None) -> tuple[str, list[DatGame]]:
        hit = self.get(dat, sig=sig)
        if hit is not None:
            return hit
        hdr = parse_dat_header(dat) or {}
        name = (hdr.get("name") if isinstance(hdr, dict) else str(hdr)) or Path(dat).stem
        games = list(parse_dat(dat))
        self.put(dat, name, games, sig=sig)
        return (name, games)

    def prune(self, present: set[str]) -> None:
        self._db.prune_parsed_dats(present)

    def save(self) -> None:
        return


def shared_parse_cache() -> DatParseCache:
    global _SHARED_CACHE
    if _SHARED_CACHE is None:
        _SHARED_CACHE = DatParseCache()
    return _SHARED_CACHE
