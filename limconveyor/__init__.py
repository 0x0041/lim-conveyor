"""lim-conveyor — the journal for the delegation rule (see README.md).

There is no settings file and no environment variable of this plugin's own on purpose (README,
"Why there is no settings file"): the rule's constants live in :mod:`policy`. The journal is
``<root>/logs/lim-conveyor.log`` with the same ``<root>`` as the board DBs
(:func:`policy.kanban_root`); tests pass a temporary root to the hook's ``check`` directly.
Nothing here raises on an unwritable file — a line that cannot be written is dropped.
"""
from __future__ import annotations

import os
import threading
from datetime import datetime
from pathlib import Path

LOG_NAME = "lim-conveyor.log"
LINE_LIMIT = 200

_write_lock = threading.Lock()


def log_path(root: Path) -> Path:
    """``<root>/logs/lim-conveyor.log``."""
    return Path(root) / "logs" / LOG_NAME


def now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def append_line(path, line: str) -> None:
    """Append one journal line cut to ``LINE_LIMIT``; the file is created with mode 0600. Never raises."""
    try:
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        opener = lambda name, flags: os.open(name, flags, 0o600)  # noqa: E731
        with _write_lock, open(path, "a", encoding="utf-8", opener=opener) as handle:
            handle.write(line[:LINE_LIMIT].rstrip() + "\n")
    except (OSError, TypeError, ValueError):
        pass


def log_line(path, verdict: str, session_id: str = "", ids: dict | None = None, error: str = "",
             note: str = "") -> None:
    """One journal line: time, first eight characters of the session id, verdict, then the error
    (``error=…``), or a note (``note=…``, the control action), or the ids with their statuses
    (``?`` — not on the board, ``-`` — none named). Task text is never written here."""
    found = ",".join(f"{card_id}:{status}" for card_id, status in (ids or {}).items()) or "-"
    tail = f"error={error}" if error else f"note={note}" if note else f"ids={found}"
    append_line(path, f"{now_iso()} sid={str(session_id or '-')[:8]} {verdict} {tail}")
