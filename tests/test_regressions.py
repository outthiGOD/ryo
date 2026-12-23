"""Regression cases for CLI, service and file boundaries. All writes stay in a private home."""
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from ryo import basalt, cli, config, engine, freehand, magnitude, systemd


class Regressions(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.dict(os.environ, HOME=str(self.home), RYO_NO_NOTIFY="1"))
        self.out = self.enterContext(redirect_stdout(io.StringIO()))
        self.err = self.enterContext(redirect_stderr(io.StringIO()))
        config.config_dir().mkdir(parents=True)
        config.presets_file().write_text("[general]\n")

    def test_idle_keeps_invalid_magnitude_config(self):
        path = config.magnitude_config_file()
        path.parent.mkdir()
        with patch.object(systemd, "is_active", return_value=False):
            for original in ('{"modelsDirectory":', '["existing"]'):
                with self.subTest(original=original):
                    path.write_text(original)
                    rc = cli.main(["set", "idle", "5"])
                    self.assertEqual(path.read_text(), original)
                    self.assertEqual(rc, 1)
            path.write_text('{"keep": 1}')
            self.assertEqual(cli.main(["set", "idle", "5"]), 0)
            self.assertEqual(json.loads(path.read_text()), {"keep": 1, "modelIdleTimeoutMinutes": 5})

    def test_installer_keeps_invalid_magnitude_config(self):
        script = (Path(__file__).resolve().parents[1] / "install.sh").read_text()
        block = script.split('mkdir -p "$HOME/.magnitude"', 1)[1].split("\nPY\n", 1)[0]
        path = config.magnitude_config_file()
        path.parent.mkdir()
        path.write_text('{"keep":')
        result = subprocess.run(["bash", "-c", block + "\nPY\n"], capture_output=True)
        self.assertEqual(path.read_text(), '{"keep":')
        self.assertNotEqual(result.returncode, 0)

    def test_ambiguous_removal_never_picks_first_model(self):
        inv = [{"id": name, "loaded": False} for name in ("qwen-7b", "qwen-14b")]
        with patch.object(magnitude, "ensure_running"), patch.object(magnitude, "mag_bin", return_value="mag"), \
                patch.object(magnitude, "models_inventory", return_value=inv), \
                patch.object(cli, "run_cmd", return_value=subprocess.CompletedProcess([], 0)) as run:
            self.assertEqual(cli.main(["models", "rm", "qwen", "--yes"]), 1)
            run.assert_not_called()
            self.assertEqual(cli.main(["models", "rm", "14b", "--yes"]), 0)
            run.assert_called_once_with(["mag", "models", "rm", "qwen-14b"])

    def test_private_writes_do_not_follow_old_staging_links(self):
        from ryo import wrapper
        for path, save in [
            (config.freehand_config_file(), lambda: freehand.write_config({"new": 1})),
            (config.state_file(), lambda: config.save_state({"new": 1})),
            (config.magnitude_config_file(), lambda: magnitude.set_idle_timeout(5)),
            (config.freehand_url_file(), lambda: wrapper.save_url("test-url")),
        ]:
            with self.subTest(path=path):
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text("{}")
                other = path.parent / (path.name + ".other")
                other.write_text("untouched")
                path.with_suffix(".tmp").symlink_to(other)
                if path == config.freehand_config_file():
                    path.with_suffix(".json.bak").symlink_to(other)
                save()
                self.assertEqual(other.read_text(), "untouched")
                self.assertFalse(path.is_symlink())
                self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        self.assertEqual(config.freehand_config_file().with_suffix(".json.bak").read_text(), "{}")

    def test_audit_writers_ignore_symlinks(self):
        from ryo import audit, guard
        config.state_dir().mkdir(parents=True)
        other = self.home / "other"
        other.write_text("unchanged")
        config.audit_log_file().symlink_to(other)
        with patch("sys.stdin", io.StringIO('{"command":"pwd"}')):
            audit.main()
        guard._append_audit_secure({"event": "test"})
        self.assertEqual(other.read_text(), "unchanged")

    def test_guard_protects_security_setting_alias(self):
        from ryo import guard
        for level in ("low", "medium"):
            config.set_security_level(level)
            self.assertIsNotNone(guard.check_command("ryo settings security low"))
            self.assertIsNone(guard.check_command("ryo fh security"))

    def test_guard_checks_redirection_before_tracking_cd(self):
        from ryo import guard
        self.assertIsNotNone(guard.check_command("cd /tmp > /etc/passwd"))
        self.assertIsNone(guard.check_command("cd /tmp && pwd"))

    def test_unclosed_substitution_does_not_hang_guard(self):
        # A separate interpreter keeps this test bounded even if backtracking returns.
        result = subprocess.run(
            [sys.executable, "-m", "ryo.guard", "--test", "echo $(printf " + "x" * 40],
            capture_output=True, timeout=2,
        )
        self.assertIn(result.returncode, (0, 1))
        self.assertNotIn(b"Traceback", result.stderr)
        from ryo import guard
        self.assertEqual(guard._extract_subshell_payloads("echo $(echo $(pwd))"), ["echo $(pwd)"])

    def test_bad_connection_data_is_not_overwritten(self):
        path = config.freehand_config_file()
        path.parent.mkdir()
        for data in ({"connections": [{"name": "work"}]},
                     {"connections": {}, "active_connection": ["work"]},
                     {"connections": {"work": None}, "active_connection": "work"},
                     {"connections": {"work": {"config": []}}}):
            with self.subTest(data=data):
                path.write_text(json.dumps(data))
                self.assertEqual(cli.main(["set", "temp", "0.5"]), 1)
                self.assertEqual(json.loads(path.read_text()), data)

    def test_flat_external_connection_survives_local_sync(self):
        original = {"provider": "openai-responses", "auth": "chatgpt", "model": "external"}
        freehand.write_config(original)
        freehand.sync_preset(config.load_config(), {}, "local")
        saved = freehand.read_config()
        self.assertEqual({key: saved[key] for key in original}, original)
        self.assertEqual(saved["connections"]["ryo-magnitude"]["config"]["model"], "local")

    def test_exact_connection_id_beats_an_earlier_substring(self):
        freehand.write_config({"connections": {
            "work-test": {"config": {"model": "test"}},
            "work": {"config": {"model": "intended"}},
        }})
        self.assertTrue(freehand.use_connection("work")[0])
        self.assertEqual(freehand.read_config()["model"], "intended")

    def test_incomplete_agents_block_survives_repeated_sync_and_cleanup(self):
        path = config.freehand_agents_file()
        path.parent.mkdir()
        original = freehand.AGENTS_BEGIN + "\nUser notes\n"
        path.write_text(original)
        for _ in range(2):
            freehand._sync_agents_md("preset")
        self.assertIn("User notes", path.read_text())
        ambiguous = original + freehand.AGENTS_BEGIN + "\npreset\n" + freehand.AGENTS_END
        path.write_text(ambiguous)
        freehand.remove_ryo_integration()
        self.assertEqual(path.read_text(), ambiguous)
        self.run_uninstall_config()
        self.assertEqual(path.read_text(), ambiguous)

    def run_uninstall_config(self):
        script = (Path(__file__).resolve().parents[1] / "uninstall.sh").read_text()
        block = script.split("python3 - <<'PY'\n", 1)[1].split("\nPY\n", 1)[0]
        subprocess.run([sys.executable, "-c", block], check=True, capture_output=True)

    def test_uninstall_preserves_private_config_and_ignores_staging_link(self):
        path = config.freehand_config_file()
        path.parent.mkdir()
        path.write_text('{"hooks":{"pre_bash":"ryo-guard"},"keep":true}')
        other = self.home / "other"
        other.write_text("unchanged")
        path.with_suffix(".tmp").symlink_to(other)
        self.run_uninstall_config()
        self.assertEqual(other.read_text(), "unchanged")
        self.assertEqual(json.loads(path.read_text()), {"keep": True})
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)

    def test_tui_child_does_not_import_from_working_directory(self):
        from ryo import menu, tui
        with patch.object(tui.subprocess, "Popen", side_effect=OSError) as child:
            with self.assertRaises(OSError):
                tui.run_command(None, menu.Item("Version", "", ("--version",)))
        other = self.home / "ryo"
        other.mkdir()
        (other / "__init__.py").touch()
        env = child.call_args.kwargs["env"]
        env.pop("PYTHONSAFEPATH", None)
        env["PYTHONPATH"] = str(Path(__file__).resolve().parents[1] / "src")
        result = subprocess.run(child.call_args.args[0], cwd=self.home, env=env, text=True, capture_output=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(result.stdout.startswith("ryo "))

    def test_nvml_failure_is_not_reported_as_unsupported_gpu(self):
        basalt.binary().parent.mkdir(parents=True)
        basalt.binary().touch()
        failure = subprocess.CompletedProcess([], 1, "", "NVML did not load")
        with patch.object(systemd, "is_active", return_value=False), \
                patch.object(config, "run_cmd", return_value=failure), patch.object(basalt, "download") as fetch:
            self.assertEqual(cli.main(["engine", "pull", "basalt"]), 1)
            self.assertIn("NVML", self.err.getvalue())
            self.assertNotIn("sm_120", self.err.getvalue())
            with patch.object(basalt, "check_pack"), self.assertRaisesRegex(ValueError, "NVML"):
                basalt.preflight()
            fetch.assert_not_called()

    def test_smallest_context_fits_compaction_budget(self):
        size = config.parse_context_tokens("4k")
        freehand.update_context(size)
        comp = freehand.read_config()["compaction"]
        self.assertLessEqual(comp["threshold_tokens"] + comp["reserve_tokens"], size)
        self.assertLessEqual(comp["keep_recent_tokens"], comp["threshold_tokens"])

    def test_failed_load_keeps_previous_model_and_profile(self):
        config.presets_file().write_text("[presets.agent]\ncontext='8k'\n")
        config.save_state({"active_model": "old"})
        with patch.object(systemd, "is_active", return_value=False), patch.object(magnitude, "ensure_running"), \
                patch.object(magnitude, "mag_bin", return_value="mag"), \
                patch.object(magnitude, "resolve_model_id", return_value="new"), \
                patch.object(cli, "run_cmd", return_value=subprocess.CompletedProcess([], 0)), \
                patch.object(cli, "magnitude_load_model", return_value="load failed"), \
                patch.object(cli.notify, "send") as notify:
            for args in (["start", "new"], ["preset", "agent"]):
                with self.subTest(args=args):
                    self.assertEqual(cli.main(args), 1)
                    self.assertEqual(config.load_state(), {"active_model": "old"})
                    self.assertEqual(freehand.read_config(), {})
                    notify.assert_not_called()

    def test_stop_service_failure_aborts_model_start(self):
        failure = subprocess.CompletedProcess([], 1, "", "busy")
        with patch.object(systemd, "is_active", return_value=True), patch.object(systemd, "available", return_value=True), \
                patch.object(systemd, "run_cmd", return_value=failure), patch.object(cli.time, "sleep"), \
                patch.object(magnitude, "ensure_running") as start, patch.object(magnitude, "api_models", return_value=[]):
            self.assertEqual(cli.main(["start", "local-model"]), 1)
            start.assert_not_called()
            self.assertIn("busy", self.err.getvalue())

    def test_failed_unload_aborts_comfy(self):
        folder = self.home / ".local/share/comfyui"
        folder.mkdir(parents=True)
        (folder / "main.py").touch()
        failure = subprocess.CompletedProcess([], 1, "", "stop failed")
        with patch.object(magnitude, "is_reachable", return_value=True), \
                patch.object(magnitude, "find_bin", return_value="mag"), patch.object(magnitude, "run_cmd", return_value=failure), \
                patch.object(cli.time, "sleep"), patch.object(systemd, "is_active", return_value=False), \
                patch.object(systemd, "start") as start, patch.object(systemd, "wait_for_port", return_value=True):
            self.assertEqual(cli.main(["comfy", "--no-open"]), 1)
            start.assert_not_called()
            self.assertIn("stop failed", self.err.getvalue())

    def test_failed_magnitude_setting_prevents_loading_and_saving(self):
        config.presets_file().write_text("[presets.agent]\ndrafter='auto'\n")
        for operation in ("memory", "context", "drafter"):
            with self.subTest(operation=operation):
                calls = []

                def run(args, **kwargs):
                    if args[1:3] == ["memory", "show"]:
                        return subprocess.CompletedProcess(args, 0, '{"pools":[{"kind":"VRAM"}]}', "")
                    calls.append(args)
                    return subprocess.CompletedProcess(args, int(operation in args), "", "setting failed")

                with patch.object(systemd, "is_active", return_value=False), \
                        patch.object(magnitude, "ensure_running"), patch.object(magnitude, "mag_bin", return_value="mag"), \
                        patch.object(magnitude, "resolve_model_id", return_value="chosen"), \
                        patch.object(magnitude, "download_progress", return_value={"state": "ready"}), \
                        patch.object(cli, "run_cmd", side_effect=run):
                    for args in (["start", "chosen"], ["preset", "agent", "--no-load"]):
                        self.assertEqual(cli.main(args), 1)
                        self.assertIn(operation, calls[-1])
                        self.assertFalse(config.state_file().exists())
                        self.assertFalse(config.freehand_config_file().exists())

    def test_explicit_unloaded_flag_beats_download_ready(self):
        entry = {"id": "local", "loaded": False, "status": "ready"}
        with patch.object(magnitude, "cli_models", return_value=[entry]):
            self.assertFalse(magnitude.is_model_loaded("local"))
            self.assertIsNone(magnitude.loaded_model_name())
            self.assertEqual(magnitude.models_inventory()[0]["state"], "ready")

    def test_engine_switch_respects_percent_only_download(self):
        entry = {"id": "local", "percent": 45}
        with patch.object(systemd, "is_active", return_value=True), patch.object(basalt, "preflight"), \
                patch.object(magnitude, "cli_models", return_value=[entry]):
            self.assertEqual(magnitude.models_inventory()[0]["state"], "downloading")
            with self.assertRaisesRegex(ValueError, "скачивает"):
                engine.validate(config.load_config(), "basalt")
            entry["percent"] = 100
            self.assertFalse(engine.selected_download())

    def test_malformed_preset_table_is_rejected_before_service_calls(self):
        config.presets_file().write_text('[presets]\nagent = "invalid"\n')
        with patch.object(systemd, "is_active", return_value=False), patch.object(magnitude, "ensure_running") as start:
            with self.assertRaisesRegex(SystemExit, "1"):
                cli.main(["preset", "agent"])
            start.assert_not_called()
            self.assertIn("agent", self.err.getvalue())

    def test_fallback_hook_uses_installed_package_even_with_namesake_in_cwd(self):
        import shlex
        other = self.home / "ryo"
        other.mkdir()
        (other / "__init__.py").touch()
        with patch.object(freehand, "find_bin", return_value=None):
            cmd = freehand._hook_cmd("ryo-guard", "ryo.guard")
        result = subprocess.run(shlex.split(cmd), cwd=self.home, env={"PATH": os.environ["PATH"], "HOME": str(self.home)},
                                input='{"command":"pwd"}', text=True, capture_output=True)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_fh_status_lists_saved_profiles_and_status(self):
        freehand.write_config({"connections": {"example": {"name": "Office", "config": {}}}})
        with patch.object(cli, "cmd_status", return_value=0) as status:
            self.assertEqual(cli.main(["fh", "status"]), 0)
            status.assert_called_once()
            self.assertIn("Office", self.out.getvalue())

    def test_freehand_timeout_does_not_open_stale_url(self):
        with patch("ryo.addons.ensure_defaults"), patch.object(systemd, "is_active", return_value=True), \
                patch.object(systemd, "port_open", return_value=False), patch.object(freehand.time, "time", side_effect=[0, 25]), \
                patch.object(freehand, "run_cmd", return_value=subprocess.CompletedProcess([], 0, "http://localhost:8123/")), \
                patch.object(cli, "open_url") as browser:
            self.assertEqual(cli.main(["fh", "open"]), 1)
            browser.assert_not_called()
            self.assertIn("ryo logs freehand", self.err.getvalue())

    def test_user_hooks_with_similar_names_survive_sync_and_uninstall(self):
        custom = ["/opt/my-ryo-guard-helper", {"command": "echo ryo-guard"}, "echo -m ryo.guard"]
        freehand.write_config({"hooks": {"pre_bash": custom + ["ryo-guard"]}})
        freehand.sync_preset(config.load_config(), {}, "model")
        hooks = freehand.read_config()["hooks"]["pre_bash"]
        self.assertEqual(hooks[1:], custom)
        self.run_uninstall_config()
        self.assertEqual(freehand.read_config()["hooks"]["pre_bash"], custom)

    def test_single_legacy_hook_is_replaced_once(self):
        freehand.write_config({"hooks": {"pre_bash": "python3 -m ryo.guard"}})
        for _ in range(2):
            freehand.sync_preset(config.load_config(), {}, "model")
            self.assertEqual(len(freehand.read_config()["hooks"]["pre_bash"]), 1)

    def test_settings_before_first_preset_reuse_one_local_profile(self):
        for external in (False, True):
            with self.subTest(external=external):
                freehand.write_config({"provider": "openai-responses"} if external else {})
                self.assertEqual(cli.main(["set", "temp", "0.5"]), 0)
                self.assertEqual(cli.main(["set", "effort", "high"]), 0)
                data = freehand.read_config()
                self.assertEqual(len(data["connections"]), 1)
                self.assertTrue(freehand.use_connection("local")[0])
                self.assertEqual(freehand.read_config()["request_extra"]["temperature"], 0.5)

    def test_empty_local_profile_does_not_skip_first_setup(self):
        config.presets_file().write_text("[presets.agent]\ncontext='8k'\n")
        cfg = config.load_config()
        freehand.switch_engine(cfg, None)
        with patch.object(systemd, "is_active", return_value=False), patch.object(magnitude, "ensure_running"), \
                patch.object(magnitude, "resolve_model_id", return_value="selected"), \
                patch.object(magnitude, "is_model_loaded", return_value=True), \
                patch.object(freehand, "ensure_web_running", return_value="local"):
            self.assertEqual(cli.main(["--no-open"]), 0)
        data = freehand.read_config()
        self.assertEqual(data.get("model"), "selected")
        self.assertTrue(data["hooks"]["pre_bash"])

    def test_invalid_utf8_presets_still_allow_json_doctor(self):
        config.presets_file().write_bytes(b"\xff")
        with patch.object(magnitude, "query_nvidia", return_value=None), \
                patch.object(cli, "find_bin", return_value=None), patch.object(systemd, "linger_enabled", return_value=None), \
                patch.object(cli, "run_cmd", return_value=subprocess.CompletedProcess([], 1)):
            self.assertEqual(cli.main(["doctor", "--json"]), 1)
        checks = json.loads(self.out.getvalue())["checks"]
        self.assertFalse(next(entry["ok"] for entry in checks if entry["check"] == "presets_file"))

    def test_agents_sync_preserves_user_bytes_outside_block(self):
        path = config.freehand_agents_file()
        path.parent.mkdir()
        personal = b"    command\r\n# notes \xff  \r\n"
        for cleanup in (freehand.remove_ryo_integration, self.run_uninstall_config):
            with self.subTest(cleanup=cleanup.__name__):
                path.write_bytes(personal)
                freehand._sync_agents_md("first")
                freehand._sync_agents_md("second")
                self.assertTrue(path.read_bytes().startswith(personal))
                self.assertIn(b"second", path.read_bytes())
                cleanup()
                self.assertEqual(path.read_bytes(), personal)
