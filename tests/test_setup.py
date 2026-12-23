"""One-action engine installation, with service and network boundaries isolated."""
import contextlib
import io
import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from ryo import basalt, cli, config, engine, freehand, magnitude, menu, systemd


class SetupTests(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.dict(os.environ, HOME=str(self.home), RYO_NO_NOTIFY="1"))
        self.out = self.enterContext(contextlib.redirect_stdout(io.StringIO()))
        self.err = self.enterContext(contextlib.redirect_stderr(io.StringIO()))
        config.config_dir().mkdir(parents=True)
        config.presets_file().write_text('[presets.agent]\nhf_repo="org/demo:Q4"\nmodel_match="demo"\ncontext="8k"\n')
        self.services = set()
        self.enterContext(patch.object(systemd, "is_active", side_effect=self.services.__contains__))
        self.enterContext(patch.object(systemd, "port_open", return_value=False))
        self.enterContext(patch.object(engine, "stop", side_effect=self.services.discard))
        self.enterContext(patch.object(config, "find_bin", side_effect=lambda name: "/usr/bin/" + name))
        self.enterContext(patch.object(magnitude, "mag_bin", return_value="mag"))
        self.enterContext(patch.object(magnitude, "ensure_running", side_effect=lambda cfg: self.services.add(engine.MAG)))
        self.enterContext(patch.object(magnitude, "cli_models", return_value=[]))
        self.enterContext(patch.object(magnitude, "api_models", return_value=[]))
        self.start = self.enterContext(patch.object(basalt, "start", side_effect=lambda: self.services.add(engine.BASE)))
        self.run = self.enterContext(patch("subprocess.run", return_value=subprocess.CompletedProcess([], 0, "", "")))
        self.enterContext(patch.object(basalt, "hardware", return_value={
            "vram_mib": 12227, "capability": "12.0", "driver": 590, "name": "RTX 5070"}))

    def test_confirmed_buttons_both_engines(self):
        items = menu.actions(config.load_config())
        for name in ("basalt", "magnitude"):
            row, = menu.search(items, "engine setup " + name)
            self.assertTrue(row.confirm)
            self.assertFalse(row.prompt)

    def test_basalt_setup_installs_pulls_and_selects_once(self):
        self.services.add(engine.MAG)
        def install(*, complete):
            self.assertTrue(complete)
            basalt.binary().parent.mkdir(parents=True, exist_ok=True)
            basalt.binary().touch()
        def fetch(url, path, digest, size):
            self.assertIn("2.750bpw-12GB", url)
            self.assertEqual(size, 27504559555)
            path.parent.mkdir(parents=True)
            path.write_bytes(b"BASALTMF" + bytes(65528))
        with patch.object(basalt, "install", side_effect=install) as inst, \
                patch.object(basalt, "download", side_effect=fetch) as download, patch.object(basalt, "ready", return_value=True):
            for _ in range(2):
                self.assertEqual(cli.main(["engine", "setup", "basalt"]), 0, self.err.getvalue())
            inst.assert_called_once()
            download.assert_called_once()
        self.assertEqual(self.services, {engine.BASE})
        self.assertEqual(freehand.read_config()["model"], basalt.MODEL)
        self.assertIn("pre_bash", freehand.read_config()["hooks"])
        self.assertTrue(basalt.selected())

    def test_runtime_failure_leaves_old_engine_and_skips_download(self):
        self.services.add(engine.MAG)
        basalt.binary().parent.mkdir(parents=True)
        basalt.binary().touch()
        with patch.object(basalt, "install"), patch.object(basalt, "hardware", return_value={}), \
                patch.object(basalt, "check_runtime", side_effect=ValueError("NVML did not load")), \
                patch.object(basalt, "download") as fetch:
            self.assertEqual(cli.main(["engine", "setup", "basalt"]), 1)
            fetch.assert_not_called()
        self.assertIn("NVML", self.err.getvalue())
        self.assertEqual(self.services, {engine.MAG})
        self.assertFalse(basalt.selected())

    def test_magnitude_download_load_and_reuse(self):
        self.services.add(engine.BASE)
        engine.select("basalt")
        freehand.write_config({"provider": "openai-responses", "model": "external"})
        with patch.object(magnitude, "resolve_model_id", side_effect=[None, "org/demo:Q4", "org/demo:Q4"]), \
                patch.object(cli, "await_download_with_bar", return_value=True), \
                patch.object(magnitude, "download_progress", return_value={"state": "ready"}), \
                patch.object(magnitude, "is_model_loaded", side_effect=[False, True]):
            for _ in range(2):
                self.assertEqual(cli.main(["engine", "setup", "magnitude"]), 0, self.err.getvalue())
        calls = [c.args[0] for c in self.run.call_args_list]
        self.assertEqual(sum("pull" in args for args in calls), 1)
        self.assertEqual(sum("load" in args for args in calls), 1)
        self.assertEqual(config.load_state()["active_model"], "org/demo:Q4")
        self.assertEqual(freehand.read_config()["model"], "external")
        self.assertEqual(freehand.read_config()["connections"]["ryo-magnitude"]["config"]["context_window"], 8192)
        self.assertEqual(self.services, {engine.MAG})

    def test_unconfirmed_download_restores_basalt(self):
        self.services.add(engine.BASE)
        engine.select("basalt")
        with patch.object(cli, "await_download_with_bar", return_value=False) as wait:
            self.assertEqual(cli.main(["engine", "setup", "magnitude"]), 1)
            wait.assert_called_once()
        self.assertEqual(self.services, {engine.BASE})
        self.assertTrue(basalt.selected())
        self.assertFalse(config.state_file().exists())
        self.assertFalse(config.freehand_config_file().exists())

    def test_magnitude_installer_never_runs_partial_script(self):
        with patch.object(config, "find_bin", return_value=None):
            self.run.side_effect = subprocess.CalledProcessError(22, ["curl"])
            self.assertEqual(cli.main(["engine", "install", "magnitude"]), 1)
            self.assertEqual(self.run.call_count, 1)
            self.assertEqual(self.run.call_args.args[0][0], "curl")
        self.assertFalse((self.home / ".config/systemd/user/magnitude.service").exists())

    def test_magnitude_unit_keeps_customizations(self):
        path = self.home / ".config/systemd/user/magnitude.service"
        path.parent.mkdir(parents=True)
        path.write_text("custom")
        self.assertEqual(cli.main(["engine", "install", "magnitude"]), 0)
        self.assertEqual(path.read_text(), "custom")
        self.assertFalse(any("pull" in c.args[0] for c in self.run.call_args_list))

    def test_selects_correct_gguf_variant_and_its_progress(self):
        ref = "AtomicChat/Qwen4-35B-A3B-Uncensored-GGUF:AD-IQ3_S"
        prefix = "hf:AtomicChat/Qwen4-35B-A3B-Uncensored-GGUF/Qwen4-35B-A3B-Uncensored-"
        target = prefix + "AD-IQ3_S-00001-of-00002.gguf"
        entries = [{"id": prefix + "AD-IQ3_SX.gguf", "status": "ready"},
                   {"id": target, "status": "downloading"}]
        with patch.object(magnitude, "cli_models", return_value=entries), patch.object(magnitude, "_show_progress", return_value={}):
            self.assertEqual(magnitude.resolve_model_id({}, ref), target)
            self.assertEqual(magnitude.download_state(ref), "downloading")
            self.assertEqual(magnitude.download_state(target), "downloading")

    def test_missing_cublas_installs_locally_and_rechecks(self):
        error = ValueError("basalt doctor: error: cuBLAS 13 did not load (libcublasLt.so.13)")
        with patch.object(basalt, "check_runtime", side_effect=[error, None]) as doctor:
            basalt._ensure_cublas("/usr/bin/uv")
        self.assertEqual(doctor.call_count, 2)
        args = self.run.call_args.args[0]
        self.assertIn("nvidia-cublas==13.11.0.59", args)
        self.assertEqual(Path(args[args.index("--target")+1]), basalt.root() / "cuda")

    def test_driver_error_does_not_trigger_cuda_install(self):
        error = ValueError("NVML did not load\ncuBLAS 13 did not load")
        with patch.object(basalt, "check_runtime", side_effect=error), self.assertRaisesRegex(ValueError, "NVML"):
            basalt._ensure_cublas("/usr/bin/uv")
        self.run.assert_not_called()

    def test_configured_pack_survives_setup(self):
        pack = self.home / "custom.basalt"
        pack.write_bytes(b"BASALTMF" + bytes(65528))
        basalt.binary().parent.mkdir(parents=True)
        basalt.binary().touch()
        basalt.settings().write_text(json.dumps({"models": [{"model": str(pack)}]}))
        with patch.object(basalt, "install"), patch.object(basalt, "pull") as pull:
            self.assertEqual(cli.main(["engine", "setup", "basalt"]), 0)
            pull.assert_not_called()
        self.assertEqual(basalt.pack_path(), pack)

    def test_unit_for_local_cuda_is_seen_by_doctor_and_systemd(self):
        basalt.binary().parent.mkdir(parents=True)
        basalt.binary().touch()
        basalt.cuda_lib().mkdir(parents=True)
        basalt.install(complete=True)
        text = (self.home / ".config/systemd/user" / basalt.UNIT).read_text()
        self.assertIn("LD_LIBRARY_PATH=%h/.local/share/ryo-basalt/cuda/nvidia/cu13/lib", text)
        self.assertTrue(any(f"LD_LIBRARY_PATH={basalt.cuda_lib()}" in call.args[0]
                            for call in self.run.call_args_list))

    def test_json_installation_state_beats_disk_and_text(self):
        self.services.add(engine.MAG)
        mid = "hf:LiquidAI/LFM3-1.7B-GGUF/LFM3-1.7B-QAD-Q4_0.gguf"
        entry = {"modelId": mid, "acquisitionState": {"_tag": "Installing",
                 "progress": {"stage": "downloading", "completedBytes": 1593304, "totalBytes": 1049615680}}}
        with patch.object(magnitude, "cli_models", return_value=[entry]), \
                patch.object(magnitude, "_show_progress", return_value={"state": "ready"}):
            self.assertTrue(engine.selected_download())
            self.assertEqual(magnitude.models_inventory()[0]["state"], "downloading")
            result = magnitude.download_progress(mid)
            self.assertEqual(result["state"], "downloading")
            self.assertEqual(result["total"], 1049615680)
            self.assertEqual(result["downloaded"], 1593304)
            self.assertAlmostEqual(result["percent"], 0.151799, places=4)

    def test_setup_waits_for_existing_transfer_before_configuring_model(self):
        mid = "hf:org/demo/demo-Q4.gguf"
        item = {"modelId": mid, "acquisitionState": {"_tag": "Installing"}}
        with patch.object(magnitude, "cli_models", return_value=[item]), \
                patch.object(cli, "await_download_with_bar", return_value=False) as wait, \
                patch.object(cli, "magnitude_load_model") as load:
            self.assertEqual(cli.main(["engine", "setup", "magnitude"]), 1)
            wait.assert_called_once_with(mid, timeout_s=7200)
            load.assert_not_called()
        self.assertFalse(any("pull" in c.args[0] for c in self.run.call_args_list))

    def test_setup_uses_canonical_id_from_pull(self):
        mid = "hf:org/demo/demo-Q4.gguf"
        self.run.return_value = subprocess.CompletedProcess([], 0, json.dumps(
            {"_tag": "Model", "modelId": mid, "outcome": "Installing"}), "")
        with patch.object(cli, "await_download_with_bar", return_value=True) as wait, \
                patch.object(cli, "magnitude_load_model", return_value=None) as load:
            self.assertEqual(cli.main(["engine", "setup", "magnitude"]), 0, self.err.getvalue())
            wait.assert_called_once_with(mid, timeout_s=7200)
            self.assertEqual(load.call_args.args[0], mid)
            self.assertEqual(freehand.read_config()["model"], mid)

    def test_plain_menu_requires_consent_before_setup(self):
        def pick(items, *_, **kwargs):
            return next(i for i in items if i.startswith(("Движок:", "Установить и запустить Basalt")))
        with patch.object(cli, "pick_item", side_effect=pick), patch.object(cli, "_confirm", return_value=False), \
                patch.object(engine, "setup") as setup:
            self.assertEqual(cli.cmd_menu(config.load_config(), []), 0)
            setup.assert_not_called()

    def test_setup_skips_vram_limit_only_for_system_memory(self):
        def run(args, **kwargs):
            if args[1:3] == ["memory", "show"]:
                return subprocess.CompletedProcess(args, 0, '{"pools":[{"kind":"System"}]}', "")
            if args[1:3] == ["memory", "set"]:
                return subprocess.CompletedProcess(args, 1, "", "No discrete GPU is present on this machine for VRAM limits.")
            return subprocess.CompletedProcess(args, 0, "", "")
        self.run.side_effect = run
        with patch.object(magnitude, "resolve_model_id", return_value="org/demo:Q4"), \
                patch.object(magnitude, "is_model_loaded", return_value=True):
            self.assertEqual(cli.main(["engine", "setup", "magnitude"]), 0, self.err.getvalue())
        self.assertFalse(any(c.args[0][1:3] == ["memory", "set"] for c in self.run.call_args_list))

    def test_completed_transfer_ignores_unrelated_percentages(self):
        mid = "hf:LiquidAI/LFM3-1.7B-GGUF/LFM3-1.7B-QAD-Q4_0.gguf"
        self.services.add(engine.MAG)
        item = {"modelId": mid, "acquisitionState": {"_tag": "Installed",
                "installation": {"installedBytes": 1049615680}, "residencyState": {"_tag": "Unloaded"}}}
        with patch.object(magnitude, "cli_models", return_value=[item]), \
                patch.object(magnitude, "_show_progress", return_value={"state": "downloading", "percent": 18}):
            self.assertFalse(engine.selected_download())
            self.assertFalse(magnitude.is_model_loaded(mid))
            self.assertEqual(magnitude.download_progress(mid)["state"], "ready")
            self.assertEqual(magnitude.models_inventory()[0]["total"], 1049615680)

    def test_setup_waits_for_model_memory_before_marking_active(self):
        mid = "hf:org/demo/demo-Q4.gguf"
        stages = iter(["Loading", "Loading", "Ready"])
        def listing():
            stage = next(stages, "Ready")
            return [{"modelId": mid, "acquisitionState": {"_tag": "Installed",
                     "residencyState": {"_tag": stage}}}]
        with patch.object(magnitude, "resolve_model_id", return_value=mid), \
                patch.object(magnitude, "cli_models", side_effect=listing), \
                patch.object(cli, "magnitude_load_model") as load, patch("time.sleep"):
            self.assertEqual(cli.main(["engine", "setup", "magnitude"]), 0, self.err.getvalue())
            load.assert_not_called()
            self.assertEqual(magnitude.loaded_model_name(), mid)
            self.assertTrue(magnitude.is_model_loaded(mid))
            self.assertEqual(magnitude.models_inventory()[0]["state"], "loaded")
        self.assertEqual(config.load_state()["active_model"], mid)

    def test_setup_aborts_on_failed_background_load(self):
        mid = "hf:org/demo/demo-Q4.gguf"
        entry = {"modelId": mid, "acquisitionState": {"_tag": "Installed",
                 "residencyState": {"_tag": "Unloaded"}}}
        with patch.object(magnitude, "cli_models", return_value=[entry]), \
                patch.object(cli, "magnitude_load_model", return_value=None), patch("time.sleep"):
            self.assertEqual(cli.main(["engine", "setup", "magnitude"]), 1)
        self.assertFalse(config.state_file().exists())
        self.assertFalse(config.freehand_config_file().exists())
