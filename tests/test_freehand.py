"""Unit tests for ryo.freehand data safety, compaction consistency, hooks, and AGENTS.md preservation."""
from __future__ import annotations

import io
import json
import os
import shutil
import subprocess
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

from ryo import config, freehand


class TestFreeHandSync(unittest.TestCase):
    def setUp(self) -> None:
        self._old_home = os.environ.get("HOME")
        self._tmp = Path(tempfile.mkdtemp())
        os.environ["HOME"] = str(self._tmp)

        root = Path(__file__).resolve().parents[1]
        (self._tmp / ".config" / "ryo" / "prompts").mkdir(parents=True)
        shutil.copy(root / "config" / "presets.toml", self._tmp / ".config" / "ryo" / "presets.toml")
        shutil.copy(root / "config" / "prompts" / "agent.md", self._tmp / ".config" / "ryo" / "prompts" / "agent.md")
        shutil.copy(root / "config" / "prompts" / "chat.md", self._tmp / ".config" / "ryo" / "prompts" / "chat.md")

        (self._tmp / ".freehand").mkdir(parents=True)
        (self._tmp / ".freehand" / "config.json").write_text(
            json.dumps(
                {
                    "active_connection": "mag",
                    "connections": {"mag": {"name": "Magnitude", "config": {"provider": "openai-chat"}}},
                    "hooks": {
                        "pre_bash": [{"command": "/usr/local/bin/my-custom-check"}],
                        "post_turn": ["/usr/local/bin/my-notify"],
                        "on_session_start": ["/usr/local/bin/my-start"],
                    },
                    "compaction": {
                        "enabled": True,
                        "model_overrides": {"openai-chat/Qwen4": {"reserve_tokens": 8192}},
                    },
                    "request_extra": {"seed": 42},
                }
            ),
            encoding="utf-8",
        )

    def tearDown(self) -> None:
        if self._old_home is not None:
            os.environ["HOME"] = self._old_home
        shutil.rmtree(self._tmp, ignore_errors=True)

    def test_parse_context_tokens_validation(self) -> None:
        self.assertEqual(config.parse_context_tokens("64k"), 65536)
        self.assertEqual(config.parse_context_tokens("128k"), 131072)
        self.assertEqual(config.parse_context_tokens("256k"), 262144)
        self.assertEqual(config.parse_context_tokens("1m"), 1048576)
        self.assertIsNone(config.parse_context_tokens("auto"))
        for bad in ("0", "12", "100mb", "-64k", "2m"):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    config.parse_context_tokens(bad)

    def test_corrupt_config_json_never_overwritten(self) -> None:
        """FUN-001: corrupt JSON or non-dict config.json raises error and preserves file untouched."""
        cfg = config.load_config()
        raw_broken = '{"model": "gpt-x", "connections": {"c": {'
        cfg_path = config.freehand_config_file()
        cfg_path.write_text(raw_broken, encoding="utf-8")
        with self.assertRaises(freehand.FreeHandConfigError):
            freehand.sync_preset(cfg, cfg["presets"]["agent"], "Qwen4")
        self.assertEqual(cfg_path.read_text(encoding="utf-8"), raw_broken)

        cfg_path.write_text("[]", encoding="utf-8")
        with self.assertRaises(freehand.FreeHandConfigError):
            freehand.sync_preset(cfg, cfg["presets"]["agent"], "Qwen4")
        self.assertEqual(cfg_path.read_text(encoding="utf-8"), "[]")

    def test_preserves_agents_md_hooks_overrides_and_creates_backup(self) -> None:
        """FUN-002, FUN-003, FUN-004, FUN-010, SEC-001."""
        agents = config.freehand_agents_file()
        agents.write_text("# My personal rules\nAlways sign commits.\n", encoding="utf-8")

        cfg = config.load_config()
        freehand.sync_preset(cfg, cfg["presets"]["agent"], "AtomicChat/Qwen4-35B-A3B-Uncensored-GGUF:AD-IQ3_S")
        # Run twice to verify idempotency (no duplicate hooks or duplicate AGENTS blocks)
        freehand.sync_preset(cfg, cfg["presets"]["agent"], "AtomicChat/Qwen4-35B-A3B-Uncensored-GGUF:AD-IQ3_S")

        fh = freehand.read_config()
        # Backup created
        self.assertTrue(config.freehand_config_file().with_suffix(".json.bak").is_file())
        # Personal AGENTS.md preserved + one-time backup + exactly one ryo block
        agents_txt = agents.read_text(encoding="utf-8")
        self.assertIn("Always sign commits.", agents_txt)
        self.assertEqual(agents_txt.count(freehand.AGENTS_BEGIN), 1)
        self.assertTrue(agents.with_name("AGENTS.md.ryo-backup").is_file())
        # User hooks preserved + no duplicates
        self.assertEqual(fh["hooks"]["post_turn"], ["/usr/local/bin/my-notify"])
        self.assertEqual(fh["hooks"]["on_session_start"], ["/usr/local/bin/my-start"])
        self.assertEqual(len(fh["hooks"]["pre_bash"]), 2)
        self.assertTrue(any("my-custom-check" in str(h) for h in fh["hooks"]["pre_bash"]))
        # compaction.model_overrides preserved
        self.assertEqual(fh["compaction"]["model_overrides"], {"openai-chat/Qwen4": {"reserve_tokens": 8192}})
        # request_extra user keys preserved
        self.assertEqual(fh["request_extra"]["seed"], 42)
        # SEC-001: shell_environment_policy scrubs secrets
        self.assertEqual(fh["shell_environment_policy"], {"ignore_default_excludes": False})

    def test_fast_preset_qwen4_effort_and_compaction_invariant(self) -> None:
        """FUN-007 & FUN-008: threshold + reserve <= context_window and consistent across sync/update."""
        cfg = config.load_config()
        freehand.sync_preset(cfg, cfg["presets"]["fast"], "AtomicChat/Qwen4-35B-A3B-Uncensored-GGUF:AD-IQ3_S")
        fh = freehand.read_config()
        self.assertEqual(fh["reasoning_effort"], "none")
        self.assertEqual(fh["request_extra"]["reasoning_effort"], "off")
        # MAG-400: Magnitude rejects BOTH top-level reasoning_effort + chat_template_kwargs controls
        self.assertNotIn("chat_template_kwargs", fh["request_extra"])
        self.assertEqual(fh["context_window"], 65536)
        self.assertLessEqual(
            fh["compaction"]["threshold_tokens"] + fh["compaction"]["reserve_tokens"],
            fh["context_window"],
        )
        self.assertEqual(fh["compaction"]["threshold_tokens"], 52000)

        # update_context uses the same canonical formula and respects the invariant
        fh2 = freehand.update_context(65536)
        self.assertLessEqual(
            fh2["compaction"]["threshold_tokens"] + fh2["compaction"]["reserve_tokens"],
            65536,
        )

    def test_fallback_hook_command_is_executable_without_pythonpath(self) -> None:
        """FUN-005: when `ryo-guard` is not in PATH, generated hook command still executes cleanly."""
        with mock.patch.object(freehand, "find_bin", return_value=None):
            cmd = freehand._hook_cmd("ryo-guard", "ryo.guard")
        clean_env = {"PATH": os.environ["PATH"], "HOME": str(self._tmp), "RYO_NO_NOTIFY": "1"}
        proc = subprocess.run(
            cmd,
            shell=True,
            input=json.dumps({"event": "pre_bash", "cwd": "/tmp", "command": "ls -la"}),
            text=True,
            capture_output=True,
            env=clean_env,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)

    def test_remove_ryo_integration_cleans_hooks_and_keeps_user_hooks(self) -> None:
        """INS-001: uninstall cleanup removes ryo hooks so FreeHand keeps running commands."""
        cfg = config.load_config()
        agents = config.freehand_agents_file()
        agents.write_text("# User notes\n", encoding="utf-8")
        freehand.sync_preset(cfg, cfg["presets"]["agent"], "Qwen4")
        freehand.remove_ryo_integration()

        fh = freehand.read_config()
        self.assertEqual(fh["hooks"]["post_turn"], ["/usr/local/bin/my-notify"])
        self.assertEqual(len(fh["hooks"]["pre_bash"]), 1)
        self.assertIn("my-custom-check", str(fh["hooks"]["pre_bash"][0]))
        self.assertNotIn("post_bash", fh["hooks"])
        self.assertEqual(agents.read_text(encoding="utf-8").strip(), "# User notes")


class TestChatGPTCoexistence(unittest.TestCase):
    """FreeHand must keep a ChatGPT sign-in connection intact while ryo manages the local model."""

    def setUp(self) -> None:
        self._old_home = os.environ.get("HOME")
        self._tmp = Path(tempfile.mkdtemp())
        os.environ["HOME"] = str(self._tmp)
        root = Path(__file__).resolve().parents[1]
        (self._tmp / ".config" / "ryo" / "prompts").mkdir(parents=True)
        shutil.copy(root / "config" / "presets.toml", self._tmp / ".config" / "ryo" / "presets.toml")
        shutil.copy(root / "config" / "prompts" / "agent.md", self._tmp / ".config" / "ryo" / "prompts" / "agent.md")
        (self._tmp / ".freehand").mkdir(parents=True)
        (self._tmp / ".freehand" / "config.json").write_text(
            json.dumps(
                {
                    "active_connection": "gpt",
                    "connections": {
                        "gpt": {
                            "name": "ChatGPT",
                            "config": {
                                "provider": "openai-responses",
                                "auth": "chatgpt",
                                "model": "gpt-6.1-sol",
                                "api_base": "https://api.openai.com/v1",
                            },
                        }
                    },
                    "provider": "openai-responses",
                    "auth": "chatgpt",
                    "model": "gpt-6.1-sol",
                    "api_base": "https://api.openai.com/v1",
                }
            ),
            encoding="utf-8",
        )

    def tearDown(self) -> None:
        if self._old_home is not None:
            os.environ["HOME"] = self._old_home
        shutil.rmtree(self._tmp, ignore_errors=True)

    def test_sync_preset_never_stomps_chatgpt_connection(self) -> None:
        cfg = config.load_config()
        with redirect_stdout(io.StringIO()):
            freehand.sync_preset(cfg, cfg["presets"]["agent"], "Qwen4-LOCAL-ID")
        fh = freehand.read_config()
        # Flat keys (= active connection snapshot) stay ChatGPT's
        self.assertEqual(fh["provider"], "openai-responses")
        self.assertEqual(fh["model"], "gpt-6.1-sol")
        self.assertEqual(fh["active_connection"], "gpt")
        # The ChatGPT profile itself is untouched
        self.assertEqual(fh["connections"]["gpt"]["config"]["provider"], "openai-responses")
        self.assertEqual(fh["connections"]["gpt"]["config"]["model"], "gpt-6.1-sol")
        # Local settings live in a dedicated ryo profile
        local = next(
            p["config"] for p in fh["connections"].values() if p.get("name", "").startswith("ryo")
        )
        self.assertEqual(local["provider"], "openai-chat")
        self.assertEqual(local["model"], "Qwen4-LOCAL-ID")
        self.assertIn("10100", str(local["api_base"]))
        # Non-connection settings still apply to new sessions
        self.assertIn("compaction", fh)
        self.assertIn("hooks", fh)

    def test_use_connection_switches_default_back_and_forth(self) -> None:
        cfg = config.load_config()
        with redirect_stdout(io.StringIO()):
            freehand.sync_preset(cfg, cfg["presets"]["agent"], "Qwen4-LOCAL-ID")

        ok_flag, name = freehand.use_connection("local")
        self.assertTrue(ok_flag)
        fh = freehand.read_config()
        self.assertEqual(fh["provider"], "openai-chat")
        self.assertEqual(fh["model"], "Qwen4-LOCAL-ID")

        ok_flag2, name2 = freehand.use_connection("chatgpt")
        self.assertTrue(ok_flag2)
        fh2 = freehand.read_config()
        self.assertEqual(fh2["provider"], "openai-responses")
        self.assertEqual(fh2["model"], "gpt-6.1-sol")
        self.assertEqual(fh2["active_connection"], "gpt")

    def test_list_connections(self) -> None:
        cfg = config.load_config()
        with redirect_stdout(io.StringIO()):
            freehand.sync_preset(cfg, cfg["presets"]["agent"], "Qwen4-LOCAL-ID")
        conns = freehand.list_connections()
        names = {c["name"] for c in conns}
        self.assertIn("ChatGPT", names)
        self.assertTrue(any(c["active"] for c in conns))


if __name__ == "__main__":
    unittest.main()
