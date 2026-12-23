"""Shared menu coverage, confirmation and persistent FreeHand-only rendering.

All command execution and engine selection are mocked; no component installation,
network calls, GPU workloads, configuration replacement or services are started.
"""
import io
import subprocess
import unittest
from contextlib import redirect_stdout
from unittest.mock import Mock, patch

from ryo import cli, config, engine, menu, panel, tui


CFG = {"general": {}, "presets": {"agent": {"description": "test", "context": "128k"}}}


def leaves(items):
    for item in items:
        if item.children:
            yield from leaves(item.children)
        else:
            yield item


class CoverageTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(config, "security_level", return_value="medium"))
        self.enterContext(patch.object(config, "load_state", return_value={}))

    def items(self, mode):
        with patch.object(engine, "current", return_value=mode):
            return list(leaves(menu.actions(CFG)))

    def test_command_families_covered_in_local_mode(self):
        commands = {item.args for item in self.items("magnitude")}
        expected = {
            ("web",), ("fh", "open"), ("fh", "start", "--no-open"), ("fh", "status"),
            ("fh", "use"), ("fh", "stop"), ("fh", "restart"), ("fh", "security", "medium"),
            ("engine", "use", "off"), ("engine", "list"), ("engine", "status"),
            ("engine", "install", "magnitude"), ("engine", "install", "basalt"),
            ("engine", "setup", "magnitude"), ("engine", "setup", "basalt"),
            ("engine", "pull", "basalt"), ("engine", "configure", "basalt"),
            ("fh", "addons", "list"), ("fh", "addons", "check"), ("fh", "addons", "check", "--online"),
            ("fh", "addons", "install"), ("fh", "addons", "remove"), ("fh", "addons", "sync"),
            ("start",), ("stop",), ("models", "list"), ("models", "info"), ("models", "rm"),
            ("models", "search"), ("models", "verify"), ("pull",), ("preset", "list"),
            ("preset", "edit"), ("preset", "agent"), ("preset", "agent", "--no-load"), ("mode", "coding"),
            ("set", "ctx"), ("set", "vram"), ("set", "temp"), ("set", "idle"),
            ("set", "effort", "high"), ("backup", "create"), ("backup", "list"), ("backup", "restore"),
            ("comfy",), ("comfy", "--no-open"), ("comfy", "stop"), ("off",),
            ("status",), ("dashboard", "--once"), ("doctor",), ("doctor", "--deep"),
            ("bench",), ("engine", "benchmark"), ("restart", "all"),
            ("audit",), ("audit", "-n"), ("audit", "--blocked"), ("logs", "audit"),
            ("guard", "test"), ("apis",), ("apis", "--categories"), ("update",),
            ("update", "self"), ("update", "rollback"),
        }
        self.assertFalse(expected - commands, expected - commands)
        # Do not expose a means to skip protection/removal confirmation.
        self.assertFalse(any(c[:2] == ("guard", "edit") for c in commands))
        self.assertFalse(any(c[:2] == ("models", "rm") and "--yes" in c for c in commands))

    def test_off_mode_is_consistent_and_still_allows_explicit_reenable(self):
        with patch.object(engine, "current", return_value="off"):
            tree = menu.actions(CFG, tab=True)
        selected = next(i for i in leaves(tree) if i.args == ("engine", "use", "off"))
        self.assertEqual(selected.badge, "выбран")
        self.assertEqual(tree[0].args, ("web", "--tab"))
        self.assertFalse(tree[0].confirm)
        self.assertIn("без локальной модели", tree[0].hint)
        commands = {i.args for i in leaves(tree)}
        self.assertFalse(any(c[0] in {"start", "stop", "pull", "set", "models", "bench", "mode"} for c in commands))
        self.assertNotIn(("engine", "benchmark"), commands)
        self.assertNotIn(("preset", "agent"), commands)
        self.assertNotIn(("restart", "all"), commands)
        self.assertIn(("engine", "use", "magnitude"), commands)
        self.assertIn(("engine", "use", "basalt"), commands)
        self.assertIn(("fh", "start", "--no-open"), commands)
        self.assertIn(("off",), commands)
        self.assertIn(("comfy",), commands)

    def test_optional_extensions_have_named_actions_in_engine_off_mode(self):
        commands = {item.args: item for item in self.items("off")}
        for name in ("ryo-table-check", "ryo-config-merge", "ryo-release-notes", "ryo-data", "ryo-time", "ryo-handoff"):
            for verb in ("install", "remove"):
                item = commands[("fh", "addons", verb, name)]
                self.assertTrue(item.confirm)
                self.assertFalse(item.prompt)

    def test_restore_appends_confirmation_flag_only_to_valid_user_id(self):
        action = next(i for i in self.items("off") if i.args == ("backup", "restore"))
        view = Mock()
        for supplied in (None, "", "  --yes", "bad\nvalue"):
            view.ask.return_value = supplied
            with patch.object(tui, "run_command") as launch:
                tui.activate(view, action)
                launch.assert_not_called()
        view.ask.side_effect = ["2026-01-02_03-04", None]
        with patch.object(tui, "run_command") as launch:
            tui.activate(view, action)
            launch.assert_not_called()
        view.ask.side_effect = ["2026-01-02_03-04", True]
        with patch.object(tui, "run_command") as launch:
            tui.activate(view, action)
            self.assertEqual(launch.call_args.args[1].args,
                             ("backup", "restore", "2026-01-02_03-04", "--yes"))

    def test_classic_plain_off_selection_dispatches_same_args_on_consent(self):
        def pick(labels, prompt, **kwargs):
            return next(row for row in labels if row.startswith("Движок:" if prompt == "ryo control" else "Только FreeHand"))
        with patch.object(engine, "current", return_value="magnitude"), \
             patch.object(menu.sys.stdin, "isatty", return_value=True), \
             patch.object(cli, "pick_item", side_effect=pick), \
             patch.object(cli, "_confirm", side_effect=[False, True]), patch.object(cli, "main", return_value=0) as execute:
            self.assertEqual(cli.cmd_menu(CFG, ["--plain"]), 0)
            execute.assert_not_called()
            self.assertEqual(cli.cmd_menu(CFG, ["--plain"]), 0)
            execute.assert_called_once_with(["engine", "use", "off"])

    def test_dmenu_typed_value_is_one_arg_and_result_is_local(self):
        def pick(labels, prompt, **kwargs):
            if prompt == "ryo control":
                return next(x for x in labels if x.startswith("Настройки"))
            if prompt == "Настройки":
                return next(x for x in labels if x.startswith("Восстановить резервную копию"))
            if prompt.startswith("ID из списка"):
                return "test ID & $HOME"
            return None
        with patch.object(engine, "current", return_value="off"), \
             patch.object(menu.sys.stdin, "isatty", return_value=False), \
             patch.object(cli, "pick_item", side_effect=pick), patch.object(cli, "_confirm", return_value=True), \
             patch.object(menu.subprocess, "run", return_value=subprocess.CompletedProcess([], 3, "local result", "")) as execute:
            self.assertEqual(cli.cmd_menu(CFG, ["--dmenu"]), 3)
            call = execute.call_args.args[0]
            self.assertEqual(call[-4:], ["backup", "restore", "test ID & $HOME", "--yes"])
            self.assertNotIn("shell", execute.call_args.kwargs)

    def test_off_panel_reports_disabled_engine_not_loaded_model(self):
        data = {"version": "test", "engine": "off", "preset": "agent", "security_level": "medium",
                "gpu": None, "loaded_model": None, "services": {"magnitude": False, "basalt": False,
                "freehand": True, "comfyui": False}}
        with redirect_stdout(io.StringIO()) as out:
            panel.render(data, {"ram_total_gb": 32, "ram_avail_gb": 16})
        self.assertIn("Только FreeHand", out.getvalue())
        self.assertIn("Локальный движок отключён", out.getvalue())
        self.assertIn("Без локального пресета", out.getvalue())

if __name__ == "__main__":
    unittest.main()
