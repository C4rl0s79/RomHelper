"""Cache sparsowanych DAT-ów i stanów raportu oparty o bazę SQLite (`cachedb.py`)."""
from __future__ import annotations

import os
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Optional

from .cachedb import (
    CacheDB,
    db_exists,
    default_cache_db_path,
    norm_dat_key,
    resolve_cache_db_path,
)
from .datfile import DatGame, DatRom, parse_dat, parse_dat_header
from .diag import log_suppressed

CACHE_FILENAME = "chd_buddy_cache.sqlite3"
CACHE_DIRNAME = "dat_parse_cache"
REPORT_CACHE_FILENAME = "report_state_cache.pkl"
REPORT_STATES_DIRNAME = "report_states"
REPORT_CACHE_DIRNAME = "report_state_cache"
COUNTS_FILENAME = "_counts.idx"
CACHE_VERSION = 5

_SHARED_PARSE_CACHE: Optional["DatParseCache"] = None


def cache_path() -> Path:
    return default_cache_db_path()


def cache_dir() -> Path:
    return default_cache_db_path()


def report_cache_path() -> Path:
    return default_cache_db_path()


def _report_db_path(path: Optional[Path] = None) -> Path:
    return resolve_cache_db_path(path if path is not None else report_cache_path())


def _parse_db_path(path: Optional[Path] = None) -> Path:
    return resolve_cache_db_path(path if path is not None else cache_dir())


def _tmp_for(dst: Path) -> Path:
    return dst.with_name(f"{dst.name}.{os.getpid()}.tmp")


def _drop_tmp(tmp: Path) -> None:
    try:
        tmp.unlink(missing_ok=True)
    except OSError as _exc:
        log_suppressed("core.datcache._drop_tmp", _exc)


def _serialize_rom(r: DatRom) -> dict:
    return {
        "name": r.name,
        "size": r.size,
        "crc": r.crc,
        "md5": r.md5,
        "sha1": r.sha1,
        "disk": bool(getattr(r, "disk", False)),
        "merge": getattr(r, "merge", "") or "",
    }


def _deserialize_rom(rd: dict) -> DatRom:
    return DatRom(
        name=rd["name"],
        size=int(rd.get("size") or 0),
        crc=rd.get("crc") or "",
        md5=rd.get("md5") or "",
        sha1=rd.get("sha1") or "",
        disk=bool(rd.get("disk", False)),
        merge=rd.get("merge") or "",
    )


def _serialize_games(games: list[DatGame]) -> list[dict]:
    out = []
    for g in games:
        out.append({
            "name": g.name,
            "cloneof": getattr(g, "cloneof", "") or "",
            "romof": getattr(g, "romof", "") or "",
            "isbios": bool(getattr(g, "isbios", False)),
            "roms": [_serialize_rom(r) for r in g.roms],
            "disks": [_serialize_rom(d) for d in getattr(g, "disks", ())],
        })
    return out


def _deserialize_games(raw: list[dict]) -> list[DatGame]:
    games: list[DatGame] = []
    for gd in raw:
        roms = [_deserialize_rom(rd) for rd in gd.get("roms", ())]
        disks = [_deserialize_rom(dd) for dd in gd.get("disks", ())]
        games.append(DatGame(
            name=gd["name"],
            roms=roms,
            cloneof=gd.get("cloneof") or "",
            romof=gd.get("romof") or "",
            isbios=bool(gd.get("isbios", False)),
            disks=disks,
        ))
    return games


def _compact(rep) -> dict:
    games: dict[str, dict] = {}
    for s in rep.statuses:
        val = s.state.value if hasattr(s.state, "value") else str(s.state)
        games.setdefault(s.game, {})[s.rom.name.lower()] = [
            val,
            getattr(s, "source_path", "") or "",
            getattr(s, "member", "") or "",
            int(bool(getattr(s, "via_chd", False))),
            int(bool(getattr(s, "via_archive", False))),
            int(bool(getattr(s, "archive_names_ok", True))),
        ]
    return games


def _expand(games: dict) -> dict:
    """Zapisany (zwarty) stan DAT-u → {gra: {rom_lower: status}} dla okna."""
    from .matcher import RomState

    out: dict[str, dict] = {}
    for g, roms in (games or {}).items():
        gmap: dict = {}
        for rn, v in roms.items():
            if isinstance(v, (list, tuple)) and v:
                gmap[rn] = SimpleNamespace(
                    state=RomState(v[0]),
                    source_path=v[1] if len(v) > 1 else "",
                    member=v[2] if len(v) > 2 else "",
                    via_chd=bool(v[3]) if len(v) > 3 else False,
                    via_archive=bool(v[4]) if len(v) > 4 else False,
                    archive_names_ok=bool(v[5]) if len(v) > 5 else True,
                )
            else:
                gmap[rn] = SimpleNamespace(
                    state=RomState(v),
                    source_path="",
                    member="",
                    via_chd=False,
                    via_archive=False,
                    archive_names_ok=True,
                )
        out[g] = gmap
    return out


def counts_of_compact(games: dict) -> tuple[int, int, int, int]:
    """(gry, komplet, do naprawy, brak) ze ZWARTEGO stanu DAT-u."""
    from .matcher import RomState, game_stats_from_states

    return tuple(game_stats_from_states({
        g: {
            rn: RomState(v[0] if isinstance(v, (list, tuple)) and v else v)
            for rn, v in roms.items()
        }
        for g, roms in (games or {}).items()
    }))


def mark_report_states_stale(path: Optional[Path] = None) -> None:
    db = CacheDB(_report_db_path(path))
    try:
        db.set_meta("report_stale", "1")
    finally:
        db.close()


def report_states_stale(path: Optional[Path] = None) -> bool:
    db_path = _report_db_path(path)
    if not db_exists(db_path):
        return False
    db = CacheDB(db_path)
    try:
        return db.get_meta("report_stale", "") == "1"
    finally:
        db.close()


def save_report_states(reports, path: Optional[Path] = None) -> None:
    saved_at = datetime.now().isoformat(timespec="seconds")
    rows = []
    for rep in reports:
        key = str(Path(os.path.abspath(rep.entry.dat_path)))
        comp = _compact(rep)
        ng, nok, nfix, nmiss = counts_of_compact(comp)
        rows.append((key, saved_at, ng, nok, nfix, nmiss, comp))
    db = CacheDB(_report_db_path(path))
    try:
        db.save_report_rows(rows)
    finally:
        db.close()


def load_report_state(key: str, path: Optional[Path] = None) -> Optional[dict]:
    db_path = _report_db_path(path)
    if not db_exists(db_path):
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
    db_path = _report_db_path(path)
    if not db_exists(db_path):
        return (None, {})
    db = CacheDB(db_path)
    try:
        saved_at, counts = db.get_all_report_counts(known_keys)
        return (saved_at or None, counts)
    finally:
        db.close()


class LazyStates(dict):
    """Stan DAT-ów wczytywany PRZY PIERWSZYM UŻYCIU, DAT po DAT-cie."""

    def __init__(
        self,
        known_keys=None,
        path: Optional[Path] = None,
        any_saved: bool = False,
    ):
        super().__init__()
        self._path = path
        self._known = (
            {norm_dat_key(k) for k in known_keys} if known_keys is not None else None
        )
        self._tried: set[str] = set()
        self._any = bool(any_saved)

    def _ensure(self, key) -> None:
        if dict.__contains__(self, key) or key in self._tried:
            return
        self._tried.add(key)
        if self._known is not None and norm_dat_key(key) not in self._known:
            return
        st = load_report_state(key, self._path)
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


LazyReportStates = LazyStates


def states_from_reports(reports) -> dict:
    return {
        str(Path(os.path.abspath(rep.entry.dat_path))): _expand(_compact(rep))
        for rep in reports
    }


def load_report_states(path: Optional[Path] = None, known_keys=None):
    db_path = _report_db_path(path)
    if not db_exists(db_path):
        return (None, {})
    db = CacheDB(db_path)
    try:
        saved_at, raw = db.get_all_report_states(known_keys)
        if not raw:
            return (None, {})
        out = {k: _expand(games) for k, games in raw.items()}
        return (saved_at, out)
    finally:
        db.close()


def _sig(path: Path) -> tuple[int, int]:
    st = path.stat()
    return (st.st_mtime_ns, st.st_size)


class DatParseCache:
    def __init__(self, path: Optional[Path] = None, log=None):
        self.db_path = _parse_db_path(path)
        self.dir = self.db_path
        self._db = CacheDB(self.db_path, log=log)

    def __enter__(self) -> "DatParseCache":
        return self

    def __exit__(self, *exc) -> None:
        self.close()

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
    global _SHARED_PARSE_CACHE
    if _SHARED_PARSE_CACHE is None:
        _SHARED_PARSE_CACHE = DatParseCache()
    return _SHARED_PARSE_CACHE
