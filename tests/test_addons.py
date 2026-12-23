"""No API credentials, network or live GPU required."""
import contextlib
import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from ryo import addons, cli, config, freehand, mcp


class AddonTests(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.dict(os.environ, HOME=str(self.home)))
        self.output = self.enterContext(contextlib.redirect_stdout(io.StringIO()))
        self.enterContext(contextlib.redirect_stderr(io.StringIO()))
        self.debug = config.freehand_dir() / "skills/ryo-debug/SKILL.md"

    def test_default_bundle_and_repeat(self):
        addons.ensure_defaults()
        self.assertEqual(len(addons.skills().keys() - addons.OPTIONAL), 12)
        for name, text in addons.skills().items():
            self.assertTrue(text.startswith(f"---\nname: {name}\ndescription: "))
            path = self.debug.parents[1] / name / "SKILL.md"
            if name in addons.OPTIONAL:
                self.assertFalse(path.exists())
            else:
                self.assertEqual(path.read_text(), text)
        self.assertIn("MIT License", self.debug.read_text())
        self.assertEqual(freehand.read_config()["mcp_servers"],
                         {k: v for k, v in addons.servers().items() if k not in addons.OPTIONAL})
        with patch.object(freehand, "write_config") as save:
            addons.sync("install")
            save.assert_not_called()
        self.assertEqual(cli.main(["fh", "addons"]), 0)
        self.assertIn("context7: установлено", self.output.getvalue())

    def test_foreign_entries_and_edited_files_survive(self):
        expected = {"active_connection": "chatgpt", "hooks": {"other": ["x"]},
                    "mcp_servers": {"context7": {"url": "https://example.org"}, "mine": {"command": "custom"}}}
        freehand.write_config(expected)
        self.debug.parent.mkdir(parents=True)
        self.debug.write_text("custom")
        addons.sync("install")
        other = self.debug.parents[1] / "ryo-gpu/SKILL.md"
        other.write_text("edited")
        addons.sync("remove")
        self.assertEqual(freehand.read_config(), expected)
        self.assertEqual(self.debug.read_text(), "custom")
        self.assertEqual(other.read_text(), "edited")

    def test_offline_preference_survives_upgrade(self):
        addons.ensure_defaults()
        self.assertEqual(cli.main(["fh", "addons", "remove", "context7"]), 0)
        self.debug.unlink()
        with patch.object(addons, "__version__", "future"):
            addons.ensure_defaults()
        self.assertNotIn("context7", freehand.read_config()["mcp_servers"])
        self.assertFalse(self.debug.exists())
        addons.sync("install", "ryo-debug")
        self.assertTrue(self.debug.is_file())
        self.assertNotIn("context7", freehand.read_config()["mcp_servers"])

    def test_bad_config_preserved(self):
        config.freehand_dir().mkdir()
        for raw in ("oops", '{"mcp_servers": []}'):
            config.freehand_config_file().write_text(raw)
            self.assertEqual(cli.main(["freehand", "addons", "install"]), 1)
            self.assertEqual(config.freehand_config_file().read_text(), raw)
            self.assertFalse(self.debug.exists())

    def test_symlink_skipped(self):
        self.debug.parent.mkdir(parents=True)
        self.debug.symlink_to(self.home / "other")
        addons.sync("install")
        self.assertTrue(self.debug.is_symlink())
        self.assertFalse((self.home / "other").exists())

    def test_named_removal_is_scoped(self):
        addons.ensure_defaults()
        self.assertEqual(cli.main(["fh", "addons", "remove", "../other"]), 1)
        addons.sync("remove", "ryo-debug")
        self.assertFalse(self.debug.exists())
        self.assertEqual(len(list(self.debug.parents[1].glob("*/SKILL.md"))), 11)
        self.assertEqual(freehand.read_config()["mcp_servers"],
                         {k: v for k, v in addons.servers().items() if k not in addons.OPTIONAL})

    def test_new_bundle_refreshes_owned_skills(self):
        addons.ensure_defaults()
        updated = {**addons.skills(), "ryo-debug": "updated"}
        with patch.object(addons, "skills", return_value=updated), patch.object(addons, "__version__", "new"):
            addons.ensure_defaults()
        self.assertEqual(self.debug.read_text(), "updated")


class McpTests(unittest.TestCase):
    def test_protocol(self):
        self.assertIsNone(mcp.reply("ryo-system", {"method": "notifications/initialized"}))
        init = mcp.reply("ryo-system", {"id": 0, "method": "initialize"})
        self.assertEqual(init["result"]["protocolVersion"], "2025-06-18")
        listing = mcp.reply("ryo-git", {"id": 1, "method": "tools/list"})
        self.assertEqual({t["name"] for t in listing["result"]["tools"]}, {"history", "status", "changes"})

    def test_no_custom_arguments_or_cross_server_calls(self):
        for params in [{"name": "status", "arguments": {"path": "/tmp"}}, {"name": "resources"}, None, {}]:
            reply = mcp.reply("ryo-git", {"id": 2, "method": "tools/call", "params": params})
            self.assertEqual(reply["error"]["code"], -32602)

    def test_resources_omit_freehand_token(self):
        with patch.object(mcp.magnitude, "query_nvidia", return_value=None):
            data = mcp.reply("ryo-system", {"id": 3, "method": "tools/call", "params": {"name": "resources"}})
        self.assertEqual(set(json.loads(data["result"]["content"][0]["text"])),
                         {"gpu", "disk_free_gb", "ram_total_gb", "ram_avail_gb"})


class ExtensionTests(unittest.TestCase):
    def test_assets_and_edits(self):
        home = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.dict(os.environ, HOME=home))
        addons.sync("install", "unslop")
        base = config.freehand_dir() / "skills/unslop"
        doc = base / "references/signs.md"
        self.assertTrue(doc.is_file())
        self.assertTrue((base / "scripts/story.mjs").is_file())
        self.assertEqual(len(list(base.glob("references/refs/*.webp"))), 5)
        doc.write_text("custom")
        addons.sync("remove", "unslop")
        self.assertEqual(doc.read_text(), "custom")
        self.assertFalse((base / "scripts/story.mjs").exists())

    def test_catalog(self):
        with contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(cli.main(["apis", "weather", "--https", "--no-auth"]), 0)
        self.assertIn("Open-Meteo", out.getvalue())
        self.assertNotIn("Auth=apiKey", out.getvalue())

    def test_context_mode_limits(self):
        import hashlib
        from ryo.context_mode import PACKAGE, SHA256, allowed
        self.assertEqual(hashlib.sha256(PACKAGE.read_bytes()).hexdigest(), SHA256)
        def call(name, **args):
            return allowed({"method": "tools/call", "params": {"name": name, "arguments": args}})
        self.assertTrue(call("ctx_index", content="example"))
        self.assertTrue(call("ctx_search", queries=["example"]))
        self.assertFalse(call("ctx_index", path="/etc/passwd"))
        self.assertFalse(call("ctx_index", url="https://example.com"))
        self.assertFalse(call("ctx_execute", code="pwd"))


class LiveCheckTests(unittest.TestCase):
    def setUp(self):
        self.home = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.dict(os.environ, HOME=self.home))
        self.output = self.enterContext(contextlib.redirect_stdout(io.StringIO()))
        self.enterContext(contextlib.redirect_stderr(io.StringIO()))
        self.enterContext(patch.object(config, "find_bin", return_value="/bin/freehand"))
        addons.sync("install")
        self.calls = []

    def probe(self, argv, **kwargs):
        from subprocess import CompletedProcess
        self.calls.append(argv[1:])
        if argv[1] == "skills":
            text = "".join(f"{name}  Description\n    {config.freehand_dir()}/skills/{name}/SKILL.md\n"
                           for name in addons.skills())
        else:
            text = "\n".join(t + "  Description" for t in addons.EXPECTED_TOOLS[argv[-1]])
        return CompletedProcess(argv, 0, text, "")

    def test_check_contacts_only_managed_servers_and_respects_offline(self):
        addons.sync("remove", "ryo-git")
        data = freehand.read_config()
        data["mcp_servers"]["context-mode"] = {"command": "custom"}
        freehand.write_config(data)
        with patch.object(config, "run_cmd", side_effect=self.probe):
            self.assertEqual(cli.main(["fh", "addons", "check"]), 0)
            self.assertEqual(self.calls, [["skills"], ["mcp", "tools", "ryo-system"]])
            self.assertEqual(cli.main(["fh", "addons", "check", "--online"]), 0)
            self.assertIn(["mcp", "tools", "context7"], self.calls)
            self.assertNotIn(["mcp", "tools", "context-mode"], self.calls)

    def test_check_reports_missing_skill_and_tools(self):
        def incomplete(argv, **kwargs):
            result = self.probe(argv)
            result.stdout = result.stdout.replace("ryo-debug", "renamed").replace("ctx_search", "other")
            return result
        with patch.object(config, "run_cmd", side_effect=incomplete):
            self.assertEqual(cli.main(["fh", "addons", "check"]), 1)
        self.assertIn("ctx_search", self.output.getvalue())
        self.assertIn("ryo-debug", self.output.getvalue())
        self.assertIn(["mcp", "tools", "context-mode"], self.calls)
