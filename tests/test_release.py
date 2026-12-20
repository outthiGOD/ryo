import io
import json
import os
import subprocess
import tempfile
import unittest
from contextlib import redirect_stdout, redirect_stderr
from pathlib import Path
from unittest.mock import patch

from ryo import __version__, cli, config, guard, maintenance, panel, updater


class ReleaseTests(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.dict(os.environ, HOME=str(self.home), RYO_NO_NOTIFY="1"))
        config.config_dir().mkdir(parents=True)
        config.presets_file().write_text("[general]\n")
        self.out = self.enterContext(redirect_stdout(io.StringIO()))
        self.enterContext(redirect_stderr(io.StringIO()))

    def test_backup_restore_and_integrity(self):
        config.freehand_dir().mkdir()
        config.freehand_config_file().write_text("{}")
        stamp = maintenance.snapshot()
        config.presets_file().write_text("broken")
        self.assertEqual(cli.main(["backup", "restore", stamp]), 1)
        self.assertEqual(cli.main(["backup", "restore", stamp, "--yes"]), 0)
        self.assertEqual(config.presets_file().read_text(), "[general]\n")
        self.assertEqual(config.freehand_config_file().stat().st_mode & 0o777, 0o600)
        (maintenance.snapshots() / stamp / "freehand.json").write_text("changed")
        config.presets_file().write_text("keep")
        self.assertEqual(cli.main(["backup", "restore", stamp, "--yes"]), 1)
        self.assertEqual(config.presets_file().read_text(), "keep")
        self.assertEqual(cli.main(["backup", "restore", "../x", "--yes"]), 1)

    def test_multi_part(self):
        for i in [1, 2]:
            (self.home / f"model-{i:05}-of-00002.gguf").write_bytes(b"GGUF" + bytes(20))
            self.assertEqual(bool(maintenance.verify_models(self.home)), i == 1)
        (self.home / "other.gguf").write_bytes(b"short")
        self.assertTrue(maintenance.verify_models(self.home))

    def test_huggingface(self):
        with patch("urllib.request.urlopen") as api:
            api.return_value.__enter__.return_value.read.return_value = b'[{"id":"test/model"}]'
            self.assertEqual(cli.main(["models", "search", "a & b"]), 0)
            self.assertIn("search=a+%26+b", api.call_args.args[0])
            self.assertIn("test/model", self.out.getvalue())

    def test_dashboard_offline(self):
        with patch.object(cli, "collect_status", return_value=dict(
                version=__version__, preset="agent", gpu=None, security_level="medium",
                services={}, loaded_model=None)):
            self.assertEqual(cli.main(["dashboard", "--once"]), 0)
        self.assertIn("GPU недоступен", self.out.getvalue())
        self.assertIn("нет данных", panel.meter("RAM", None, 2, "GB"))

    def test_settings_and_modes(self):
        self.assertEqual(cli.main(["settings", "security", "high"]), 0)
        self.assertEqual(config.security_level(), "high")
        with patch.object(cli, "cmd_preset", return_value=0) as preset:
            self.assertEqual(cli.main(["mode", "coding"]), 0)
            self.assertEqual(preset.call_args.args[1], ["agent"])

    def test_approval_and_veto(self):
        cases = [("sudo pacman -S vlc", 1, 1), ("rm tmp", 0, 0),
                 ("sudo mkfs.ext4 /dev/sda", 0, 1), ("sudo true", 124, 1)]
        for cmd, code, expected in cases:
            with patch("sys.stdin", io.StringIO(json.dumps({"command": cmd}))), patch.object(
                    guard, "run_cmd", return_value=subprocess.CompletedProcess([], code)) as dialog:
                self.assertEqual(guard.main([]), expected)
                self.assertEqual(dialog.called, "mkfs" not in cmd)

    def test_update_failure(self):
        with patch.object(cli.magnitude, "mag_bin", return_value="mag"), patch.object(
                cli, "run_cmd", return_value=subprocess.CompletedProcess([], 42)) as run:
            self.assertEqual(cli.main(["update"]), 42)
            run.assert_called_once()
        self.assertTrue(list(maintenance.snapshots().glob("*/manifest.json")))
        self.assertIn("update exit=42", (config.state_dir() / "operations.log").read_text())

    def test_recover_failed_install(self):
        base = self.home / ".local/share"
        for name, v in [("ryo", __version__), ("ryo.previous", "1.4.0")]:
            folder = base / name
            folder.mkdir(parents=True)
            (folder / "pyproject.toml").write_text(f'[project]\nname="ryo"\nversion="{v}"')
        with patch("shutil.which", return_value="/bin/uv"), patch.object(
                updater, "install", side_effect=[False, True]) as install:
            self.assertEqual(cli.main(["update", "rollback"]), 1)
            self.assertEqual(install.call_count, 2)
        self.assertEqual(updater.version(base / "ryo"), __version__)
        self.assertEqual(updater.version(base / "ryo.previous"), "1.4.0")

    def test_deep_checks(self):
        checks = {}
        maintenance.deep_checks({"presets": {"bad": {"temperature": 42}}},
                                lambda key, passed, detail: checks.update({key: passed}))
        self.assertFalse(checks["preset/bad"])
