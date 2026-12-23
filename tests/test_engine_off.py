"""Engine-off mode and cloud profiles; all service/model/network access mocked."""
import contextlib
import io
import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from ryo import basalt, bench, cli, config, engine, freehand, magnitude, systemd


class EngineOffTests(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.dict(os.environ, HOME=str(self.home), RYO_NO_NOTIFY="1"))
        self.out = self.enterContext(contextlib.redirect_stdout(io.StringIO()))
        self.err = self.enterContext(contextlib.redirect_stderr(io.StringIO()))
        self.cfg = {"general": {}, "presets": {"agent": {"context": "128k"}}}
        self.running = {engine.MAG, config.SVC_FREEHAND, config.SVC_COMFYUI}
        self.installed = {engine.MAG, engine.BASE}
        self.failed_stops = set()
        self.services = self.enterContext(patch.object(config, "run_cmd", side_effect=self.fake_run))
        self.enterContext(patch.object(systemd, "is_active", side_effect=self.running.__contains__))
        self.restart = self.enterContext(patch.object(systemd, "restart"))
        self.start = self.enterContext(patch.object(systemd, "start", side_effect=self.running.add))
        self.mag_start = self.enterContext(patch.object(magnitude, "ensure_running", side_effect=lambda cfg: self.running.add(engine.MAG)))
        self.base_start = self.enterContext(patch.object(basalt, "start", side_effect=lambda: self.running.add(engine.BASE)))
        self.enterContext(patch.object(systemd, "port_open", return_value=False))
        self.enterContext(patch.object(magnitude, "loaded_model_name", return_value=None))
        self.enterContext(patch.object(magnitude, "cli_models", return_value=[]))
        self.enterContext(patch.object(magnitude, "resolve_model_id", return_value="local-model"))
        self.enterContext(patch.object(magnitude, "query_nvidia", return_value=None))
        self.enterContext(patch.object(basalt, "hardware", return_value={}))
        self.enterContext(patch.object(basalt, "preflight"))
        self.enterContext(patch.object(config, "find_bin", return_value="/bin/fake-magnitude"))

    def fake_run(self, args, **kwargs):
        self.assertEqual(args[:2], ["systemctl", "--user"])
        action = args[2]
        if action == "daemon-reload":
            return subprocess.CompletedProcess(args, 0, "", "")
        if action == "show":
            return subprocess.CompletedProcess(args, 0, "loaded\n" if args[-1] in self.installed else "not-found\n", "")
        if action == "stop":
            self.assertIn(args[-1], self.installed | {config.SVC_COMFYUI})
            if args[-1] in self.failed_stops:
                return subprocess.CompletedProcess(args, 1, "", "busy")
            self.running.discard(args[-1])
            return subprocess.CompletedProcess(args, 0, "", "")
        self.fail(f"Unexpected command {args}")

    def seed_external(self, auth="chatgpt", provider="openai-responses", model="external"):
        profile = {"provider": provider, "auth": auth, "model": model, "context_window": 8192}
        if auth == "api-key":
            profile["api_key_env"] = "SYNTHETIC_API_KEY"
        data = {**profile, "active_connection": "external", "connections": {"external": {"name": "Subscription", "config": profile}},
                "compaction": {"enabled": False, "threshold_tokens": 5000, "reserve_tokens": 1000},
                "hooks": {"pre_bash": [{"command": "ryo-guard"}]}}
        config.freehand_dir().mkdir(exist_ok=True)
        freehand.write_config(data)
        return data

    def test_persistent_disable_stops_both_and_preserves_every_freehand_byte(self):
        self.seed_external()
        raw = config.freehand_config_file().read_bytes()
        self.running.add(engine.BASE)
        engine.select("basalt")
        self.assertEqual(cli.main(["engine", "use", "off"]), 0)
        self.assertEqual(engine.current(), "off")
        self.assertTrue(config.engine_off_marker().is_file())
        self.assertFalse(basalt.selected())
        self.assertEqual(self.running, {config.SVC_FREEHAND, config.SVC_COMFYUI})
        self.assertEqual(config.freehand_config_file().read_bytes(), raw)
        for unit in (engine.MAG, engine.BASE):
            drop = self.home / ".config/systemd/user" / f"{unit}.d/91-ryo-engine-off.conf"
            self.assertIn("ConditionPathExists=!%h/.config/ryo/engine-off", drop.read_text())
        self.assertEqual(cli.main(["engine", "off"]), 0)
        self.assertEqual(config.freehand_config_file().read_bytes(), raw)
        self.start.assert_not_called()
        self.restart.assert_not_called()

    def test_no_local_units_is_valid_freehand_only(self):
        self.installed.clear()
        self.running = {config.SVC_FREEHAND}
        # Existing mock keeps the previous set reference; update its side effect.
        systemd.is_active.side_effect = self.running.__contains__
        self.assertEqual(engine.switch(self.cfg, "off"), 0)
        self.assertEqual(engine.current(), "off")
        self.assertFalse(config.freehand_config_file().exists())

    def test_off_failed_stop_is_visible_and_unload_fails_closed(self):
        self.failed_stops.add(engine.MAG)
        self.assertEqual(cli.main(["engine", "off"]), 1)
        self.assertEqual(engine.current(), "off")
        self.assertIn(engine.MAG, self.running)
        self.assertIn("остановка не подтверждена", self.err.getvalue())
        with patch.object(magnitude, "is_reachable") as reachable, patch.object(magnitude, "api_models") as models:
            data = cli.collect_status(self.cfg)
            self.assertTrue(data["services"]["magnitude"])
            self.assertIsNone(data["active_model"])
            self.assertIsNone(data["loaded_model"])
            reachable.assert_not_called()
            models.assert_not_called()
        with self.assertRaisesRegex(ValueError, "остановка не подтверждена"):
            engine.unload(self.cfg)
        self.failed_stops.clear()
        self.assertEqual(cli.main(["engine", "off"]), 0)
        self.assertNotIn(engine.MAG, self.running)

    def test_freehand_only_open_restart_and_local_commands(self):
        engine.switch(self.cfg, "off")
        with patch.object(freehand, "ensure_web_running", return_value="http://127.0.0.1:8123/test") as web, patch.object(cli, "open_url"):
            self.assertEqual(cli.main([]), 0)  # no presets.toml required for off
            self.assertEqual(cli.main(["fh", "open", "--no-open"]), 0)
            self.assertEqual(web.call_count, 2)
        self.assertEqual(cli.main(["restart", "all"]), 0)
        self.restart.assert_called_once_with(config.SVC_FREEHAND)
        for args in (["start"], ["pull", "fake"], ["set", "temp", ".5"], ["preset", "agent"],
                     ["models", "list"], ["models", "load"], ["bench"], ["restart", "magnitude"], ["restart", "basalt"]):
            with self.subTest(args=args):
                self.assertEqual(cli.main(list(args)), 1)
        self.mag_start.assert_not_called()
        self.base_start.assert_not_called()
        with self.assertRaisesRegex(ValueError, "отключены"):
            bench.run_benchmark(self.cfg)
        with self.assertRaisesRegex(ValueError, "отключены"):
            engine.compare(self.cfg, None)
        self.assertEqual(cli.main(["update", "rollback"]), 1)
        self.assertTrue(config.engine_disabled())

    def test_explicit_reenable_preserves_external_flat_profile(self):
        old = self.seed_external("api-key", "openai-chat", "external-api")
        engine.switch(self.cfg, "off")
        self.assertEqual(engine.switch(self.cfg, "magnitude"), 0)
        self.assertEqual(engine.current(), "magnitude")
        self.assertFalse(config.engine_off_marker().exists())
        self.assertIn(engine.MAG, self.running)
        after = freehand.read_config()
        for key in ("provider", "auth", "model", "api_key_env", "active_connection", "compaction"):
            self.assertEqual(after[key], old[key], key)
        self.assertEqual(after["connections"]["external"], old["connections"]["external"])
        self.assertEqual(after["connections"]["ryo-magnitude"]["config"]["model"], "local-model")

    def test_failed_reenable_keeps_off_and_no_services_started(self):
        engine.switch(self.cfg, "off")
        self.mag_start.side_effect = lambda cfg: (_ for _ in ()).throw(ValueError("synthetic load failure"))
        with self.assertRaisesRegex(ValueError, "synthetic load failure"):
            engine.switch(self.cfg, "magnitude")
        self.assertEqual(engine.current(), "off")
        self.assertTrue(config.engine_off_marker().is_file())
        self.assertNotIn(engine.MAG, self.running)
        self.assertNotIn(engine.BASE, self.running)

    def test_preset_and_context_keep_external_compaction_and_auth(self):
        old = self.seed_external("api-key", "openai-chat")
        freehand.sync_preset(self.cfg, self.cfg["presets"]["agent"], "local-model")
        freehand.update_context(32768)
        after = freehand.read_config()
        self.assertEqual(after["compaction"], old["compaction"])
        self.assertEqual(after["connections"]["external"], old["connections"]["external"])
        self.assertEqual(after["active_connection"], "external")
        self.assertEqual(after["auth"], "api-key")
        self.assertEqual(after["connections"]["ryo-magnitude"]["config"]["context_window"], 32768)
        self.assertIn("pre_bash", after["hooks"])

    def test_subscription_alias_never_prefers_pay_per_token_and_ambiguity_fails(self):
        data = self.seed_external("api-key", "openai-responses", "pay-per-token")
        paid = data["connections"]["external"]
        subscription = {"name": "Subscription", "config": {"provider": "openai-responses", "auth": "chatgpt", "model": "subscription"}}
        data["connections"]["gpt"] = subscription
        freehand.write_config(data)
        engine.switch(self.cfg, "off")
        self.assertTrue(freehand.use_connection("chatgpt")[0])
        self.assertEqual(freehand.read_config()["active_connection"], "gpt")
        self.assertEqual(freehand.read_config()["auth"], "chatgpt")
        data = freehand.read_config()
        data["connections"]["gpt2"] = subscription.copy()
        data["connections"]["ryo-magnitude"] = {"name": "local", "config": {"provider": "openai-chat", "auth": "none", "api_base": config.magnitude_endpoint(self.cfg)[2]}}
        freehand.write_config(data)
        raw = config.freehand_config_file().read_bytes()
        self.assertFalse(freehand.use_connection("chatgpt")[0])
        self.assertFalse(freehand.use_connection("id:ryo-magnitude")[0])
        self.assertEqual(config.freehand_config_file().read_bytes(), raw)
        self.assertTrue(freehand.use_connection("id:external")[0])
        self.assertEqual(freehand.read_config()["connections"]["external"], paid)
        self.assertEqual(freehand.read_config()["auth"], "api-key")

    def test_picker_disambiguates_identical_names_and_hides_offline_local(self):
        data = self.seed_external("api-key", "openai-responses", "pay-per-token")
        data["connections"]["gpt"] = {"name": "Subscription", "config": {"provider": "openai-responses", "auth": "chatgpt", "model": "subscription"}}
        data["connections"]["ryo-magnitude"] = {"name": "Local", "config": {"provider": "openai-chat", "api_base": config.magnitude_endpoint(self.cfg)[2], "auth": "none"}}
        freehand.write_config(data)
        engine.switch(self.cfg, "off")
        def pick(labels, *_args, **_kwargs):
            self.assertEqual(len(labels), 2)
            self.assertTrue(any("API-ключ" in label and "id:external" in label for label in labels))
            return next(label for label in labels if "подписка ChatGPT" in label and "id:gpt" in label)
        with patch.object(cli, "pick_item", side_effect=pick):
            self.assertEqual(cli.cmd_freehand(self.cfg, ["use"]), 0)
        self.assertEqual(freehand.read_config()["active_connection"], "gpt")

    def test_cancelled_model_picker_never_starts_or_stops_consumer(self):
        with patch.object(magnitude, "api_models", return_value=["local-model"]), patch.object(cli, "pick_item", return_value=None), patch.object(cli, "stop_comfy_if_running") as stop:
            self.assertEqual(cli.cmd_start(self.cfg, []), 0)
            stop.assert_not_called()
        self.mag_start.assert_not_called()
        self.assertIn(config.SVC_COMFYUI, self.running)


if __name__ == "__main__":
    unittest.main()
