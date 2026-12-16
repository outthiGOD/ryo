"""Unit tests for ryo.freehand synchronization, Qwen4 effort mapping, and context window updates."""
from __future__ import annotations

import json
import os
import shutil
import tempfile
import unittest
from pathlib import Path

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
                }
            ),
            encoding="utf-8",
        )

    def tearDown(self) -> None:
        if self._old_home is not None:
            os.environ["HOME"] = self._old_home
        shutil.rmtree(self._tmp, ignore_errors=True)

    def test_parse_context_tokens(self) -> None:
        self.assertEqual(config.parse_context_tokens("64k"), 65536)
        self.assertEqual(config.parse_context_tokens("128k"), 131072)
        self.assertEqual(config.parse_context_tokens("256k"), 262144)
        self.assertEqual(config.parse_context_tokens("1m"), 1048576)
        self.assertIsNone(config.parse_context_tokens("auto"))

    def test_fast_preset_qwen4_effort_off(self) -> None:
        cfg = config.load_config()
        freehand.sync_preset(cfg, cfg["presets"]["fast"], "AtomicChat/Qwen4-35B-A3B-Uncensored-GGUF:AD-IQ3_S")
        fh = freehand.read_config()
        self.assertEqual(fh["reasoning_effort"], "none")
        self.assertEqual(fh["request_extra"]["reasoning_effort"], "off")
        self.assertEqual(
            fh["request_extra"]["chat_template_kwargs"],
            {"enable_thinking": False, "reasoning_effort": "off"},
        )
        self.assertEqual(fh["context_window"], 65536)
        self.assertEqual(fh["connections"]["mag"]["config"]["context_window"], 65536)
        self.assertEqual(fh["connections"]["mag"]["config"]["reasoning_effort"], "none")

    def test_agent_preset_and_context_update(self) -> None:
        cfg = config.load_config()
        freehand.sync_preset(cfg, cfg["presets"]["agent"], "AtomicChat/Qwen4-35B-A3B-Uncensored-GGUF:AD-IQ3_S")
        fh = freehand.read_config()
        self.assertEqual(fh["reasoning_effort"], "high")
        self.assertEqual(fh["context_window"], 131072)
        self.assertIn("agent", config.freehand_agents_file().read_text(encoding="utf-8"))

        freehand.update_context(262144)
        fh2 = freehand.read_config()
        self.assertEqual(fh2["context_window"], 262144)
        self.assertEqual(fh2["compaction"]["threshold_tokens"], int(262144 * 0.80))
        self.assertEqual(fh2["connections"]["mag"]["config"]["context_window"], 262144)


if __name__ == "__main__":
    unittest.main()
