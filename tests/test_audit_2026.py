"""Reproductions from the December audit; mock services and use only synthetic data."""
import io
import json
import os
import subprocess
import tempfile
import unittest
from contextlib import redirect_stdout, redirect_stderr
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from ryo import basalt, cli, config, engine, freehand, magnitude, maintenance, notify, systemd


class Clock:
    def __init__(self):
        self.value = 0.0

    def now(self):
        return self.value

    def sleep(self, seconds):
        self.value += seconds

    def api(self):
        return SimpleNamespace(time=self.now, monotonic=self.now, sleep=self.sleep)


class AuditRegressions(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.dict(os.environ, HOME=str(self.home), RYO_NO_NOTIFY="1"))
        self.cfg = {"general": {}, "presets": {}}
        config.config_dir().mkdir(parents=True)
        config.presets_file().write_text("[general]\n")
        self.out = self.enterContext(redirect_stdout(io.StringIO()))
        self.err = self.enterContext(redirect_stderr(io.StringIO()))

    def test_linger_warning_does_not_execute_sudo(self):
        script = (Path(__file__).resolve().parents[1] / "install.sh").read_text()
        line = next(s for s in script.splitlines() if s.strip().startswith('loginctl enable-linger "$(whoami)"'))
        stubs = '''loginctl() { return 1; }
whoami() { printf 'fixture'; }
sudo() { printf 'UNEXPECTED_SUDO\\n' >&2; }
warn() { printf '%s\\n' "$*"; }
'''
        p = subprocess.run(["bash", "-c", stubs + line], text=True, capture_output=True, check=True)
        self.assertNotIn("UNEXPECTED_SUDO", p.stderr)
        self.assertIn("sudo loginctl enable-linger fixture", p.stdout)

    def test_installer_does_not_count_a_tcp_listener_as_ready(self):
        script = (Path(__file__).resolve().parents[1] / "install.sh").read_text()
        block = script.split("  MAG_READY=0", 1)[1].split("  if (( MAG_READY == 0 ));", 1)[0]
        stubs = """seq() { printf '1'; }
sleep() { :; }
python3() { [[ $* == *'socket.create_connection'* ]]; }
"""
        p = subprocess.run(["bash", "-c", stubs + "MAG_READY=0" + block + '\nprintf "%s" "$MAG_READY"'], capture_output=True, text=True, check=True)
        self.assertEqual(p.stdout, "0")

    def test_installer_version_banner_with_apostrophe_in_path(self):
        script = (Path(__file__).resolve().parents[1] / "install.sh").read_text()
        line = next(s for s in script.splitlines() if s.startswith('printf "\\n${BOLD}${GREEN}Установка ryo v%s'))
        folder = self.home / "owner's repository"
        folder.mkdir()
        (folder / "pyproject.toml").write_text('[project]\nversion="9.8.7"\n')
        p = subprocess.run(["bash", "-c", line], capture_output=True, text=True, check=True,
                           env={**os.environ, "SCRIPT_DIR": str(folder), "BOLD": "", "GREEN": "", "OFF": ""})
        self.assertIn("v9.8.7", p.stdout)

    def test_open_port_without_successful_http_is_not_ready(self):
        clock = Clock()
        with patch.object(systemd, "time", clock.api()), patch.object(systemd, "http_ready", return_value=False), patch.object(systemd, "port_open", return_value=True):
            self.assertFalse(systemd.wait_for_http(["http://127.0.0.1:10100/health"], "127.0.0.1", 10100, timeout_s=3))
            self.assertFalse(magnitude.is_reachable(self.cfg))

    def test_http_success_is_ready(self):
        clock = Clock()
        with patch.object(systemd, "time", clock.api()), patch.object(systemd, "http_ready", side_effect=[False, True]):
            self.assertTrue(systemd.wait_for_http(["http://local/health", "http://local/models"], "local", 10100, timeout_s=3))

    def test_status_json_does_not_expose_auth_url(self):
        config.state_dir().mkdir(parents=True, exist_ok=True)
        config.freehand_url_file().write_text("http://127.0.0.1:8123/private-path?token=SYNTHETIC_SECRET#fragment")
        with patch.object(magnitude, "query_nvidia", return_value=None), patch.object(systemd, "is_active", return_value=False), patch.object(magnitude, "is_reachable", return_value=False):
            self.assertEqual(cli.cmd_status(self.cfg, ["--json"]), 0)
        result = self.out.getvalue()
        self.assertNotIn("SYNTHETIC_SECRET", result)
        self.assertNotIn("private-path", result)
        self.assertEqual(json.loads(result)["freehand_url"], "http://127.0.0.1:8123/")

    def test_deep_doctor_skips_magnitude_models_for_other_engines(self):
        for mode in ("off", "basalt"):
            with self.subTest(mode=mode):
                config.engine_off_marker().unlink(missing_ok=True)
                basalt.marker().unlink(missing_ok=True)
                (config.engine_off_marker() if mode == "off" else basalt.marker()).touch()
                values = {}
                with patch.object(magnitude, "magnitude_models_dir", return_value=self.home/"missing") as models:
                    maintenance.deep_checks(self.cfg, lambda name, status, detail: values.update({name:status}))
                self.assertIsNone(values["models_dir"])
                models.assert_not_called()

    def test_doctor_basalt_does_not_require_magnitude_cli(self):
        basalt.marker().touch()
        hw = {"capability": "12.0", "driver": 580}
        binary = self.home / "basalt"
        binary.touch()
        with patch.object(cli, "find_bin", side_effect=lambda name: "/bin/freehand" if name == "freehand" else None), patch.object(magnitude, "query_nvidia", return_value={"name":"fixture", "vram_total_mib":12288}), patch.object(basalt, "hardware", return_value=hw), patch.object(basalt, "binary", return_value=binary), patch.object(basalt, "check_pack"), patch.object(basalt, "pack_path", return_value=self.home/"pack"), patch.object(systemd, "linger_enabled", return_value=None), patch.object(cli, "run_cmd", return_value=subprocess.CompletedProcess([],1,"","")), patch.object(cli, "system_resources", return_value={"disk_free_gb":None,"ram_total_gb":None,"ram_avail_gb":None}):
            cli.cmd_doctor(self.cfg, None, ["--json"])
        checks = {x["check"]: x for x in json.loads(self.out.getvalue())["checks"]}
        self.assertIsNone(checks["magnitude_cli"]["ok"])

    def test_freehand_cannot_return_old_journal_url_as_ready(self):
        clock = Clock()
        synthetic = subprocess.CompletedProcess([], 0, "old http://127.0.0.1:8123/?token=STALE_TOKEN\\n", "")
        with patch("ryo.addons.ensure_defaults"), patch.object(freehand, "time", clock.api()), patch.object(systemd, "is_active", return_value=True), patch.object(systemd, "port_open", return_value=True), patch.object(freehand, "run_cmd", return_value=synthetic, create=True) as journal:
            with self.assertRaises(ValueError):
                freehand.ensure_web_running(self.cfg)
            journal.assert_not_called()

    def test_freehand_accepts_current_local_url_and_rejects_nonlocal(self):
        clock = Clock()
        config.state_dir().mkdir(parents=True, exist_ok=True)
        local = "http://127.0.0.1:8123/?token=SYNTHETIC_TOKEN"
        with patch("ryo.addons.ensure_defaults"), patch.object(freehand, "time", clock.api()), patch.object(systemd, "is_active", return_value=True), patch.object(systemd, "port_open", return_value=True):
            config.freehand_url_file().write_text(local)
            self.assertEqual(freehand.ensure_web_running(self.cfg), local)
            for invalid in ("http://example.invalid:8123/?token=x", "http://127.0.0.1:9999/?token=x"):
                config.freehand_url_file().write_text(invalid)
                with self.assertRaises(ValueError):
                    freehand.ensure_web_running(self.cfg)

    def test_failed_component_update_stops_without_restart_or_success(self):
        failure = subprocess.CompletedProcess([], 3, "", "failed")
        with patch.object(cli, "find_bin", return_value="/bin/freehand"), patch.object(magnitude, "mag_bin", return_value="/bin/magnitude"), patch.object(maintenance, "snapshot", return_value="fixture"), patch.object(cli, "run_cmd", return_value=failure) as run, patch.object(systemd, "restart") as restart:
            self.assertEqual(cli.cmd_update(self.cfg, []), 3)
            run.assert_called_once()
            restart.assert_not_called()
            self.assertNotIn("Обновление завершено.", self.out.getvalue())

    def test_comfy_does_not_report_ready_on_port_alone(self):
        comfy = self.home / "comfyui"
        comfy.mkdir()
        (comfy / "main.py").touch()
        cfg = {"general": {"comfyui_dir": str(comfy)}, "presets": {}}
        with patch.object(engine, "unload"), patch.object(cli.time, "sleep"), patch.object(systemd, "is_active", return_value=True), patch.object(systemd, "wait_for_port", return_value=True), patch.object(systemd, "wait_for_http", return_value=False), patch.object(notify, "send") as notice:
            self.assertEqual(cli.cmd_comfy(cfg, ["--no-open"]), 1)
            notice.assert_not_called()
