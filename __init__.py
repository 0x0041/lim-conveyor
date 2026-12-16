"""lim-conveyor — delegation discipline as a Hermes plugin hook (see README.md).

Hook contract (Hermes sources at the time of writing; line numbers may drift):
  pre_tool_call(tool_name, args, task_id, session_id, tool_call_id, turn_id, api_request_id,
                middleware_trace, conversation_id, ...)          — hermes_cli/plugins.py:1304-1324
      returns {"action": "block", "message"} to veto (plugins.py:1345-1348), None to proceed
  ``args`` is always a dict: Hermes passes ``args if isinstance(args, dict) else {}`` (plugins.py:1321).

:func:`check` is the rule; ``home`` (the Hermes root the journal goes to) is an explicit parameter
so tests redirect the journal without any environment variable. :func:`_pre_tool_call` is the
registered hook and calls ``check`` with the production default — the board root.

Failure policy (the owner's decision): only a healthy check enforces the rule. A board DB that cannot
be read is reported and the other DBs are still checked; a call that names no active card while
some DB stayed unread is passed as ``PASS_ERROR`` with the first error in the journal. Any other
error inside the hook — a bug — is logged (``ERROR`` line in the journal and the Python log) and
the call goes through. (Hermes itself fails closed on a hook that raises or times out,
hermes_cli/plugins_dispatch.py:60; a timeout is outside our control.)
"""
from __future__ import annotations

import logging
from pathlib import Path

from .limconveyor import log_line, log_path
from .limconveyor import policy

log = logging.getLogger(__name__)


def check(tool_name=None, args=None, session_id="", home=None, **kwargs):
    """Block directive or None. Only ``delegate_task`` is inspected; every other tool is None
    before the board DB is touched. ``home`` — the root the journal goes to (``<home>/logs/``);
    ``None`` means the board root from :func:`policy.kanban_root`."""
    log_file = log_path(Path(policy.DEFAULT_ROOT).expanduser())  # fallback if the root itself fails
    try:
        log_file = log_path(policy.kanban_root() if home is None else Path(home))
        if tool_name != policy.TOOL:
            return None
        action = policy.control_action(args)
        if action:
            log_line(log_file, "PASS_CONTROL", session_id, note=action)
            return None
        if policy.worker_task_id():
            log_line(log_file, "PASS_WORKER", session_id)
            return None
        ids = policy.find_ids(args)
        found, errors = policy.lookup_statuses(policy.db_paths(), ids) if ids else ({}, [])
        verdict, message = policy.decide(ids, found, policy.ALLOWED_STATUSES, errors)
        if verdict == "PASS_ERROR":
            log.error("lim-conveyor: the board could not be read in full (%s); delegation could not "
                      "be verified to the end - the call went through", errors[0])
            log_line(log_file, "ERROR", session_id, error=errors[0])
        log_line(log_file, verdict, session_id, ids={card_id: found.get(card_id, "?") for card_id in ids})
        return {"action": "block", "message": message} if verdict == "BLOCK" else None
    except Exception as exc:  # a broken check must never block the tool — deliberate fail-open
        log.error("lim-conveyor: the delegate_task check failed; the call went through unchecked: %s", exc)
        log_line(log_file, "ERROR", session_id, error=f"{type(exc).__name__}: {exc}")
        return None


def _pre_tool_call(tool_name=None, args=None, session_id="", **kwargs):
    """The registered hook: the rule with its production journal — no parameters of our own."""
    return check(tool_name=tool_name, args=args, session_id=session_id, **kwargs)


def register(ctx) -> None:
    ctx.register_hook("pre_tool_call", _pre_tool_call)
