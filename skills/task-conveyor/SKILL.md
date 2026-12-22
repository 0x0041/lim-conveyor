---
name: task-conveyor
description: "Use when a task is multi-step or needs a queue."
version: 0.3.2
author: lim-conveyor contributors
license: MIT
platforms: [macos, linux, windows]
metadata:
  hermes:
    tags: [kanban, tasks, planning, queue, backlog, pipeline]
    category: productivity
---

# Task conveyor

## When to Use

When the request is multi-step work; the owner says "queue it", "plan it", "add it to the backlog",
"let it run in the background"; the task outlives one session or does not fit in one context; it has
irreversible or paid effects; the steps depend on each other; the process is repeatable. All of this
runs on the Hermes kanban board.

Not for: a single reversible step with read-only tools; a question-answer, a clarification, a draft;
anything that must be clarified with the owner first. "Do it now" — without the conveyor. One sign
from the first list is enough for the task to go through the board.

## Standing rules

1. **The state of the work lives on the board.** For a conveyor epic the card is the single source
   of state: not a file, not the context, not memory. A file for such an epic holds only the
   statement, the materials and the history of moves; no state snapshot is kept in it.
2. **Planning is done by the agent in the main session.** Decomposition is not handed to an
   auxiliary model.
3. **No card — no delegation.** With the `lim-conveyor` plugin enabled, a `delegate_task` call
   without the id of an active card is rejected with the reason — put the id of the subagent's card
   as the first line of its `context`. Card first, then the call: a rejected call is a wasted turn.
   A dispatch is a call without `action`, `spawn` and `continue` (a new task for the child; the id
   goes in `message`); `list`, `steer`, `stop` pass without a card. An active card is `todo`,
   `ready` or `running`; a board worker's session is exempt.
4. **Approval by threshold.** Show the plan to the owner before the start — when there is a cost,
   irreversibility or a change of scope; the estimate must be visible before approval. Everything
   else goes straight to the queue: the owner does not confirm routine work. The same for a card
   blocked with "a decision is needed": when the answer already follows from a rule the owner gave,
   the agent applies the rule, comments the card with the reasoning and unblocks it. The owner gets
   only what the rules do not cover: a cost, an external action, a step only the owner can take.
5. **Closure by artifact.** The acceptance criterion of the card is checked by a command or a file;
   the card is closed by whoever checked it. "Done" without a check does not close the card.
6. **Daily notes — one pointer line** to the epic at the start and at the closure; the state is not
   copied into the notes.
7. **Fewer agents per task.** Where one session in a clean context is enough — do not multiply
   hand-offs.

## Model — conventions without editing the core

- **Record type by depth and prefix.** `E ·` — epic, the root card. `T ·` — task, a child of the
  epic. `F ·` — feature, only when the epic is large (an intermediate level). Two levels by default.
- **Statuses** (Hermes built-ins): `triage` — new and unsorted (not the backlog: `unblock` and
  `promote` refuse it, the model's specifier moves it on); `scheduled` — **deferred and backlog**:
  parked until the owner says so, no deadline, the dispatcher does not take it, unfreezing is
  `hermes kanban unblock <id>` (`promote` takes only `todo` and `blocked`); a task deferred until a
  timed event lives here too, until the time comes; `todo` — planned, waiting for its parents;
  `ready` — the queue; `running` — being executed; `blocked` — waiting for the owner; `review` —
  done, waiting for a check; `done`; `archived`.
- **Priorities:** 3 — blocks the owner; 2 — the current epic; 1 — planned; 0 — backlog and
  background. The priority is only a tiebreaker between ready cards; within a level — the earlier
  created first.
- **Card contract** (body): Goal · Method · Acceptance criterion — checkable by a command or a
  file · Out of scope · Materials — links · What is missing.
- **Boards:** the working board is `default`; trials and experiments go to a separate board (archive
  it afterwards). Links between boards are not possible.
- **Executor** — a Hermes profile; one to begin with, `default`. The role is set by the card:
  `skills`, `model`, `max_runtime_seconds`, `max_retries`, `goal_mode`.

## Epic — a container, not work for the board worker

The gateway dispatcher takes cards in `ready` that have an executor, and when
`kanban.default_assignee` is set it assigns that profile to a card without one and starts a worker
too. The rules below assume it is set: they are safe either way. Therefore create the epic closed to
the dispatcher from the start: `hermes kanban create "E · …" --initial-status blocked --body-file
<file>`; the blocking reason is "container epic: the tasks are being executed, dispatcher must not
run it".

**A change of the epic's phase is not a reason to unblock it.** `unblock` makes the epic `ready`,
and the dispatcher assigns it the default executor and starts a worker on the next tick, without a
gateway restart. Express the owner's decisions and the phase as a comment on the epic: `block` on a
card that is already blocked is refused. A worker that did start on a container epic does not begin
the work and does not touch the children: `kanban_block` with the container reason and a comment
naming who owns the work.

Links in Hermes read as "a child waits for its parent": a child does not become `ready` until the
parent is closed. Hence two kinds of cards. **A card for the agent's `delegate_task` child** —
create it as a child of the epic right away (`--parent <epic>`): it sits in `todo`, the dispatcher
does not take it, the enforcement hook passes its id; the agent starts and closes it. The
`kanban_create` tool requires `assignee` (give the default profile); a child of an open epic still
lands in `todo`, even when `initial_status: running` was asked for — the parent gate is stronger,
and it is what holds the dispatcher back. **Never** remove such a card's link to the epic and never
move it to `ready`: without a parent it becomes `ready` at once, and within seconds the dispatcher
assigns the default executor and starts a worker. Close such a card with three commands in a row,
without a pause: `hermes kanban unlink <epic> <id>` → `hermes kanban complete <id> --result "…"` →
`hermes kanban link <epic> <id>` (return it under the epic already closed). A plain `complete`,
`complete --force` and the `kanban_complete` tool refuse while the epic is open, and a repeated call
gives the same refusal. Without the link the card is `ready` for a moment, so the commands go in one
line, and afterwards check `hermes kanban list --status ready`. A card that does not have to close
before the epic stays in `todo` with a comment "checked: <by what, what>; closes together with the
epic" — otherwise someone checks it again or counts it as not delivered. If the card did go to
`ready` — `hermes kanban link <epic> <id>` alone returns it to `todo` under the open parent; if a
worker already runs it — `hermes kanban reclaim <id> --reason …` first, then the link. **A card for
the board worker** — no parent, `ready`, an executor assigned, the epic named in the body. The epic
is closed with `complete` when every card it names is `done`. After any rearrangement on the board
check `hermes kanban list --status ready` and `--status running`: nothing there that is not meant
for the worker.

## Board shape

The backlog lives on the board, not in the notes: ① **epic** — the container card "E · …",
`blocked`, no executor, with the contract in the body; ② **the task of the current work** —
"T · …", `todo`, a child of the epic, driven by a child of the main session; ③ **deferred** —
"T · …" in `scheduled`, created with `--initial-status blocked` and then
`hermes kanban schedule <id> "<reason>"`, with the owner's word and the date in the body. Priority
by the unfreeze condition: waits for the **owner's word** — 0, the reason "frozen until the owner
says so"; waits for a **timed event** ("after the release") — 1 (planned), the reason names
the event and the date. The mechanism and the unfreezing (`unblock`) are the same for both, but there
is no automatic reminder about the event: the owner starts the unfreezing, and a reminder cannot be
promised; ④ **a question for the owner** — "T · …" in `blocked` with the reason "waiting for the
answer"; ⑤ **a pool of unmarked ideas** — "I · …" in `scheduled`, one card per research. If cards
are filled from files by a script, make the first line of every card body a stable key
(`Key. <name>`): by this line the script does not breed copies on a repeated fill. Having created a
card, check `hermes kanban list --status ready`: empty — nothing goes to the dispatcher.

## Procedure

① **Intake.** "Later", an idea, not now — a card in `scheduled` with priority 0: `hermes kanban
create "T · …" --initial-status blocked --priority 0 --body-file <file>`, then `hermes kanban
schedule <id> "Deferred: frozen until the owner says so"`. Deferred not until a word but until a
timed event — the same pair of commands, but priority 1 and the reason names the event with the
date; the card waits for `unblock`, which the agent runs on the owner's message at the appointed
hour — it does not wake up by itself. For work of the agent's own child link the card to an open
epic before unblocking: it lands in `todo`, not in `ready`. The backlog has a status of its own,
because triage is something else. Goes now and in one step — without the board.

② **Planning.** An epic card with the contract and the estimate: the number of steps, the time, the
irreversible effects. Then task cards with `--parent` (the order is set by dependencies) and a
priority. Write the contract to a file and pass `--body-file`, take the id from `--json`: without
`--initial-status blocked` an epic is created in `ready`; a task with `--parent` — in `todo`. Coarse
steps first; finer ones when the executor failed. The threshold for showing the plan to the owner is
rule 4.

③ **Choosing how to execute.**
   - *Board worker* — a separate executor session started by the gateway dispatcher (a 60-second
     tick). For long and background work that must survive a restart, and for work where a human may
     need to step in. The result is on the card; the executor must end with a terminal call (close,
     block, send to review, return for rework).
   - *A child in the agent's session* (`delegate_task`) with the card id in the task — for research
     and everything whose result is needed in the agent's context with structure. Create the card
     **under an open epic** (`--parent <epic>`): the open parent keeps it in `todo`, away from the
     dispatcher; the absence of an executor alone does not, when `kanban.default_assignee` is set.
     The contract and the outcome go on the card, the full
     task for the builder — in the `context` of the call; mark the start and the result with a
     comment (`hermes kanban comment <id> "…"`). The agent checks the artifact, records the outcome
     in the card and closes it.
   - In doubt — the second way: it is cheaper and keeps the check with the agent.

④ **A move.** A new session reads the state of the board, not the notes: `hermes kanban list
--status ready`, `--status running`, `--status blocked`. The dispatcher moves the dependencies: a
child becomes `ready` when its parents are `done`.

⑤ **Check and closure.** The acceptance criterion — by a command or a file; a separate review card —
only for classes of tasks with risk. The epic is closed when all children are `done`:
`hermes kanban complete <epic id>`; the report and the materials — in the storage and attached to the
card (`hermes kanban attach`).

⑥ **Daily notes.** A pointer line with the epic id — at the start and at the closure.

## Tools

- Toolset `kanban`: `kanban_create`, `kanban_link`, `kanban_comment`, `kanban_show`, `kanban_list`,
  `kanban_complete`, `kanban_block`, `kanban_unblock`, `kanban_request_review`, `kanban_attach`.
  Enable it for the agent (`hermes tools enable kanban`, with `--platform` for a gateway platform);
  in a chat started before that there are no schemas — a new chat is needed.
- Command line: `hermes kanban create "<Title>" --assignee default --parent <id> --priority N
  --body-file <file> --json` (prints the card with `id`); `hermes kanban comment <id> "<text>"`;
  `--triage` — into the unsorted (not for the backlog); deferred — `--initial-status blocked` and
  then `schedule`; `--max-runtime`, `--skill`, `--max-retries`, `--model`; `--idempotency-key <key>`
  — a repeated run of a filling script gets the same card back instead of a second one (archived
  cards do not count). Views: `hermes kanban list`, `show <id>`, `stats`, `runs <id>`, `log <id>`.
  Moves: `promote`, `unblock`, `block`, `complete`, `archive`. Boards: `hermes kanban boards create
  <name>`, `hermes kanban boards rm <name>` (archives by default).

## Check after changing the conveyor

Settings — `hermes config get kanban`; the enforcement hook — by trying to delegate without a card:
the call is rejected with the reason "Conveyor: delegation without an active board card", and
`<Hermes home>/logs/lim-conveyor.log` gets `BLOCK ids=-`; a call with a card —
`PASS ids=<id>:<status>`. The hook is picked up when the plugin is enabled, without a gateway
restart — the probe can be run at once.

## Pitfalls

- Kanban settings, except the limits of concurrent workers, take effect only after a gateway
  restart; the `kanban` toolset — only in a new chat.
- With auto-decomposition on, a card in `triage` is decomposed by an auxiliary model, not by the
  agent (switch it off with `kanban.auto_decompose`; returning the setting returns this rule).
- On macOS without an explicit `max_in_progress` the dispatcher starts all ready cards at once.
- Children of `delegate_task` have no right to change the board: the agent closes the cards.
- The enforcement hook checks for an active card, not its relevance to the task: relevance is the
  agent's.
- `continue` for a child is not "control" but a dispatch: without a card id in `message` the hook
  rejects the call.
- **`triage` is a dead end.** A second `block` for the same cause after an `unblock` sends the card
  there (the limit is two). From `triage` `complete`, `unblock` and `promote` refuse, and the
  enforcement hook rejects a delegation that names the card. So do not flip the status of a child's
  card around every launch: keep it active from the first call to the last pass and close it at the
  end. The ways out are `hermes kanban archive <id>` (record the outcome elsewhere) and
  `hermes kanban specify <id>` — an auxiliary model rewrites the body and moves the card on.
- **A hook refusal "Found in the task: <epic> (blocked)" is not a reason to unblock the epic.** Name
  the card of the child's own task, a new one under the epic if needed. An unblocked epic goes to a
  worker, and every such round brings it closer to `triage`.
- **A child's card without an open parent is the dispatcher's prey:** a second worker starts on top
  of the running child. Put the board in order before the current worker's terminal call, not after:
  while it holds the only slot (`max_in_progress: 1`), nothing else is taken.
- **A closed card carries no more launches.** A new call or a `continue` that names a `done` card is
  rejected like a call without a card. Close the carrier card last; when another pass is needed after
  that, create a new card for it and close it right after the pass. A link to an already closed epic
  is allowed.
- A comment on a card is not edited: correct a mistake (a time, a number, a status) with a new short
  comment that names the wrong one, not with silence — times and executors are counted from comments
  later. Take the time of an event from the launch, not by eye.
- **"Closed without work" in a comment does not close the card.** A comment does not change the
  status: a card left in `ready` is taken by the dispatcher as soon as a slot is free. Close a
  task the owner cancelled with a terminal call — `kanban_complete` with the honest result
  "cancelled, not done" and the reason. "Do not close unfinished work" is about work not done, not
  about work cancelled.
