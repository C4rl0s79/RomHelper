"""Centralny moduł diagnostyczny (logging) dla chd_buddy.

Zastępuje ciche bloki ``except ...: pass`` lekkim logowaniem na poziomie DEBUG.
Domyślnie nie zaśmieca wyjścia użytkownika (``NullHandler``); po ustawieniu
zmiennej środowiskowej ``ROMHELPER_DEBUG=1`` lub wywołaniu
``configure_diagnostics()`` zapisuje tłumione wyjątki do strumienia lub pliku.
"""
from __future__ import annotations

import logging
import os
import threading
from collections import Counter
from pathlib import Path
from typing import Optional

_ROOT_NAME = "chd_buddy"
_LOCK = threading.Lock()
_COUNTS: Counter[str] = Counter()

_logger = logging.getLogger(_ROOT_NAME)
if not _logger.handlers:
    _logger.addHandler(logging.NullHandler())


def get_logger(name: str = _ROOT_NAME) -> logging.Logger:
    if not name or name == _ROOT_NAME:
        return logging.getLogger(_ROOT_NAME)
    if name.startswith(_ROOT_NAME + "."):
        return logging.getLogger(name)
    return logging.getLogger(f"{_ROOT_NAME}.{name}")


def configure_diagnostics(*, log_file: Optional[Path] = None,
                          level: Optional[int] = None,
                          stderr: bool = False) -> logging.Logger:
    logger = logging.getLogger(_ROOT_NAME)
    if level is None:
        env = os.environ.get("ROMHELPER_DEBUG", "").strip().lower()
        level = logging.DEBUG if env in ("1", "true", "yes", "debug") else logging.INFO
    logger.setLevel(level)
    fmt = logging.Formatter("%(asctime)s [%(levelname)s] %(name)s: %(message)s")
    if log_file is not None:
        log_file = Path(log_file)
        log_file.parent.mkdir(parents=True, exist_ok=True)
        fh = logging.FileHandler(log_file, encoding="utf-8")
        fh.setFormatter(fmt)
        logger.addHandler(fh)
    if stderr:
        sh = logging.StreamHandler()
        sh.setFormatter(fmt)
        logger.addHandler(sh)
    return logger


def log_suppressed(context: str, exc: BaseException) -> None:
    try:
        with _LOCK:
            _COUNTS[context] += 1
        _logger.debug("[%s] %s: %s", context, type(exc).__name__, exc)
    except Exception:
        return


def suppressed_counts() -> dict[str, int]:
    with _LOCK:
        return dict(_COUNTS)


def reset_suppressed_counts() -> None:
    with _LOCK:
        _COUNTS.clear()


if os.environ.get("ROMHELPER_DEBUG", "").strip().lower() in ("1", "true", "yes", "debug"):
    configure_diagnostics(level=logging.DEBUG, stderr=True)
