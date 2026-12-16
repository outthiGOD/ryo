"""Unit tests for ryo.cli (version, presets, waybar JSON, audit formatting)."""
from __future__ import annotations

import io
import json
import os
import shutil
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

from ryo import __version__, cli


class TestCLI(unittest.TestCase):
    def setUp(self) -> None:
        self._old_home = os.environ.get("HOME")
        self._tmp = Path(tempfile.mkdtemp())
        os.environ["HOME"] = str(self._tmp)
        root = Path(__file__).resolve().parents[1]
        (self._tmp / ".config" / "ryo" / "prompts").mkdir(parents=True)
        shutil.copy(root / "config" / "presets.toml", self._tmp / ".config" / "ryo" / "presets.toml")

    def tearDown(self) -> None:
        if self._old_home is not None:
            os.environ["HOME"] = self._old_home
        shutil.rmtree(self._tmp, ignore_errors=True)

    def test_version_flag(self) -> None:
        buf = io.StringIO()
        with redirect_stdout(buf):
            rc = cli.main(["--version"])
        self.assertEqual(rc, 0)
        self.assertIn(__version__, buf.getvalue())

    def test_preset_list(self) -> None:
        buf = io.StringIO()
        with redirect_stdout(buf):
            rc = cli.main(["preset", "list"])
        self.assertEqual(rc, 0)
        out = buf.getvalue()
        for name in ("agent", "deep", "chat", "fast"):
            self.assertIn(name, out)

    def test_waybar_json_output(self) -> None:
        fake_status = {
            "version": __version__,
            "preset": "agent",
            "active_model": "AtomicChat/Qwen4-35B-A3B-Uncensored-GGUF:AD-IQ3_S",
            "loaded_model": "AtomicChat/Qwen4-35B-A3B-Uncensored-GGUF:AD-IQ3_S",
            "available_models": ["AtomicChat/Qwen4-35B-A3B-Uncensored-GGUF:AD-IQ3_S"],
            "gpu": {
                "name": "NVIDIA GeForce RTX 5070",
                "vram_used_mib": 9216,
                "vram_total_mib": 12288,
                "vram_free_gb": 3.0,
                "temp_c": 54,
                "util_pct": 12,
                "power_w": "45.0",
            },
            "services": {"magnitude": True, "freehand": True, "comfyui": False},
            "freehand_url": "http://127.0.0.1:8123/?token=abc",
            "comfyui_url": None,
        }
        buf = io.StringIO()
        with mock.patch.object(cli, "collect_status", return_value=fake_status):
            with redirect_stdout(buf):
                rc = cli.main(["status", "--waybar"])
        self.assertEqual(rc, 0)
        parsed = json.loads(buf.getvalue())
        self.assertEqual(parsed["class"], "llm")
        self.assertIn("9.0G", parsed["text"])
        self.assertIn("RTX 5070", parsed["tooltip"])


if __name__ == "__main__":
    unittest.main()
