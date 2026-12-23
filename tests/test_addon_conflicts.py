"""Exercise ownership, effective scope and filtered MCP metadata, offline."""
import contextlib
import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from subprocess import CompletedProcess
from unittest.mock import patch

from ryo import addon_conflicts as conflicts, addons, cli, config, context_mode, freehand


class RegistryConflicts(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.dict(os.environ, HOME=str(self.home), FREEHAND_HOME="", FREEHAND_SESSION=""))
        self.output = self.enterContext(contextlib.redirect_stdout(io.StringIO()))
        self.errors = self.enterContext(contextlib.redirect_stderr(io.StringIO()))
        self.enterContext(patch.object(config, "find_bin", return_value="/bin/freehand"))
        self.calls = []

    def probe(self, argv, **kwargs):
        self.calls.append(argv[1:])
        if argv[1] == "skills":
            text = "".join(f"{name}  Description\n    {config.freehand_dir()}/skills/{name}/SKILL.md\n"
                           for name in addons.skills() if (config.freehand_dir()/"skills"/name/"SKILL.md").exists())
        else:
            text = "\n".join(t + "  Description" for t in addons.EXPECTED_TOOLS[argv[-1]])
        return CompletedProcess(argv, 0, text, "")

    def test_equivalent_alias_prevents_duplicate_but_is_never_claimed_or_launched(self):
        alias = {**addons.servers()["context7"], "headers": {}}
        freehand.write_config({"mcp_servers": {"my-docs": alias}})
        addons.ensure_defaults()
        for action in ("sync", "install"):
            with self.subTest(action=action):
                if action == "install":
                    self.assertEqual(cli.main(["fh", "addons", "install", "context7"]), 1)
                    self.assertIn("не подключено повторно", self.errors.getvalue())
                else:
                    result = addons.sync(action, "context7")
                    self.assertIn("не подключено повторно", result[0])
                self.assertEqual(freehand.read_config()["mcp_servers"]["my-docs"], alias)
                self.assertNotIn("context7", freehand.read_config()["mcp_servers"])
                self.assertNotIn("my-docs", addons.read_state()["owned"])
        self.assertIn("my-docs", addons.sync("list", "context7")[0])
        with patch.object(config, "run_cmd", side_effect=self.probe):
            self.assertEqual(cli.main(["fh", "addons", "check", "--online"]), 0)
        self.assertNotIn(["mcp", "tools", "my-docs"], self.calls)
        self.assertNotIn(["mcp", "tools", "context7"], self.calls)
        addons.sync("remove", "context7")
        self.assertEqual(freehand.read_config()["mcp_servers"]["my-docs"], alias)

    def test_managed_existing_alias_report_and_explicit_remove_preserves_alias(self):
        addons.sync("install")
        cfg = freehand.read_config()
        cfg["mcp_servers"]["another-docs"] = addons.servers()["context7"]
        freehand.write_config(cfg)
        with patch.object(config, "run_cmd", side_effect=self.probe):
            self.assertEqual(cli.main(["fh", "addons", "check"]), 1)
        self.assertIn("another-docs", self.output.getvalue())
        addons.sync("remove", "context7")
        with patch.object(config, "run_cmd", side_effect=self.probe):
            self.assertEqual(cli.main(["fh", "addons", "check"]), 1)
        self.assertIn("всё ещё подключён", self.output.getvalue())
        self.assertIn("another-docs", freehand.read_config()["mcp_servers"])

    def test_conservative_alias_equivalence(self):
        spec = addons.servers()["ryo-git"]
        same = {**spec, "persistent": False, "env": {}}
        different = {**spec, "env": {"SECRET_TOKEN": "do not report"}}
        self.assertEqual(conflicts.server_aliases("ryo-git", spec, {"same": same, "different": different}), ["same"])
        self.assertNotEqual(conflicts.server_key(spec), conflicts.server_key({**spec, "args": []}))
        self.assertNotEqual(conflicts.server_key(spec), conflicts.server_key({**spec, "persistent": 0}))
        self.assertNotEqual(conflicts.server_key({"url": "https://example.invalid/a"}),
                            conflicts.server_key({"url": "https://example.invalid/a/"}))

    def test_same_declared_user_skill_name_not_installed_twice(self):
        custom = config.freehand_dir()/"skills"/"custom-debug"/"SKILL.md"
        custom.parent.mkdir(parents=True)
        custom.write_text('---\nname: "ryo-debug"\ndescription: mine\n---\nprivate')
        with self.assertRaisesRegex(ValueError, "не подключено повторно"):
            addons.sync("install", "ryo-debug")
        self.assertFalse((custom.parents[1]/"ryo-debug"/"SKILL.md").exists())
        self.assertIn("private", custom.read_text())

    def test_existing_user_command_and_edited_disabled_items_remain_truthful(self):
        addons.sync("install")
        addons.sync("install", "ryo-handoff")
        path = config.freehand_dir()/"commands"/"ryo-handoff.md"
        path.write_text("mine")
        doc = config.freehand_dir()/"skills"/"ryo-debug"/"SKILL.md"
        doc.write_text("mine")
        cfg = freehand.read_config()
        cfg["mcp_servers"]["ryo-git"] = {"command":"never-run"}
        freehand.write_config(cfg)
        for name in ("ryo-git", "ryo-debug", "ryo-handoff"):
            self.assertIn("не может отключить", addons.sync("remove", name)[0])
        with patch.object(config, "run_cmd", side_effect=self.probe):
            self.assertEqual(cli.main(["fh", "addons", "check"]), 0)
        report = self.output.getvalue()
        self.assertIn("ryo-git: пользовательская настройка", report)
        self.assertIn("ryo-debug: пользовательская версия", report)
        self.assertIn("ryo-handoff: пользовательская команда", report)
        self.assertNotIn(["mcp", "tools", "ryo-git"], self.calls)
        self.assertNotIn("never-run", report)

    def test_trusted_project_slash_command_shadows_managed_command_and_skill(self):
        addons.sync("install")
        addons.sync("install", "ryo-handoff")
        root = self.home/"project"
        files = root/".freehand"/"commands"
        files.mkdir(parents=True)
        (files/"ryo-handoff.md").write_text("private command")
        (files/"RYO-DEBUG.md").write_text("private command")
        with patch.object(conflicts, "cwd_scopes", return_value=[root]), patch.object(config, "run_cmd", side_effect=self.probe):
            self.assertEqual(cli.main(["fh", "addons", "check"]), 1)
        self.assertIn("/ryo-handoff перекрыта", self.output.getvalue())
        self.assertIn("/ryo-debug перекрывает", self.output.getvalue())
        self.assertNotIn("private command", self.output.getvalue())
        with patch.object(conflicts, "cwd_scopes", return_value=[]), patch.object(config, "run_cmd", side_effect=self.probe):
            self.assertEqual(cli.main(["fh", "addons", "check"]), 0)

    def test_case_insensitive_project_skill_slash_conflict(self):
        addons.sync("install")
        root = self.home / "project"
        custom = root / ".agents/skills/another/SKILL.md"
        custom.parent.mkdir(parents=True)
        custom.write_text("---\nname: RYO-REVIEW\ndescription: other\n---\nprivate")
        with patch.object(conflicts, "cwd_scopes", return_value=[root]), patch.object(config, "run_cmd", side_effect=self.probe):
            self.assertEqual(cli.main(["fh", "addons", "check"]), 1)
        self.assertIn("ryo-review: несколько навыков", self.output.getvalue())
        self.assertEqual(custom.read_text().splitlines()[-1], "private")

    def test_conflict_scan_skips_symlink_roots_and_nonregular_command(self):
        addons.sync("install")
        path = config.freehand_dir() / "commands/ryo-handoff.md"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.mkdir()
        with patch.object(config, "run_cmd", side_effect=self.probe):
            self.assertEqual(cli.main(["fh", "addons", "check"]), 0)
        self.assertIn("не обычный файл", self.output.getvalue())
        self.assertTrue(path.is_dir())
        root = config.freehand_dir() / "skills"
        target = self.home / "moved-skills"
        root.rename(target)
        root.symlink_to(target, target_is_directory=True)
        with patch.object(config, "run_cmd") as launch:
            self.assertEqual(cli.main(["fh", "addons", "check"]), 1)
            launch.assert_not_called()
        self.assertTrue(root.is_symlink())

    def test_scope_uses_git_root_only_when_trusted(self):
        root = self.home/"r"
        cwd = root/"child"
        cwd.mkdir(parents=True)
        response = CompletedProcess([], 0, str(root)+"\n", "")
        with patch.object(conflicts.subprocess, "run", return_value=response):
            self.assertEqual(conflicts.cwd_scopes({"projects": {str(root): "trusted"}}, cwd), [root, cwd])
            self.assertEqual(conflicts.cwd_scopes({"projects": {str(root): "untrusted"}}, cwd), [])

    def test_symlink_target_not_read_by_own_conflict_scanner(self):
        root = config.freehand_dir()/"skills"
        custom = root/"ryo-debug"
        custom.mkdir(parents=True)
        outside = self.home/"outside"
        outside.write_text("secret")
        link = custom/"SKILL.md"
        link.symlink_to(outside)
        with patch.object(conflicts, "skill_name", side_effect=AssertionError("must not read symlink")):
            self.assertEqual(conflicts.skill_paths(root, {"ryo-debug"}), {"ryo-debug": [link]})


class ContextDescriptions(unittest.TestCase):
    def test_metadata_does_not_recommend_disabled_upstream_tools(self):
        from types import SimpleNamespace
        original = {"jsonrpc": "2.0", "id": 1, "result": {"instructions": "Use ctx_execute"}}
        tool = {"name": "ctx_index", "inputSchema": {"properties": {"path": {}, "url": {}}}, "description": "use URL"}
        listing = {"jsonrpc":"2.0", "id":2, "result":{"tools":[tool,{"name":"ctx_execute"}]}}
        proc = SimpleNamespace(stdin=io.StringIO(), stdout=io.StringIO(json.dumps(original)+"\n"+json.dumps(listing)+"\n"))
        requests = '\n'.join(json.dumps({"id":n, "method":method}) for n, method in [(1,"initialize"),(2,"tools/list")]) + '\n'
        out = io.StringIO()
        with patch("sys.stdin", io.StringIO(requests)), contextlib.redirect_stdout(out):
            context_mode.bridge(proc)
        init, tools = map(json.loads, out.getvalue().splitlines())
        self.assertNotIn("ctx_execute", init["result"]["instructions"])
        self.assertEqual([x["name"] for x in tools["result"]["tools"]], ["ctx_index"])
        self.assertNotIn("url", tools["result"]["tools"][0]["inputSchema"]["properties"])
