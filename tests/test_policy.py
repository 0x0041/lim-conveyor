"""lim-conveyor: a table of ``call → verdict`` on temporary board DBs (stdlib ``unittest`` only).

``load_plugin`` imports the plugin the way ``hermes_cli/plugins_loader._load_directory_module``
does: the plugin folder becomes a package whose ``__path__`` is that folder, so the relative
imports in ``__init__.py`` run for real. ``ConveyorCase`` gives every test a temporary kanban
root (``HERMES_KANBAN_HOME``) with ``kanban.db`` holding ``tasks(id, status)``; the journal is
redirected by passing that root to the hook's ``check`` as ``home`` — the plugin has no
environment variable of its own.
"""
import importlib.util
import json
import os
import sqlite3
import sys
import tempfile
import time
import types
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest import mock

sys.dont_write_bytecode = True

PLUGIN_DIR = Path(__file__).resolve().parent.parent
MODULE = "hermes_plugins.lim_conveyor"
SESSION = "sess-abcdef123456"
GARBAGE = b"this is not a sqlite file at all, " * 20


def load_plugin():
    if "hermes_plugins" not in sys.modules:  # the namespace parent the loader installs first
        parent = types.ModuleType("hermes_plugins")
        parent.__path__ = []  # type: ignore[attr-defined]
        sys.modules["hermes_plugins"] = parent
    for name in [n for n in sys.modules if n == MODULE or n.startswith(MODULE + ".")]:
        del sys.modules[name]
    spec = importlib.util.spec_from_file_location(
        MODULE, PLUGIN_DIR / "__init__.py", submodule_search_locations=[str(PLUGIN_DIR)])
    module = importlib.util.module_from_spec(spec)
    module.__package__ = MODULE
    module.__path__ = [str(PLUGIN_DIR)]
    sys.modules[MODULE] = module
    spec.loader.exec_module(module)
    return module


def card(index):
    return "t_%08x" % index


class ConveyorCase(unittest.TestCase):
    plugin = None

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.root = self.tmp / "hermes"                 # kanban root (HERMES_KANBAN_HOME): kanban.db, kanban/boards/
        self.db = self.root / "kanban.db"
        self.log = self.tmp / "logs" / "lim-conveyor.log"  # check(..., home=self.tmp) writes here
        env = {"HERMES_KANBAN_HOME": str(self.root), "HERMES_HOME": "", "HERMES_KANBAN_DB": "",
               "HERMES_KANBAN_TASK": "", "HERMES_DELEGATED_CHILD_CONTEXT": ""}
        patcher = mock.patch.dict(os.environ, env)
        patcher.start()
        self.addCleanup(patcher.stop)
        os.environ.pop("LIM_CONVEYOR_HOME", None)
        if ConveyorCase.plugin is None:
            ConveyorCase.plugin = load_plugin()
        self.plugin = ConveyorCase.plugin
        self.policy = self.plugin.policy

    def add_cards(self, *pairs, db=None):
        db = self.db if db is None else db
        db.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(db)
        try:
            conn.execute("CREATE TABLE IF NOT EXISTS tasks (id TEXT PRIMARY KEY, status TEXT)")
            conn.executemany("INSERT OR REPLACE INTO tasks VALUES (?, ?)", pairs)
            conn.commit()
        finally:
            conn.close()

    def corrupt(self, path):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(GARBAGE)

    def call(self, args, tool="delegate_task", session_id=SESSION):
        return self.plugin.check(
            tool_name=tool, args=args, task_id="t", session_id=session_id, tool_call_id="c",
            turn_id="u", api_request_id="r", middleware_trace=[], conversation_id="v", home=self.tmp)

    def verdicts(self):
        return [line.split(" ")[2] for line in self.read_log()]

    def read_log(self):
        if not self.log.exists():
            return []
        return self.log.read_text(encoding="utf-8").splitlines()

    # --- the table: call → verdict ---------------------------------------------------------------

    def test_no_card_id_blocks(self):
        result = self.call({"tasks": [{"goal": "refactor the module"}]})
        self.assertEqual(result["action"], "block")
        self.assertIn("kanban_create", result["message"])
        self.assertIn("Found in the task: nothing.", result["message"])
        self.assertEqual(self.verdicts(), ["BLOCK"])
        self.assertIn("sid=sess-abc BLOCK ids=-", self.read_log()[-1])

    def test_empty_args_block(self):
        result = self.call({})
        self.assertEqual(result["action"], "block")
        self.assertIn("Found in the task: nothing.", result["message"])
        self.assertEqual(self.verdicts(), ["BLOCK"])

    def test_unknown_card_id_blocks(self):
        self.add_cards((card(1), "ready"))
        result = self.call({"tasks": [{"goal": "work on card " + card(99)}]})
        self.assertEqual(result["action"], "block")
        self.assertIn(f"{card(99)} (not on board)", result["message"])
        self.assertIn(f"ids={card(99)}:?", self.read_log()[-1])

    def test_inactive_statuses_block(self):
        inactive = ["triage", "blocked", "review", "done", "archived"]
        self.add_cards(*[(card(i), status) for i, status in enumerate(inactive)])
        for i, status in enumerate(inactive):
            with self.subTest(status=status):
                result = self.call({"tasks": [{"goal": f"card {card(i)}"}]})
                self.assertEqual(result["action"], "block")
                self.assertIn(f"{card(i)} ({status})", result["message"])
        self.assertEqual(self.verdicts(), ["BLOCK"] * len(inactive))

    def test_active_statuses_pass(self):
        active = ["ready", "running", "todo"]
        self.add_cards(*[(card(i), status) for i, status in enumerate(active)])
        for i, status in enumerate(active):
            with self.subTest(status=status):
                self.assertIsNone(self.call({"tasks": [{"goal": f"card {card(i)}"}]}))
        self.assertEqual(self.verdicts(), ["PASS"] * len(active))
        self.assertIn(f"ids={card(1)}:running", self.read_log()[1])

    def test_one_active_card_among_many_passes(self):
        self.add_cards((card(1), "done"), (card(2), "running"), (card(3), "triage"))
        result = self.call({"tasks": [{"goal": "first " + card(1)},
                                      {"goal": "then", "context": f"{card(2)} and {card(3)}"}]})
        self.assertIsNone(result)
        self.assertEqual(self.verdicts(), ["PASS"])
        self.assertIn(f"ids={card(1)}:done,{card(2)}:running,{card(3)}:triage", self.read_log()[-1])

    def test_other_tool_passes_without_reading_db(self):
        self.assertIsNone(self.call({"command": "cat " + card(1)}, tool="terminal"))
        self.assertIsNone(self.call({"content": card(1)}, tool="write_file"))
        self.assertIsNone(self.call(None, tool="web_search"))
        self.assertEqual(self.read_log(), [])  # no decision line and no ERROR: the DB was never opened

    # --- actions of delegate_task ----------------------------------------------------------------

    def test_control_actions_pass_without_reading_db(self):
        for action in ("list", "steer", "stop"):
            for with_id in (False, True):
                with self.subTest(action=action, with_id=with_id):
                    args = {"action": action, "subagent_id": "child-1"}
                    if with_id:
                        args["message"] = f"stop the work on {card(1)}"
                    self.assertIsNone(self.call(args))  # no DB exists: a read would be an ERROR
        lines = self.read_log()
        self.assertEqual(self.verdicts(), ["PASS_CONTROL"] * 6)
        self.assertEqual([line.split("note=")[1] for line in lines], ["list", "list", "steer", "steer", "stop", "stop"])

    def test_continue_is_a_dispatch_not_a_control(self):
        task = "new task: rewrite module X and run the tests"
        self.assertEqual(self.call({"action": "spawn", "tasks": [{"goal": task}]})["action"], "block")
        continued = self.call({"action": "continue", "subagent_id": "child-1", "message": task})
        self.assertEqual(continued["action"], "block")  # the same new task, continued: no card either
        self.assertIn("Found in the task: nothing.", continued["message"])
        self.add_cards((card(1), "running"), (card(2), "done"))
        self.assertIsNone(self.call({"action": "continue", "subagent_id": "child-1",
                                     "message": f"{task} for card {card(1)}"}))  # the id lives in message
        self.assertEqual(self.call({"action": "continue", "subagent_id": "child-1",
                                    "message": f"{task} {card(2)}"})["action"], "block")  # inactive card
        self.assertEqual(self.verdicts(), ["BLOCK", "BLOCK", "PASS", "BLOCK"])
        self.assertEqual(self.policy.control_action({"action": "continue"}), "")

    def test_action_is_normalised_like_hermes(self):
        self.assertIsNone(self.call({"action": "LIST"}))                      # no DB: a read would be an ERROR
        self.assertIsNone(self.call({"action": " Stop ", "subagent_id": "c"}))
        self.assertEqual(self.verdicts(), ["PASS_CONTROL", "PASS_CONTROL"])
        self.assertEqual([line.split("note=")[1] for line in self.read_log()], ["list", "stop"])
        self.assertEqual(self.call({"action": " CONTINUE ", "subagent_id": "c", "message": "another task"})["action"],
                         "block")  # a continue in any case is a dispatch
        self.assertEqual(self.policy.control_action({"action": "spawn"}), "")
        self.assertEqual(self.policy.control_action({"action": None}), "")

    def test_explicit_spawn_action_is_checked(self):
        self.add_cards((card(1), "ready"))
        self.assertEqual(self.call({"action": "spawn", "tasks": [{"goal": "without a card"}]})["action"], "block")
        self.assertIsNone(self.call({"action": "spawn", "tasks": [{"goal": card(1)}]}))
        self.assertEqual(self.call({"action": "respawn", "tasks": [{"goal": "x"}]})["action"], "block")  # unknown → spawn
        self.assertEqual(self.verdicts(), ["BLOCK", "PASS", "BLOCK"])

    # --- unreadable boards: one broken DB never stops the check, never blocks on its own ----

    def test_missing_db_passes_with_error(self):
        self.assertIsNone(self.call({"tasks": [{"goal": card(1)}]}))
        lines = self.read_log()
        self.assertEqual(self.verdicts(), ["ERROR", "PASS_ERROR"])
        self.assertIn(" ERROR error=hermes/kanban.db: OperationalError", lines[0])
        self.assertIn(f"PASS_ERROR ids={card(1)}:?", lines[1])

    def test_corrupt_main_db_unknown_id_passes_with_error(self):
        self.corrupt(self.db)
        self.corrupt(self.root / "kanban" / "boards" / "sprint" / "kanban.db")
        self.assertIsNone(self.call({"tasks": [{"goal": card(1)}]}))  # not blocked: the check is incomplete
        lines = self.read_log()
        self.assertEqual(self.verdicts(), ["ERROR", "PASS_ERROR"])
        self.assertIn(" ERROR error=hermes/kanban.db: DatabaseError", lines[0])  # the first error
        self.assertIn(f"PASS_ERROR ids={card(1)}:?", lines[1])
        found, errors = self.policy.lookup_statuses(self.policy.db_paths(), [card(1)])
        self.assertEqual((found, len(errors)), ({}, 2))  # every DB got its own try, both reported

    def test_corrupt_board_db_active_card_in_main_passes(self):
        self.add_cards((card(1), "ready"))
        self.corrupt(self.root / "kanban" / "boards" / "sprint" / "kanban.db")
        self.assertIsNone(self.call({"tasks": [{"goal": card(1)}]}))
        self.assertEqual(self.verdicts(), ["PASS"])  # no ERROR: the verdict did not depend on the broken DB

    def test_corrupt_main_db_active_card_in_board_passes(self):
        self.corrupt(self.db)
        self.add_cards((card(1), "running"), db=self.root / "kanban" / "boards" / "sprint" / "kanban.db")
        self.assertIsNone(self.call({"tasks": [{"goal": card(1)}]}))
        self.assertEqual(self.verdicts(), ["PASS"])

    def test_board_dir_without_db_and_archive_are_ignored(self):
        self.add_cards((card(1), "done"))
        (self.root / "kanban" / "boards" / "empty").mkdir(parents=True)  # a board dir without a DB
        self.add_cards((card(2), "ready"), db=self.root / "kanban" / "boards" / "_archived" / "sprint-1" / "kanban.db")
        self.assertEqual(self.policy.db_paths(), [self.db])  # neither the empty dir nor _archived/ is listed
        result = self.call({"tasks": [{"goal": card(1)}]})
        self.assertEqual(result["action"], "block")  # ordinary verdict
        self.assertIn(f"{card(1)} (done)", result["message"])
        result = self.call({"tasks": [{"goal": card(2)}]})
        self.assertEqual(result["action"], "block")  # an archived board is not consulted
        self.assertIn(f"{card(2)} (not on board)", result["message"])
        self.assertEqual(self.verdicts(), ["BLOCK", "BLOCK"])

    def test_locked_db_passes_with_error_quickly(self):
        self.add_cards((card(1), "ready"))
        writer = sqlite3.connect(self.db, isolation_level=None)
        writer.execute("BEGIN EXCLUSIVE")  # a writer holding the board: the reader must give up, not hang

        def release():
            writer.execute("ROLLBACK")
            writer.close()
        self.addCleanup(release)
        started = time.monotonic()
        self.assertIsNone(self.call({"tasks": [{"goal": card(1)}]}))
        self.assertLess(time.monotonic() - started, 3.0)
        lines = self.read_log()
        self.assertEqual(self.verdicts(), ["ERROR", "PASS_ERROR"])
        self.assertIn("hermes/kanban.db: OperationalError: database is locked", lines[0])

    def test_db_path_with_spaces_and_non_ascii(self):
        root = self.tmp / "tâches board"
        os.environ["HERMES_KANBAN_HOME"] = str(root)
        self.add_cards((card(1), "ready"), db=root / "kanban.db")
        self.add_cards((card(2), "running"), db=root / "kanban" / "boards" / "sprint deux" / "kanban.db")
        self.assertIsNone(self.call({"tasks": [{"goal": card(1)}]}))
        self.assertIsNone(self.call({"tasks": [{"goal": card(2)}]}))
        self.corrupt(root / "kanban" / "boards" / "cassée" / "kanban.db")
        self.assertIsNone(self.call({"tasks": [{"goal": card(9)}]}))  # unreadable board → PASS_ERROR, names the DB
        lines = self.read_log()
        self.assertEqual([line.split(" ")[2] for line in lines], ["PASS", "PASS", "ERROR", "PASS_ERROR"])
        self.assertIn("error=cassée/kanban.db: DatabaseError", lines[2])

    def test_db_via_symlink(self):
        real = self.tmp / "elsewhere" / "real.db"
        self.add_cards((card(1), "ready"), db=real)
        self.db.parent.mkdir(parents=True)
        self.db.symlink_to(real)
        board_link = self.root / "kanban" / "boards" / "sprint" / "kanban.db"
        board_link.parent.mkdir(parents=True)
        board_link.symlink_to(real)
        self.assertEqual(self.policy.db_paths(), [self.db, board_link])  # is_file() follows the link
        self.assertIsNone(self.call({"tasks": [{"goal": card(1)}]}))
        self.assertEqual(self.verdicts(), ["PASS"])

    def test_relative_pinned_db_resolves_from_cwd(self):
        pin = self.root / "pinned.db"
        self.add_cards((card(1), "todo"), db=pin)
        os.environ["HERMES_KANBAN_DB"] = "pinned.db"  # relative: resolved from the process cwd, as Hermes does
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(self.root)
        self.assertIsNone(self.call({"tasks": [{"goal": card(1)}]}))
        os.chdir(self.tmp)  # from another cwd the same pin points at nothing
        self.assertIsNone(self.call({"tasks": [{"goal": card(1)}]}))
        self.assertEqual(self.verdicts(), ["PASS", "ERROR", "PASS_ERROR"])
        self.assertIn("pinned.db: OperationalError", self.read_log()[1])

    # --- the rest of the table ---------------------------------------------------------------------

    def test_id_inside_longer_token_does_not_count(self):
        self.add_cards((card(1), "ready"))
        for glued in ("x" + card(1), card(1) + "0", card(1) + "_1", "t_00000001A", "T_00000001"):
            with self.subTest(text=glued):
                result = self.call({"tasks": [{"goal": glued}]})
                self.assertEqual(result["action"], "block")
                self.assertIn("Found in the task: nothing.", result["message"])
        for framed in (f"({card(1)})", f"«{card(1)}»,", f"card {card(1)}.", f"id={card(1)};"):
            with self.subTest(text=framed):
                self.assertIsNone(self.call({"tasks": [{"goal": framed}]}))

    def test_block_message_names_hint_and_fits_limit(self):
        self.add_cards(*[(card(i), "done") for i in range(60)])
        result = self.call({"tasks": [{"goal": " ".join(card(i) for i in range(60))}]})
        self.assertEqual(result["action"], "block")
        self.assertIn("kanban_create", result["message"])
        self.assertIn("hermes kanban create", result["message"])
        self.assertIn(f"Found in the task: {card(0)} (done)", result["message"])
        self.assertLessEqual(len(result["message"]), self.policy.MESSAGE_LIMIT)

    def test_journal_has_no_task_text_and_fits_limit(self):
        marker = "TASKTEXTMARKER-7f3a"
        self.add_cards(*[(card(i), "done") for i in range(60)])
        self.call({"tasks": [{"goal": f"confidential text {marker} for card " + card(1)},
                             {"context": " ".join(card(i) for i in range(60))}]})
        lines = self.read_log()
        self.assertEqual(len(lines), 1)
        self.assertNotIn(marker, lines[0])
        self.assertNotIn("confidential", lines[0])
        self.assertLessEqual(len(lines[0]), 200)

    # --- worker sessions -------------------------------------------------------------------------

    def test_worker_session_passes_without_card(self):
        os.environ["HERMES_KANBAN_TASK"] = card(9)
        self.assertIsNone(self.call({"tasks": [{"goal": "children inside the card"}]}))  # no DB: would ERROR
        self.assertEqual(self.verdicts(), ["PASS_WORKER"])

    def test_delegated_child_marker_is_not_the_worker(self):
        os.environ["HERMES_KANBAN_TASK"] = card(9)
        os.environ["HERMES_DELEGATED_CHILD_CONTEXT"] = "1"
        self.assertEqual(self.call({"tasks": [{"goal": "x"}]})["action"], "block")
        self.assertEqual(self.policy.worker_task_id({"HERMES_KANBAN_TASK": "  "}), "")

    # --- where cards are looked up ---------------------------------------------------------------

    def test_additional_board_db_is_searched(self):
        self.add_cards()  # main DB exists and is empty
        self.add_cards((card(1), "ready"), db=self.root / "kanban" / "boards" / "sprint" / "kanban.db")
        self.add_cards((card(2), "done"), db=self.root / "kanban" / "boards" / "later" / "kanban.db")
        self.assertIsNone(self.call({"tasks": [{"goal": card(1)}]}))
        self.assertEqual(self.call({"tasks": [{"goal": card(2)}]})["action"], "block")
        self.assertEqual(self.verdicts(), ["PASS", "BLOCK"])

    def test_pinned_db_is_used(self):
        pin = self.root / "pinned.db"
        self.add_cards((card(1), "todo"), db=pin)
        self.assertIsNone(self.call({"tasks": [{"goal": card(1)}]}))  # main DB missing → ERROR, pass
        self.assertEqual(self.verdicts(), ["ERROR", "PASS_ERROR"])
        os.environ["HERMES_KANBAN_DB"] = str(pin)
        self.assertIsNone(self.call({"tasks": [{"goal": card(1)}]}))
        self.assertEqual(self.verdicts(), ["ERROR", "PASS_ERROR", "PASS"])

    def test_kanban_root_resolution(self):
        self.assertEqual(self.policy.kanban_root(), self.root)
        os.environ["HERMES_KANBAN_HOME"] = ""
        os.environ["HERMES_HOME"] = "/opt/hermes/profiles/default"
        self.assertEqual(self.policy.kanban_root(), Path("/opt/hermes"))
        os.environ["HERMES_HOME"] = "/opt/hermes"
        self.assertEqual(self.policy.kanban_root(), Path("/opt/hermes"))
        os.environ["HERMES_HOME"] = ""
        default = Path(self.policy.DEFAULT_ROOT).expanduser()
        self.assertEqual(default, Path(os.path.expanduser("~"), "." + "hermes"))  # the Hermes home, spelled in two parts like the constant
        self.assertEqual(self.policy.kanban_root(), default)

    # --- no settings file, no env variable; the journal and the registered hook ------------------

    def test_config_file_is_not_read(self):
        decoy = self.tmp / "decoy.log"
        (self.tmp / "lim-conveyor" / "config.json").parent.mkdir(parents=True, exist_ok=True)
        (self.tmp / "lim-conveyor" / "config.json").write_text(
            json.dumps({"enabled": False, "allowed_statuses": ["done"], "log_path": str(decoy)}), encoding="utf-8")
        self.add_cards((card(1), "done"), (card(2), "ready"))
        self.assertEqual(self.call({"tasks": [{"goal": "without a card"}]})["action"], "block")  # enabled:false ignored
        self.assertEqual(self.call({"tasks": [{"goal": card(1)}]})["action"], "block")         # ["done"] ignored
        self.assertIsNone(self.call({"tasks": [{"goal": card(2)}]}))
        self.assertEqual(self.verdicts(), ["BLOCK", "BLOCK", "PASS"])                        # only decision lines
        self.assertFalse(decoy.exists())                                                      # log_path ignored

    def test_journal_follows_home_and_ignores_env(self):
        decoy = self.tmp / "decoy-home"
        os.environ["LIM_CONVEYOR_HOME"] = str(decoy)  # a leftover variable must not move the journal
        self.add_cards((card(1), "ready"))
        self.assertIsNone(self.call({"tasks": [{"goal": card(1)}]}))  # home=self.tmp (see call)
        default_home = self.plugin.check(                             # home=None → the board root, as in production
            tool_name="delegate_task", args={"tasks": [{"goal": card(1)}]}, task_id="t", session_id=SESSION,
            tool_call_id="c", turn_id="u", api_request_id="r", middleware_trace=[], conversation_id="v")
        self.assertIsNone(default_home)
        self.assertTrue(self.log.is_file())
        self.assertTrue((self.root / "logs" / "lim-conveyor.log").is_file())
        self.assertFalse(decoy.exists())
        self.assertEqual(self.plugin.log_path(self.root), self.root / "logs" / "lim-conveyor.log")

    def test_registered_hook_calls_check_without_home(self):
        hook_args = dict(tool_name="delegate_task", args={"tasks": [{"goal": card(1)}]}, task_id="t", session_id="s",
                         tool_call_id="c", turn_id="u", api_request_id="r", middleware_trace=[], conversation_id="v")
        self.add_cards((card(1), "ready"))
        self.assertIsNone(self.plugin._pre_tool_call(**hook_args))  # unmocked: the production journal, by the root
        self.assertTrue((self.root / "logs" / "lim-conveyor.log").is_file())
        self.assertFalse(self.log.exists())
        with mock.patch.object(self.plugin, "check", return_value="sentinel") as check:
            self.assertEqual(self.plugin._pre_tool_call(**hook_args), "sentinel")
        check.assert_called_once_with(**hook_args)
        self.assertNotIn("home", check.call_args.kwargs)

    def test_forty_parallel_calls_leave_one_line_each(self):
        self.add_cards((card(1), "ready"))

        def run(index):
            args = {"tasks": [{"goal": card(1) if index % 2 else f"without a card {index}"}]}
            try:
                return self.call(args, session_id=f"sess-{index:03d}-parallel")
            except Exception as exc:  # pragma: no cover - surfaced through the assertion below
                return exc
        with ThreadPoolExecutor(max_workers=40) as pool:
            results = list(pool.map(run, range(40)))
        self.assertEqual([r for r in results if isinstance(r, Exception)], [])
        self.assertEqual(sum(isinstance(r, dict) for r in results), 20)
        self.assertEqual(sum(r is None for r in results), 20)
        lines = self.read_log()
        self.assertEqual(len(lines), 40)
        self.assertEqual(sorted(line.split(" ")[2] for line in lines), ["BLOCK"] * 20 + ["PASS"] * 20)
        self.assertEqual(len({line.split(" ")[1] for line in lines}), 40)  # one line per call

    def test_duplicate_ids_listed_once(self):
        self.add_cards((card(1), "done"))
        message = self.call({"tasks": [{"goal": card(1)}, {"context": f"{card(1)} {card(1)}"}]})["message"]
        self.assertEqual(message.count(card(1)), 1)

    def test_find_ids_serializes_every_field(self):
        args = {"tasks": [{"goal": f"{card(1)} {card(1)}", "context": card(2), "meta": object()}], "extra": card(3)}
        self.assertEqual(self.policy.find_ids(args), [card(1), card(2), card(3)])
        self.assertEqual(self.policy.find_ids({"tasks": "not a list"}), [])
        self.assertEqual(self.policy.find_ids({"action": "continue", "message": f"more {card(4)}"}), [card(4)])

    def test_register_hooks(self):
        ctx = mock.Mock()
        self.plugin.register(ctx)
        ctx.register_hook.assert_called_once_with("pre_tool_call", self.plugin._pre_tool_call)


if __name__ == "__main__":
    unittest.main()
