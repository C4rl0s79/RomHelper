"""Wspólny konfigurator połączeń SQLite (WAL, busy_timeout) i rejestr zamykania.

Wszystkie bazy SQLite w chd_buddy (`FileIndex` oraz `CacheDB`) otwierane są
przez `open_sqlite()`, co gwarantuje:
  - tryb `WAL` (równoległe odczyty bez blokowania przez zapis),
  - `synchronous = NORMAL`, `busy_timeout = 15000 ms`, `temp_store = MEMORY`,
  - śledzenie otwartych połączeń przez słabe referencje i bezpieczny checkpoint
    + zamknięcie przy kończeniu procesu (zamiast twardego `os._exit`).
"""
from __future__ import annotations
from .diag import log_suppressed

import atexit
import sqlite3
import threading
import weakref
from pathlib import Path
from typing import Callable

DEFAULT_BUSY_TIMEOUT_MS = 15_000


class _TrackedConnection(sqlite3.Connection):
    """Podklasa `sqlite3.Connection` obsługująca `weakref`."""


_LOCK = threading.Lock()
_CONNECTIONS: "weakref.WeakSet[_TrackedConnection]" = weakref.WeakSet()
_SHUTDOWN_HOOKS: list[Callable[[], None]] = []
_SHUTDOWN_DONE = False


def open_sqlite(
    path: Path | str,
    *,
    timeout: float = 30.0,
    busy_timeout_ms: int = DEFAULT_BUSY_TIMEOUT_MS,
    row_factory=sqlite3.Row,
    check_same_thread: bool = False,
) -> sqlite3.Connection:
    """Otwiera połączenie SQLite z bezpiecznymi ustawieniami WAL i rejestruje je."""
    p = Path(path)
    if str(p) != ":memory:":
        p.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(
        str(p),
        timeout=timeout,
        check_same_thread=check_same_thread,
        factory=_TrackedConnection,
    )
    if row_factory is not None:
        con.row_factory = row_factory
    try:
        con.execute("PRAGMA journal_mode=WAL")
        con.execute("PRAGMA synchronous=NORMAL")
        con.execute(f"PRAGMA busy_timeout={int(busy_timeout_ms)}")
        con.execute("PRAGMA temp_store=MEMORY")
    except sqlite3.Error as _exc:
        # Np. dla trybu tylko do odczytu lub bazy tymczasowej
        log_suppressed('core.db.open_sqlite', _exc)
    with _LOCK:
        _CONNECTIONS.add(con)
    return con


def close_sqlite(con: sqlite3.Connection | None, *, checkpoint: bool = True) -> None:
    """Bezpiecznie wykonuje checkpoint WAL i zamyka połączenie SQLite."""
    if con is None:
        return
    try:
        if checkpoint:
            try:
                con.execute("PRAGMA wal_checkpoint(PASSIVE)")
            except sqlite3.Error as _exc:
                log_suppressed('core.db.close_sqlite', _exc)
        con.close()
    except sqlite3.Error as _exc:
        log_suppressed('core.db.close_sqlite', _exc)
    finally:
        with _LOCK:
            _CONNECTIONS.discard(con)  # type: ignore[arg-type]


def register_shutdown_hook(fn: Callable[[], None]) -> None:
    """Rejestruje callback wykonywany raz podczas zamykania aplikacji."""
    with _LOCK:
        if fn not in _SHUTDOWN_HOOKS:
            _SHUTDOWN_HOOKS.append(fn)


def close_all_connections(*, checkpoint: bool = True) -> int:
    """Zamyka wszystkie aktywne połączenia SQLite utworzone przez `open_sqlite`."""
    with _LOCK:
        conns = list(_CONNECTIONS)
    closed = 0
    for con in conns:
        close_sqlite(con, checkpoint=checkpoint)
        closed += 1
    return closed


def run_shutdown_sequence() -> None:
    """Wykonuje zarejestrowane hooki porządkowe i zamyka otwarte bazy SQLite."""
    global _SHUTDOWN_DONE
    with _LOCK:
        if _SHUTDOWN_DONE:
            return
        _SHUTDOWN_DONE = True
        hooks = list(_SHUTDOWN_HOOKS)
    for fn in reversed(hooks):
        try:
            fn()
        except Exception as _exc:
            log_suppressed('core.db.run_shutdown_sequence', _exc)
    close_all_connections(checkpoint=True)


atexit.register(run_shutdown_sequence)
