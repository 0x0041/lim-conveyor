# lim-conveyor — delegation discipline

A hook-only Hermes plugin (no tools). It refuses a `delegate_task` call that would spawn a subagent
without naming an active card of the built-in kanban board. **Shipped disabled** — the owner enables
it: `hermes plugins enable lim-conveyor`. The only off switch is `hermes plugins disable lim-conveyor`
(the owner's action); there is no settings file and no environment variable of the plugin's own, and
nothing else is read (see [Why there is no settings file](#why-there-is-no-settings-file)).

## What is enforced

A **dispatching** `delegate_task` call — without an `action` field, with `action: "spawn"` or with
`action: "continue"` — is rejected when its text names no active card of the built-in kanban board:
the `pre_tool_call` hook returns `{"action": "block", "message": …}`, and the message reaches the
model as the tool result. `continue` is not a control action but an ordinary dispatch: the
continuation gets its new task in `message`, and Hermes itself treats it as a dispatch
(`agent/subagents/continuation.py:11` — "A continue is a normal dispatch: closed-chat refusal,
capacity, depth and the spawn pause all apply"; `:194` runs `message` as the child's next turn with
the full budget), so the card id is searched for in the whole call text — for `continue` it lives in
`message`. **Control** calls (`action: list | steer | stop`) spawn nothing and are not checked: a
running child can always be stopped or steered. Every other tool is left alone and the board DB is
not opened for it.

## How the decision is made

1. The tool is not `delegate_task` → pass.
2. Control call: `action`, lower-cased and stripped the way Hermes does it
   (`agent/subagents/spawn.py:626`), is one of `list`, `steer`, `stop` (the tool's enum is
   `spawn | list | steer | stop | continue`, default `spawn` — `tools/delegate_task_tool.py:194`)
   → pass without reading the DB, `PASS_CONTROL` in the journal. `continue` and an unknown value are
   checked as a dispatch (the tool rejects an unknown value by its enum anyway — nothing is spawned).
3. A board worker session (see below) → pass without a card check, `PASS_WORKER`.
4. The whole call text is collected with one `json.dumps(…, ensure_ascii=False)` (every field; Hermes
   always hands the hook a dict — `hermes_cli/plugins.py:1321`) and searched for card ids —
   `\bt_[0-9a-f]{8}\b`. The format comes from `_new_task_id` (`"t_" + secrets.token_hex(4)`,
   `hermes_cli/kanban_db.py:994-997`). An id glued into a longer token (`xt_…`, `t_…e`, `t_…_1`,
   upper case) does not count. An empty call — no ids → block with "nothing".
5. Every id found is looked up **read-only**
   (`sqlite3.connect('file:…?mode=ro', uri=True, timeout=1.0)`, table `tasks`, columns `id`,
   `status`). The DBs are checked one by one, each in its own `try/except`: first the main one —
   `HERMES_KANBAN_DB`, else `<root>/kanban.db` (`kanban_db_path`, `kanban_db.py:564-567`) — then
   `<root>/kanban/boards/<slug>/kanban.db` of every additional board **whose DB file exists on disk**
   (`boards_root`, `kanban_db.py:413-416`). A board directory without a DB and the service
   `_archived/` are skipped silently; an error in one DB does not stop the others from being checked.
   Symlinks to a DB are followed (`Path.resolve()`); spaces and non-ASCII characters in the path are
   URI-encoded. `<root>` is `HERMES_KANBAN_HOME`, else the root of `HERMES_HOME`
   (`<root>/profiles/<name>` → `<root>`), else the default Hermes home (`kanban_home`,
   `kanban_db.py:402-410`). A relative `HERMES_KANBAN_DB` resolves from the process cwd — exactly as
   Hermes does (`Path(pin).expanduser()`, `kanban_db.py:555-556`).
6. Verdict:
   - **pass** (`PASS`) when at least one id exists in a DB and its status is `ready`, `running` or
     `todo` (the constant `ALLOWED_STATUSES` in `limconveyor/policy.py`);
   - otherwise, if some DB could not be read — **pass** (`PASS_ERROR`) with an `ERROR` line: the
     check could not be completed, so blocking is not allowed;
   - otherwise — **block** with a message (≤ 600 characters):

   > Conveyor: delegation without an active board card. First create an epic and task cards
   > (kanban_create or `hermes kanban create`), name the card id in the task and retry.
   > Found in the task: t_0a1b2c3d (done), t_000000ff (not on board).  — or "nothing".

Without a single id — block without touching the DB.

## Parameters

There is no settings file and no environment variable of the plugin's own. The rule's constants live
in `limconveyor/policy.py`:

| Constant | Value | Meaning |
|---|---|---|
| `TOOL` | `delegate_task` | the only tool the hook inspects |
| `CONTROL_ACTIONS` | `list`, `steer`, `stop` | actions that pass without a card |
| `ID_RE` | `\bt_[0-9a-f]{8}\b` | card id format |
| `ALLOWED_STATUSES` | `ready`, `running`, `todo` | statuses that count as an active card |
| `DB_TIMEOUT` | `1.0` s | how long sqlite waits on a locked DB before raising |
| `MESSAGE_LIMIT` | `600` | block message length limit |
| `HINT` | see above | the fixed part of the block message |
| `DEFAULT_ROOT` | the default Hermes home | board root when neither `HERMES_KANBAN_HOME` nor `HERMES_HOME` is set |

Environment variables the rule reads — all of them Hermes' own conventions, none of the plugin's:
`HERMES_KANBAN_HOME`, `HERMES_HOME`, `HERMES_KANBAN_DB` (where the board lives),
`HERMES_KANBAN_TASK`, `HERMES_DELEGATED_CHILD_CONTEXT` (whether this process is a board worker).

Journal: `<Hermes home>/logs/lim-conveyor.log`, where `<Hermes home>` is the same `<root>` as the
board DBs. Changing a constant means editing the code — by design (see below).

## Installation

The repository is a Hermes plugin directory, so it installs from GitHub:

```bash
hermes plugins install 0x0041/lim-conveyor
hermes plugins enable lim-conveyor             # the install prompt "Enable now?" defaults to no
```

`hermes plugins install 0x0041/lim-conveyor --enable` requests the enable in the same step. Validate a
checkout before installing with `hermes plugins doctor <path> --ci`. When the plugin is enabled, a
running gateway picks up the hook without a restart; per the Hermes plugin guide, a plugin disabled
mid-run keeps its already-wired hook until the gateway restarts.

The plugin registers one hook, `pre_tool_call`, and no tools. It needs only the Python standard
library (sqlite3) and the Hermes kanban board — nothing else.

The repository ships one skill, `skills/task-conveyor/`: the board workflow the hook enforces. The
plugin does not register it, and Hermes does not pick up a `skills/` folder of a plugin that has a
`plugin.yaml`, so copy it into the skills directory, and again after a plugin update:

```bash
mkdir -p "$HERMES_HOME/skills/productivity"
cp -R <plugin directory>/skills/task-conveyor "$HERMES_HOME/skills/productivity/"
```

## Test table (`tests/test_policy.py`, stdlib `unittest`)

| Call | Verdict | Journal |
|---|---|---|
| no id; empty dict `{}` | block, "nothing" | `BLOCK ids=-` |
| unknown id | block, "not on board" | `BLOCK ids=t_…:?` |
| `triage`, `blocked`, `review`, `done`, `archived` | block | `BLOCK ids=t_…:<status>` |
| `ready`, `running`, `todo` | pass | `PASS` |
| several ids, one active | pass | `PASS` |
| another tool (`terminal`, `write_file`, `web_search`) | pass, DB not read | — |
| `action: list/steer/stop`, with and without an id (no DB) | pass, DB not read | `PASS_CONTROL note=<action>` |
| the same new task as `spawn` and as `continue` without an id; `continue` with an active card in `message`; with a `done` card | block; block; pass; block | `BLOCK`, `BLOCK`, `PASS`, `BLOCK` |
| `action: "LIST"`, `" Stop "`, `" CONTINUE "` | as Hermes does: control in any case passes, `CONTINUE` is a dispatch → block | `PASS_CONTROL note=list`, `note=stop`, `BLOCK` |
| `action: spawn` and an unknown `action` | checked as a dispatch: no card — block, with a card — pass | `BLOCK` / `PASS` |
| main DB missing, id unknown | pass | `ERROR error=hermes/kanban.db: OperationalError…`, then `PASS_ERROR` |
| main DB corrupt (+ a corrupt board DB), id unknown | pass | `ERROR` (the first error — the main DB), then `PASS_ERROR` |
| corrupt board DB, active card in the main DB | pass | `PASS`, no `ERROR` |
| corrupt main DB, active card in a board DB | pass | `PASS`, no `ERROR` |
| board directory without a DB and `_archived/` (with an active card in the archive) | ordinary verdict: block | only `BLOCK`, no `ERROR` |
| DB under a writer's `BEGIN EXCLUSIVE`, active card | pass in under 3 s | `ERROR error=hermes/kanban.db: … database is locked`, then `PASS_ERROR` |
| DB path with spaces and non-ASCII characters (root, board, corrupt board) | pass; the corrupt one — `PASS_ERROR` naming the DB | `PASS`, `PASS`, `ERROR error=cassée/kanban.db: …` |
| DB through a symlink (main and board) | pass | `PASS` |
| relative `HERMES_KANBAN_DB` | from the cwd: as Hermes does | `PASS`; from another cwd — `ERROR` + `PASS_ERROR` |
| 40 parallel hook calls (20 with a card, 20 without) | no exceptions, one line per call | 20 `PASS` + 20 `BLOCK`, 40 distinct sids |
| a `config.json` exists (`enabled: false`, `allowed_statuses: ["done"]`, own `log_path`) | not read: no card — block, `done` — block, `ready` — pass | only decisions, no `ERROR` |
| journal: `home` passed and not passed; `LIM_CONVEYOR_HOME` set in the environment | journal by `home` / by the board root; the variable is ignored | `<tmp>/logs/…`, `<root>/logs/lim-conveyor.log` |
| the registered hook `_pre_tool_call` | calls `check` without `home`, journal by the board root | `<root>/logs/lim-conveyor.log` |
| id inside a longer token | block, "nothing"; in brackets/quotes — counts | |
| block message | contains the hint, ≤ 600 characters | |
| journal | no task text, ≤ 200 characters | |
| worker session (`HERMES_KANBAN_TASK`) | pass without a card | `PASS_WORKER` |
| `HERMES_DELEGATED_CHILD_CONTEXT` marker | not a worker → block | |
| card in an additional board DB / in `HERMES_KANBAN_DB` | pass | `PASS` |
| root directory (`HERMES_KANBAN_HOME` > `HERMES_HOME`/profiles > default home) | — | — |
| duplicate ids; id only in `message` of a `continue` | listed once in the message; found | |
| `register(ctx)` | registers `pre_tool_call` | |

Run from the repository root: `PYTHONDONTWRITEBYTECODE=1 python3 -m unittest discover -s tests`.
Python 3.9+ is enough; nothing outside the standard library is imported.

## Failure policy

Only a healthy check enforces; a failure of the check itself is a pass with a loud record.

- A DB cannot be read (the main one is missing, a corrupt file, no `tasks` table, held by a writer
  for longer than a second — `timeout=1.0` per DB, so several busy DBs do not eat the hook timeout)
  — the error is recorded as a line with **the DB's name**, the other DBs are still checked. If no
  active card is found in the DBs that were read — the call passes with the verdict `PASS_ERROR`,
  an `ERROR` line (the first error) in the journal and a record in the Python log. If an active card
  is found — an ordinary `PASS`.
- Honest words about `PASS_ERROR`: with an unreadable DB blocking is not allowed, so **a permanently
  corrupt DB of an additional board switches the check off for calls with an id until it is
  repaired** — it shows as `ERROR` lines in the journal. Repair the DB, do not ignore the line.
- Any other internal error — a bug in the plugin itself — an `ERROR` line in the journal, a record
  in the Python log and the call **passes**.
- Hermes itself blocks the tool when a hook raises or times out (fail closed,
  `hermes_cli/plugins_dispatch.py:60`), so the whole hook body sits in a `try/except`; the hook
  timeout (`plugins.hook_callback_timeout`, 30 s by default) is outside the plugin's control.

## Why there is no settings file

There is no settings file, and the plugin does not read one. The reason: the model could write
`enabled: false` or a wider status list into `<Hermes home>/lim-conveyor/config.json` — and the
rule would switch off without a trace, unnoticed by the owner. Therefore:

- the allowed statuses are the constant `ALLOWED_STATUSES = {"ready", "running", "todo"}` in
  `limconveyor/policy.py`; a change is a code change;
- the journal path is `<Hermes home>/logs/lim-conveyor.log`, where `<Hermes home>` is the same root
  as the board DBs (`HERMES_KANBAN_HOME` → `HERMES_HOME` → the default home); in tests the journal is
  redirected by the explicit `home` parameter of the hook's internal `check` — the plugin has no
  environment variable;
- the only off switch is `hermes plugins disable lim-conveyor`, the owner's action.

## Journal

One line per decision on `delegate_task` (other tools are not journaled):
`<time> sid=<first 8 characters of session_id> <verdict> ids=<id>:<status|?>,…`; a separate line
`… ERROR error=<db>: <exception>` (an unreadable DB — the first error) may precede the decision.
`?` — the id is not on the board, `-` — there were no ids; for control calls `note=<action>` (lower
case) is written instead of `ids=`. A line is ≤ 200 characters, **the task text is never written to
the journal**. Verdicts: `BLOCK`, `PASS`, `PASS_ERROR`, `PASS_CONTROL`, `PASS_WORKER`, `ERROR`. The
file is created with mode 0600.

## Limits (honest)

- **Any active id in the text satisfies the rule.** Whether the card is relevant to the task is not
  checked here — that is the work of the dispatcher and of review, not of a hook.
- The rule sees tool calls through the Hermes hook mechanism, including those from `execute_code`
  (`tools/calls.py:265`), but **not direct actions of code**: a script in `terminal` does whatever it
  likes without a single `delegate_task` call.
- Control calls (`list`, `steer`, `stop`) are not checked at all — they spawn nothing. `continue` is
  checked as a dispatch.
- The id is an exact lower-case format; `T_…` and an id glued to another token do not count.
- **The board archive is not checked**: `boards/_archived/<slug>-<ts>/kanban.db` lies deeper than
  `boards/<slug>/`, so a card from the archive counts as absent.
- A corrupt or missing DB gives a pass with an `ERROR` line — but only when no active card was found
  in the readable DBs; a found active card is an ordinary `PASS`. A permanently corrupt DB of an
  additional board switches the check off until repaired (see [Failure policy](#failure-policy)).
- A relative `HERMES_KANBAN_DB` depends on the process cwd — as in Hermes; inside the hook that is
  the cwd of the session's interpreter, and from another directory the pin points at nothing
  (`PASS_ERROR`).
- The id is searched for in the whole call text, not only in `goal`/`context` — a mention in any
  field (for example in `images`, in `message` of a `continue`, or in an arbitrary key) counts too.
- **The `.env` file and environment variables.** The rule reads `HERMES_KANBAN_TASK`,
  `HERMES_KANBAN_HOME`, `HERMES_KANBAN_DB`, `HERMES_HOME` — these are Hermes' own conventions, and
  spoofing any of them switches the check off or redirects it. Whether `.env` can be written at all
  is decided outside this plugin, by the owner's guard tooling; a guard that matches literal paths
  does not see a path assembled inside code. The only off switch of the rule is
  `hermes plugins disable lim-conveyor`, the owner's action.

## Board worker sessions — what the Hermes sources show

- `task_runs` has **no** session id — only `worker_pid`, `worker_started_at`
  (`hermes_cli/kanban_db.py:916-945`).
- `tasks.session_id` is the session that **created** the card (`NULL` from the CLI/dashboard), not
  the worker (`kanban_db.py:637`, `866`).
- The link from a worker session to its card lives in the event `task_events.kind='owner_admitted'`,
  in `payload.session_id` (`gateway/session_kanban.py:141-144`); the worker's `session_id` is
  computed as `local_session_id(profile, subject, 'kanban:' + json[board, task_id, run_id])`
  (`session_kanban.py:103-104`). The DB could be polled by it, but that needs reading `task_events`
  with `json_extract` and a working DB.
- The reliable sign Hermes itself uses: `bind_worker_context` sets the environment variable
  `HERMES_KANBAN_TASK` **in the worker's own interpreter** (`gateway/session_kanban.py:168-215`,
  `os.environ.update(env)` — line 214), so a hook running in the same process sees it. It is the
  same predicate as `owned_kanban_task()` (`agent/delegation_context.py:96-104`) and
  `kanban_resume_guard._dispatcher_owned_run()` (`hermes_cli/kanban_resume_guard.py:29-38`).

**Implemented:** the hook passes the call when `HERMES_KANBAN_TASK` is set in the process and the
marker `HERMES_DELEGATED_CHILD_CONTEXT` (`agent/delegation_context.py:20`) is not. The DB is not
polled by `session_id` — the marker is simpler, does not depend on the DB being readable, and matches
Hermes' predicate. Limits: the marker is per process, so a worker's own child spawned by
`delegate_task` in the same process passes too (it runs inside the worker's card); an ordinary
session started with `HERMES_KANBAN_TASK` exported by hand is passed as well. `task_runs` was not
used as a source and there are no half-solutions on it.

## License

MIT, see [LICENSE](LICENSE).
