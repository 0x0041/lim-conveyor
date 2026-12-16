"""The conveyor rule, apart from the hook wrapper.

A ``delegate_task`` call that dispatches children — ``spawn`` or ``continue`` — passes only when
its text names a board card whose status is active. Card ids are ``t_`` + 8 hex chars
(``_new_task_id``, hermes_cli/kanban_db.py:994-997). The board DBs are opened read-only:
``HERMES_KANBAN_DB`` or ``<root>/kanban.db`` (``kanban_db_path``, kanban_db.py:564-567) first, then
every ``<root>/kanban/boards/<slug>/kanban.db`` that exists (``boards_root``, kanban_db.py:413-416).
Nothing here writes; a DB that cannot be read is reported to the caller instead of stopping the
other DBs from being checked. There is no settings file and no environment variable of this
plugin's own — the rule's constants live here (see README).
"""
from __future__ import annotations

import json
import os
import re
import sqlite3
from pathlib import Path

TOOL = "delegate_task"
# ``action`` enum of delegate_task: spawn | list | steer | stop | continue, default spawn
# (tools/delegate_task_tool.py:194). Only list / steer / stop are control calls over running
# children: they dispatch nothing, so no card is required. ``continue`` is a normal dispatch
# (agent/subagents/continuation.py:11 — "A continue is a normal dispatch"; :194 runs ``message``
# as the child's next turn with the full budget), so it is checked like a spawn. An unknown value
# is rejected by the tool's enum, so it is checked like a spawn too — enforce by default.
CONTROL_ACTIONS = frozenset({"list", "steer", "stop"})
ID_RE = re.compile(r"\bt_[0-9a-f]{8}\b")
ALLOWED_STATUSES = frozenset({"ready", "running", "todo"})
DB_TIMEOUT = 1.0  # seconds sqlite waits on a locked DB before raising — busy boards must not eat the hook timeout
MESSAGE_LIMIT = 600
HINT = ("Conveyor: delegation without an active board card. First create an epic and task cards "
        "(kanban_create or `hermes kanban create`), name the card id in the task and retry. "
        "Found in the task:")
WORKER_ENV = "HERMES_KANBAN_TASK"
DELEGATED_CHILD_ENV = "HERMES_DELEGATED_CHILD_CONTEXT"
# The Hermes home directory when neither HERMES_KANBAN_HOME nor HERMES_HOME is set — the same
# default Hermes itself falls back to.
DEFAULT_ROOT = "~/.hermes"


def control_action(args) -> str:
    """The control action of a call — ``list``, ``steer`` or ``stop`` — or ``""`` for a dispatch
    (``action`` absent, ``spawn``, ``continue`` or unknown). Compared the way Hermes compares it:
    lower case, no surrounding whitespace (agent/subagents/spawn.py:626)."""
    action = args.get("action")
    action = action.strip().lower() if isinstance(action, str) else ""
    return action if action in CONTROL_ACTIONS else ""


def find_ids(args) -> list[str]:
    """Card ids in the whole call text (every field of every task — for ``continue`` the id lives
    in ``message``), in order of first appearance. An id glued into a longer token (``xt_…``,
    ``t_…e``, ``t_…_1``) does not count."""
    text = json.dumps(args, ensure_ascii=False, default=str)
    seen = []
    for card_id in ID_RE.findall(text):
        if card_id not in seen:
            seen.append(card_id)
    return seen


def kanban_root() -> Path:
    """``HERMES_KANBAN_HOME``, else the root of ``HERMES_HOME`` (``<root>/profiles/<name>`` is
    ``<root>``), else :data:`DEFAULT_ROOT` — the default Hermes home — the way ``kanban_home``
    resolves it (kanban_db.py:402-410)."""
    pin = os.environ.get("HERMES_KANBAN_HOME", "").strip()
    if pin:
        return Path(pin).expanduser()
    env_home = os.environ.get("HERMES_HOME", "").strip()
    if env_home:
        env_path = Path(env_home).expanduser()
        return env_path.parent.parent if env_path.parent.name == "profiles" else env_path
    return Path(DEFAULT_ROOT).expanduser()


def db_paths(root: Path | None = None) -> list[Path]:
    """The main board DB first — always listed, a missing one is reported by
    :func:`lookup_statuses` — then the DB of every additional board that has one on disk. A board
    directory without ``kanban.db`` and the service ``_archived/`` are skipped silently: a missing
    file must not turn into an error that quietly disables the rule. A relative ``HERMES_KANBAN_DB``
    stays relative and resolves from the process cwd, exactly as Hermes does
    (``Path(pin).expanduser()``, kanban_db.py:555-556)."""
    root = kanban_root() if root is None else root
    pin = os.environ.get("HERMES_KANBAN_DB", "").strip()
    main = Path(pin).expanduser() if pin else root / "kanban.db"
    paths = [main]
    boards = root / "kanban" / "boards"
    if boards.is_dir():
        paths += sorted(child / "kanban.db" for child in boards.iterdir()
                        if child.is_dir() and (child / "kanban.db").is_file())
    return paths


def worker_task_id(env=None) -> str:
    """The card this process owns as a dispatcher-spawned worker — ``HERMES_KANBAN_TASK``, set by
    ``bind_worker_context`` in the worker's own interpreter (gateway/session_kanban.py:168-215,
    ``os.environ.update(env)`` at :214) — or ``""`` outside a worker. A delegated child marked
    ``HERMES_DELEGATED_CHILD_CONTEXT`` is not the worker itself (agent/delegation_context.py:20, 96-104)."""
    env = os.environ if env is None else env
    if env.get(DELEGATED_CHILD_ENV):
        return ""
    return (env.get(WORKER_ENV) or "").strip()


def _db_label(path: Path) -> str:
    """``<board dir>/<file>`` for the journal (``hermes/kanban.db``, ``sprint/kanban.db``); a bare
    relative name stays as is."""
    return "/".join(part for part in (path.parent.name, path.name) if part and part != ".") or str(path)


def lookup_statuses(paths, ids) -> tuple[dict[str, str], list[str]]:
    """``({id: status}, errors)``: the ids present in ``tasks`` of any DB, read-only, plus one
    line per DB that could not be read — missing, not sqlite, no ``tasks`` table, or locked by a
    writer for longer than :data:`DB_TIMEOUT`. Every line names the DB. A broken DB does not stop
    the others from being checked; what an error means is the caller's decision."""
    found: dict[str, str] = {}
    errors: list[str] = []
    marks = ",".join("?" * len(ids))
    for path in paths:
        path = Path(path)
        try:
            conn = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=DB_TIMEOUT)
            try:
                rows = conn.execute(f"SELECT id, status FROM tasks WHERE id IN ({marks})", ids).fetchall()
            finally:
                conn.close()
        except (sqlite3.Error, OSError, ValueError) as exc:
            errors.append(f"{_db_label(path)}: {type(exc).__name__}: {exc}")
            continue
        for card_id, status in rows:
            found.setdefault(card_id, status)
    return found, errors


def decide(ids, statuses, allowed, errors=()) -> tuple[str, str]:
    """``("PASS", "")`` when at least one named id exists with an allowed status. Otherwise, when
    some DB could not be read, ``("PASS_ERROR", "")`` — the check is incomplete, so the call is
    not blocked and the wrapper logs the first error. Otherwise ``("BLOCK", message)``; the
    message lists every id with its status — or "nothing"."""
    if any(statuses.get(card_id) in allowed for card_id in ids):
        return "PASS", ""
    if errors:
        return "PASS_ERROR", ""
    listed = ", ".join(
        f"{card_id} ({statuses[card_id]})" if card_id in statuses else f"{card_id} (not on board)"
        for card_id in ids
    ) or "nothing"
    return "BLOCK", f"{HINT} {listed}."[:MESSAGE_LIMIT]
