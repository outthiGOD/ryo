"""Unit tests for ryo.cli (REL-001..004, FUN-016..019, UX-001..002, Waybar JSON)."""
from __future__ import annotations

import io
import json
import os
import shutil
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

from ryo import __version__, audit, cli, config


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
        self.assertIn("comp@", out)

    def test_waybar_json_and_missing_systemctl_no_traceback(self) -> None:
        """REL-001 & REL-002: missing systemctl & partial GPU telemetry still emit valid Waybar JSON."""
        fake_status = {
            "version": __version__,
            "preset": "agent",
            "active_model": "AtomicChat/Qwen4-35B-A3B-Uncensored-GGUF:AD-IQ3_S",
            "loaded_model": "AtomicChat/Qwen4-35B-A3B-Uncensored-GGUF:AD-IQ3_S",
            "available_models": ["AtomicChat/Qwen4-35B-A3B-Uncensored-GGUF:AD-IQ3_S"],
            "gpu": {
                "name": "NVIDIA GeForce RTX 5070",
                "vram_used_mib": 9216,
                "vram_total_mib": None,
                "vram_free_gb": None,
                "temp_c": None,
                "util_pct": 12,
                "power_w": None,
            },
            "magnitude_endpoint": "127.0.0.1:10100",
            "services": {"magnitude": True, "freehand": True, "comfyui": False},
            "freehand_url": "http://127.0.0.1:8123/?token=abc",
            "comfyui_url": None,
            "comfyui_port": 8188,
        }
        buf = io.StringIO()
        with mock.patch.object(cli, "collect_status", return_value=fake_status):
            with redirect_stdout(buf):
                rc = cli.main(["status", "--waybar"])
        self.assertEqual(rc, 0)
        parsed = json.loads(buf.getvalue())
        self.assertEqual(parsed["class"], "llm")
        self.assertIn("9.0G", parsed["text"])

        # Real call with empty PATH -> zero FileNotFoundError traceback
        buf2 = io.StringIO()
        with mock.patch.dict(os.environ, {"PATH": "/nonexistent"}):
            with redirect_stdout(buf2):
                rc2 = cli.main(["status", "--waybar"])
        self.assertEqual(rc2, 0)
        parsed2 = json.loads(buf2.getvalue())
        self.assertIn("text", parsed2)

    def test_doctor_works_on_empty_home_without_presets(self) -> None:
        """REL-003: ryo doctor --json works even when presets.toml is absent."""
        config.presets_file().unlink()
        buf = io.StringIO()
        with redirect_stdout(buf):
            rc = cli.main(["doctor", "--json"])
        self.assertEqual(rc, 1)
        data = json.loads(buf.getvalue())
        names = {c["check"]: c["ok"] for c in data["checks"]}
        self.assertFalse(names["presets_file"])
        self.assertTrue(names["pre_bash_guard"])

    def test_set_temp_validation_and_offline_operation(self) -> None:
        """FUN-016 & FUN-017: invalid temp rejected without traceback; valid temp works offline."""
        err_buf = io.StringIO()
        with redirect_stderr(err_buf):
            rc_abc = cli.main(["set", "temp", "abc"])
            rc_hi = cli.main(["set", "temp", "9999"])
        self.assertEqual(rc_abc, 1)
        self.assertEqual(rc_hi, 1)

        out_buf = io.StringIO()
        with redirect_stdout(out_buf):
            rc_ok = cli.main(["set", "temp", "0.6"])
        self.assertEqual(rc_ok, 0)
        fh = json.loads(config.freehand_config_file().read_text(encoding="utf-8"))
        self.assertEqual(fh["request_extra"]["temperature"], 0.6)

    def test_set_uses_supplied_endpoint_without_reloading_presets(self) -> None:
        base = "http://127.0.0.1:11434/inference/v1"
        cfg = {"general": {"magnitude_url": base}}
        for key, value in (("temp", "0.6"), ("effort", "high")):
            with self.subTest(key=key), redirect_stdout(io.StringIO()), mock.patch.object(
                cli, "load_config_safe", wraps=config.load_config_safe
            ) as reload_config:
                self.assertEqual(cli.cmd_set(cfg, [key, value]), 0)
                fh = json.loads(config.freehand_config_file().read_text())
                self.assertEqual(fh["api_base"], base)
                reload_config.assert_not_called()

    def test_audit_limit_zero_and_missing_exit_code(self) -> None:
        """FUN-018 & FUN-019: -n 0 rejected; missing exit_code does not print ERR None."""
        config.state_dir().mkdir(parents=True, exist_ok=True)
        config.audit_log_file().write_text(
            json.dumps({"ts": "2026-12-16T10:00:00+00:00", "event": "post_bash", "command": "ls"}) + "\n",
            encoding="utf-8",
        )
        err_buf = io.StringIO()
        with redirect_stderr(err_buf):
            rc_zero = cli.main(["audit", "-n", "0"])
        self.assertEqual(rc_zero, 1)
        self.assertEqual(audit.read_entries(limit=0), [])

        out_buf = io.StringIO()
        with redirect_stdout(out_buf):
            rc_ok = cli.main(["audit", "-n", "5"])
        self.assertEqual(rc_ok, 0)
        self.assertNotIn("ERR None", out_buf.getvalue())

    def test_menu_dmenu_without_launcher_or_tty_returns_error(self) -> None:
        """UX-001: ryo menu --dmenu with no GUI launcher and no TTY exits 1 with clear error."""
        err_buf = io.StringIO()
        with mock.patch.object(cli.shutil, "which", return_value=None):
            with mock.patch.object(cli.sys.stdin, "isatty", return_value=False):
                with mock.patch.dict(os.environ, {"RYO_NO_NOTIFY": "1"}):
                    with redirect_stderr(err_buf):
                        rc = cli.main(["menu", "--dmenu"])
        self.assertEqual(rc, 1)
        self.assertIn("GUI-лаунчер", err_buf.getvalue())


if __name__ == "__main__":
    unittest.main()
