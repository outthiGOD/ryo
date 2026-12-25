"""Offline tests: reviewed manifest, duplicate guard, ownership, explicit remote MCP."""
import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stdout, redirect_stderr
from pathlib import Path
from unittest.mock import patch, Mock

import addons as a


class AddonsTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name)
        env = patch.dict(os.environ, {"HOME": str(self.home), "FREEHAND_HOME": str(self.home / ".freehand"), "XDG_STATE_HOME": str(self.home / "state")})
        env.start()
        self.addCleanup(env.stop)
        self.runtime = self.home / ".local/share/ryo-freehand-only"
        self.runtime.mkdir(parents=True)
        (self.runtime / ".ryo-freehand-runtime-v1.json").write_text(json.dumps({"owner": "ryo-freehand-only-v1", "addon_context": [str(a.home()), str(self.home / "state")]}))
        self.profile = a.home() / "config.json"
        self.profile.parent.mkdir()
        self.config = {"provider": "external", "auth": "user", "notes": {"keep": True}, "mcp_servers": {}}
        self.profile.write_text(json.dumps(self.config))
        self.payload = b"---\nname: unique-skill\ndescription: Tests this feature\n---\nText only.\n"
        self.command = "A native command $ARGUMENTS\n"
        self.manifest = {"schema": 1,
            "skills": [{"name": "unique-skill", "repo": "owner/repo", "commit": "a"*40, "capability": "tests", "files": [{"target": "SKILL.md", "path": "skill/SKILL.md", "sha256": a.digest(self.payload)}]}],
            "commands": [{"name": "handoff", "capability": "handoff", "content": self.command, "sha256": a.digest(self.command.encode())}],
            "mcp": a.catalog()["mcp"]}
        p = patch.object(a, "catalog", return_value=self.manifest)
        p.start(); self.addCleanup(p.stop)
        p = patch.object(a, "fetch", return_value=self.payload)
        self.fetch = p.start(); self.addCleanup(p.stop)
        self.exe = self.runtime / "mcp-time/venv/bin/mcp-server-time"
        self.exe.parent.mkdir(parents=True)
        self.exe.write_text("#!/bin/sh\n")
        self.exe.chmod(0o700)
        self.time = Mock()
        self.time.install_time.return_value = str(self.exe)
        p = patch.object(a, "time_module", return_value=self.time)
        p.start(); self.addCleanup(p.stop)
        self.mark_exe=a.markitdown_executable()
        self.mark_exe.parent.mkdir(parents=True)
        self.mark_exe.write_text("#!/bin/sh\n")
        self.mark_exe.chmod(0o700)
        self.markitdown=Mock()
        self.markitdown.install_markitdown.return_value=str(self.mark_exe)
        p=patch.object(a,"markitdown_module",return_value=self.markitdown)
        p.start(); self.addCleanup(p.stop)

    def run_action(self, *args, status=0):
        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            self.assertEqual(a.main(args), status)

    def read(self):
        return json.loads(self.profile.read_text())

    def test_auto_install_and_repeat_preserves_config(self):
        self.run_action("install")
        self.assertEqual((a.home()/"skills/unique-skill/SKILL.md").read_bytes(), self.payload)
        self.assertEqual((a.home()/"commands/handoff.md").read_text(), self.command)
        self.assertEqual(self.read()["mcp_servers"], {"time": {"command": str(self.exe), "args": []}, "markitdown": {"command": str(self.mark_exe), "args": []}})
        for key in ("provider", "auth", "notes"):
            self.assertEqual(self.read()[key], self.config[key])
        self.run_action("install")
        self.assertEqual(self.fetch.call_count, 1)
        self.time.install_time.assert_called_once()
        self.markitdown.install_markitdown.assert_called_once()
        self.run_action("uninstall")
        self.assertEqual(self.read(), self.config)
        self.assertFalse((a.home()/"skills/unique-skill").exists())
        self.assertFalse((a.home()/"commands/handoff.md").exists())

    def test_disable_persists_and_remote_opt_in(self):
        self.run_action("install")
        self.run_action("disable", "time")
        self.run_action("install")
        self.assertEqual(self.read()["mcp_servers"], {"markitdown": {"command": str(self.mark_exe), "args": []}})
        self.run_action("enable", "context7")
        self.assertIn("context7", self.read()["mcp_servers"])
        self.run_action("enable", "time")
        self.assertIn("time", self.read()["mcp_servers"])
        self.run_action("uninstall")
        self.assertEqual(self.read(), self.config)

    def test_context_mode_opt_in_and_duplicate_guard(self):
        self.run_action("install")
        self.assertNotIn("context-mode", self.read()["mcp_servers"])
        context = Mock()
        exe = a.context_executable()
        exe.parent.mkdir(parents=True)
        exe.write_text("#!/bin/sh\n")
        exe.chmod(0o700)
        context.install_context.return_value = str(exe)
        with patch.object(a,"context_module",return_value=context):
            self.run_action("enable","context-mode")
            self.run_action("enable","context-mode")
            context.install_context.assert_called_once()
            self.assertEqual(self.read()["mcp_servers"]["context-mode"]["command"],str(exe))
            self.run_action("disable","context-mode")
            self.assertNotIn("context-mode",self.read()["mcp_servers"])
            context.uninstall_context.assert_called_once()
        cfg=self.read()
        cfg["mcp_servers"]["existing"]={"command":"npx","args":["context-mode@2.2.25"]}
        self.profile.write_text(json.dumps(cfg))
        with patch.object(a,"context_module",return_value=context):
            self.run_action("enable","context-mode")
            context.install_context.assert_called_once()

    def test_markitdown_default_disable_persists_and_reenable(self):
        self.run_action("install")
        self.assertEqual(self.read()["mcp_servers"]["markitdown"]["command"],str(self.mark_exe))
        self.run_action("install")
        self.markitdown.install_markitdown.assert_called_once()
        self.run_action("disable","markitdown")
        self.assertNotIn("markitdown",self.read()["mcp_servers"])
        self.markitdown.uninstall_markitdown.assert_called_once()
        self.run_action("install")
        self.assertNotIn("markitdown",self.read()["mcp_servers"])
        self.markitdown.install_markitdown.assert_called_once()
        self.run_action("enable","markitdown")
        self.assertEqual(self.markitdown.install_markitdown.call_count,2)
        self.assertIn("markitdown",self.read()["mcp_servers"])

    def test_markitdown_does_not_duplicate_existing_converter(self):
        self.config["mcp_servers"]["existing-converter"]={"command":"uvx","args":["markitdown-mcp"]}
        self.profile.write_text(json.dumps(self.config))
        self.run_action("install")
        self.assertNotIn("markitdown",self.read()["mcp_servers"])
        self.markitdown.install_markitdown.assert_not_called()
        self.run_action("enable","markitdown")
        self.markitdown.install_markitdown.assert_not_called()
        self.run_action("uninstall")
        self.assertEqual(self.read(),self.config)

    def test_user_reference_to_managed_runtime_is_preserved(self):
        self.run_action("install")
        exe=self.mark_exe
        cfg=self.read()
        python=exe.parent/"venv/bin/python"
        python.parent.mkdir(parents=True)
        python.symlink_to("/usr/bin/python3")
        cfg["mcp_servers"]["custom"]={"command":str(python),"args":["my_tool.py"]}
        self.profile.write_text(json.dumps(cfg))
        self.run_action("disable","markitdown")
        self.run_action("uninstall")
        self.assertIn("custom",self.read()["mcp_servers"])
        self.markitdown.uninstall_markitdown.assert_not_called()
        self.assertTrue(a.runtime_referenced({"a":{"command":"python","args":[f"--file={exe.parent/'settings.json'}"]}},exe.parent))

    def test_existing_semantic_aliases_skip(self):
        other = a.home()/"skills/other-name/SKILL.md"
        other.parent.mkdir(parents=True)
        other.write_bytes(self.payload)
        self.config["mcp_servers"] = {"ryo-time": {"command": "python", "args": ["-m", "ryo.mcp", "ryo-time"]}, "docs": {"command": "npx", "args": ["-y", "@upstash/context7-mcp@2.0.0"]}, "converter": {"command":"uvx","args":["markitdown-mcp"]}}
        self.profile.write_text(json.dumps(self.config))
        self.run_action("install")
        self.run_action("enable", "context7")
        self.assertEqual(self.read(), self.config)
        self.assertFalse((a.home()/"skills/unique-skill").exists())
        self.time.install_time.assert_not_called()
        self.run_action("uninstall")
        self.assertTrue(other.is_file())
        self.assertEqual(self.read(), self.config)

    def test_modified_files_and_server_are_not_removed(self):
        self.run_action("install")
        skill = a.home()/"skills/unique-skill/SKILL.md"
        skill.write_text("personal")
        cfg = self.read()
        cfg["mcp_servers"]["time"] = {"command": "other-time"}
        self.profile.write_text(json.dumps(cfg))
        self.run_action("uninstall")
        self.assertEqual(skill.read_text(), "personal")
        del cfg["mcp_servers"]["markitdown"]
        self.assertEqual(self.read(), cfg)

    def test_fetch_failure_keeps_profile_and_unpublished_skill(self):
        self.fetch.side_effect = ValueError("bad checksum")
        self.run_action("install", status=1)
        self.assertFalse((a.home()/"skills/unique-skill").exists())
        self.assertEqual(self.read(), self.config)
        self.time.install_time.assert_not_called()
        self.markitdown.install_markitdown.assert_not_called()

    def test_symlink_and_invalid_config_refusal(self):
        elsewhere = self.home/"other"
        elsewhere.mkdir()
        (a.home()/"skills").symlink_to(elsewhere, target_is_directory=True)
        self.run_action("install", status=1)
        self.assertEqual(list(elsewhere.iterdir()), [])
        (a.home()/"skills").unlink()
        self.profile.write_text('{"mcp_servers": []}')
        self.run_action("enable", "context7", status=1)
        self.assertEqual(self.profile.read_text(), '{"mcp_servers": []}')

    def test_cross_profile_and_state_refused(self):
        self.run_action("install")
        with patch.dict(os.environ, {"FREEHAND_HOME": str(self.home / "other") } ):
            self.run_action("disable", "time", status=1)
            self.assertFalse((self.home / "other").exists())
        with patch.dict(os.environ, {"XDG_STATE_HOME": str(self.home / "other-state") } ):
            self.run_action("uninstall", status=1)
        self.assertIn("time", self.read()["mcp_servers"])

    def test_forged_mcp_ownership_preserved(self):
        self.run_action("install")
        cfg = self.read()
        cfg["mcp_servers"]["personal"] = {"url": "https://example.org/mcp"}
        cfg["mcp_servers"]["context7"] = {"url": "https://example.org/private"}
        self.profile.write_text(json.dumps(cfg))
        state = a.load_state()
        for name in ("personal", "context7"):
            state["mcp"][name] = a.fingerprint(cfg["mcp_servers"][name])
        a.save(state)
        self.run_action("uninstall")
        self.assertEqual(self.read()["mcp_servers"], {k: cfg["mcp_servers"][k] for k in ("personal", "context7")})

    def test_uninstall_refuses_non_catalog_owned_paths(self):
        self.run_action("install")
        extra = a.home()/"commands/personal.md"
        extra.write_text("private")
        state = a.load_state()
        state["files"]["commands/personal.md"] = a.digest(extra.read_bytes())
        a.save(state)
        self.run_action("uninstall")
        self.assertEqual(extra.read_text(), "private")


class ManifestTests(unittest.TestCase):
    def test_catalog_unique_and_text_only(self):
        data = a.catalog()
        self.assertEqual(len(data["skills"]), 24)
        self.assertEqual(len(data["commands"]), 1)
        self.assertEqual({e["name"] for e in data["mcp"]}, {"time", "context7", "context-mode", "markitdown"})
        for entry in data["skills"]:
            self.assertRegex(entry["commit"], r"^[0-9a-f]{40}$")
            for file in entry["files"]:
                self.assertRegex(file["sha256"], r"^[0-9a-f]{64}$")
                self.assertIn(Path(file["target"]).suffix, {".md", ".txt"})
        self.assertEqual(len({e["capability"] for k in ("skills","commands","mcp") for e in data[k]}), 29)

    def test_inline_skill_checksum(self):
        data=a.catalog()
        entry=next(e for e in data["skills"] if e["name"]=="ryo-academic-editor")
        file=next(f for f in entry["files"] if f["target"]=="SKILL.md")
        self.assertEqual(a.fetch(entry["repo"],entry["commit"],file),file["content"].encode())
        with self.assertRaises(ValueError):
            a.fetch(entry["repo"],entry["commit"],{**file,"content":"changed"})

    def test_fetch_checksum_and_traversal(self):
        fake = Mock()
        fake.__enter__ = Mock(return_value=fake)
        fake.__exit__ = Mock(return_value=False)
        fake.read.return_value = b"bad"
        with patch.object(a.urllib.request, "build_opener") as opener:
            opener.return_value.open.return_value = fake
            with self.assertRaises(ValueError):
                a.fetch("org/repo", "a"*40, {"path": "SKILL.md", "sha256": "0"*64})
            with self.assertRaises(ValueError):
                a.fetch("org/repo", "a"*40, {"path": "../secret", "sha256": "0"*64})


if __name__ == "__main__":
    unittest.main()
