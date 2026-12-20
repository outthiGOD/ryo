"""Integration boundaries for the local engine selector; never download weights."""
import contextlib
import hashlib
import io
import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from ryo import basalt, bench, cli, config, engine, freehand, magnitude, systemd


class EngineTest(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.dict(os.environ, HOME=str(self.home), RYO_NO_NOTIFY="1"))
        self.out = self.enterContext(contextlib.redirect_stdout(io.StringIO()))
        self.enterContext(contextlib.redirect_stderr(io.StringIO()))
        self.cfg = {"general": {}, "presets": {"agent": {"context": "128k"}}}
        self.running = {engine.MAG}
        self.enterContext(patch.object(systemd, "is_active", side_effect=self.running.__contains__))
        self.enterContext(patch.object(systemd, "port_open", return_value=False))
        self.enterContext(patch.object(magnitude, "cli_models", return_value=[]))
        self.enterContext(patch.object(config, "find_bin", return_value="/usr/bin/magnitude"))
        self.enterContext(patch.object(magnitude, "resolve_model_id", return_value="local-gguf"))
        self.enterContext(patch.object(basalt, "hardware", return_value={
            "vram_mib": 12227, "capability": "12.0", "driver": 590, "name": "RTX 5070"}))

    def fake_services(self):
        self.enterContext(patch.object(engine, "stop", side_effect=self.running.discard))
        self.start = self.enterContext(patch.object(basalt, "start", side_effect=lambda: self.running.add(engine.BASE)))
        self.enterContext(patch.object(magnitude, "ensure_running", side_effect=lambda cfg: self.running.add(engine.MAG)))
        self.enterContext(patch.object(basalt, "preflight"))

    def test_select_tier(self):
        for mib, want in [(0, None), (6000, 6), (8100, 8), (12227, 12), (16300, 16), (24500, 24)]:
            self.assertEqual(basalt.recommend(mib), want)
        self.assertEqual(cli.main(["engine", "recommend", "--json"]), 0)
        self.assertIn("2.750bpw-12GB", json.loads(self.out.getvalue())["recommended"])

    def test_switch_and_restore_connections(self):
        self.fake_services()
        freehand.sync_preset(self.cfg, self.cfg["presets"]["agent"], "local-gguf")
        self.assertEqual(engine.switch(self.cfg, "basalt"), 0)
        self.assertEqual(self.running, {engine.BASE})
        self.assertEqual(engine.current(), "basalt")
        fh = freehand.read_config()
        self.assertEqual((fh["api_base"], fh["model"], fh["context_window"]), (basalt.BASE, "qwen4", 32768))
        self.assertLessEqual(fh["compaction"]["threshold_tokens"] + fh["compaction"]["reserve_tokens"], 32768)
        cli.apply_preset(self.cfg, "agent", load_model=False)
        self.assertEqual(freehand.read_config()["context_window"], 32768)
        self.assertEqual(engine.switch(self.cfg, "magnitude"), 0)
        self.assertEqual(self.running, {engine.MAG})
        fh = freehand.read_config()
        self.assertEqual(fh["model"], "local-gguf")
        self.assertEqual(fh["context_window"], 131072)
        self.assertEqual(len(fh["connections"]), 2)

    def test_external_connection_is_kept(self):
        self.fake_services()
        profile = {"provider": "openai-responses", "auth": "chatgpt", "model": "external"}
        config.freehand_dir().mkdir()
        freehand.write_config({**profile, "active_connection": "gpt",
                               "connections": {"gpt": {"name": "GPT", "config": profile}}})
        engine.switch(self.cfg, "basalt")
        fh = freehand.read_config()
        self.assertEqual(fh["active_connection"], "gpt")
        self.assertEqual(fh["connections"]["gpt"]["config"], profile)
        self.assertTrue(freehand.use_connection("local")[0])
        self.assertEqual(freehand.read_config()["api_base"], basalt.BASE)

    def test_failed_switch_restores_magnitude(self):
        self.fake_services()
        def fail():
            self.running.add(engine.BASE)
            raise ValueError("load error")
        self.start.side_effect = fail
        with self.assertRaisesRegex(ValueError, "load error"):
            engine.switch(self.cfg, "basalt")
        self.assertEqual(self.running, {engine.MAG})
        self.assertFalse(basalt.selected())
        self.assertEqual(freehand.read_config(), {})

    def test_missing_pack_does_not_stop_or_download(self):
        with patch.object(engine, "stop") as stop, patch.object(basalt, "download") as download:
            self.assertEqual(cli.main(["engine", "use", "basalt"]), 1)
            stop.assert_not_called()
            download.assert_not_called()

    def test_explicit_download_and_config(self):
        basalt.binary().parent.mkdir(parents=True)
        basalt.binary().touch()
        def create(url, path, digest, size):
            self.assertIn("2.750bpw-12GB", url)
            self.assertEqual(size, 27504559555)
            self.assertEqual(len(digest), 64)
            path.parent.mkdir(parents=True)
            path.write_bytes(b"BASALTMF" + bytes(65528))
        with patch.object(basalt, "download", side_effect=create), patch("subprocess.run"), patch.object(basalt, "check_runtime"):
            self.assertEqual(cli.main(["engine", "pull", "basalt"]), 0)
        settings = json.loads(basalt.settings().read_text())
        self.assertEqual(settings["models"][0]["vram-reserve-mib"], 2048)
        self.assertEqual(settings["server"]["host"], "127.0.0.1")
        self.assertFalse(basalt.selected())

    def test_auto_pull_checks_runtime_before_downloading(self):
        basalt.binary().parent.mkdir(parents=True)
        basalt.binary().touch()
        failure = subprocess.CompletedProcess([], 1, "", "missing cuBLAS")
        with patch.object(config, "run_cmd", return_value=failure), patch.object(basalt, "download") as fetch:
            with self.assertRaisesRegex(ValueError, "cuBLAS"):
                basalt.pull("auto")
            fetch.assert_not_called()

    def test_checksum(self):
        path = self.home / "demo"
        part = self.home / "demo.part"
        part.write_bytes(b"bad")
        digest = hashlib.sha256(b"abc").hexdigest()
        with self.assertRaisesRegex(ValueError, "SHA-256"):
            basalt.download("unused", path, digest, 3)
        self.assertFalse(path.exists())
        part.write_bytes(b"abc")
        basalt.download("unused", path, digest, 3)
        self.assertEqual(path.read_bytes(), b"abc")

    def test_no_model_never_starts_engines(self):
        with patch.object(magnitude, "ensure_running") as mag, patch.object(engine, "switch") as switch, \
                patch.object(freehand, "ensure_web_running", return_value="local"):
            for name in ("basalt", "magnitude"):
                engine.select(name)
                cli.cmd_open(self.cfg, ["--no-model", "--no-open"])
            mag.assert_not_called()
            switch.assert_not_called()

    def test_interrupted_warmup_unloads_previously_idle_magnitude(self):
        self.fake_services()
        with patch.object(bench, "measure", side_effect=KeyboardInterrupt), patch.object(magnitude, "stop_model") as stop:
            with self.assertRaises(KeyboardInterrupt):
                engine.compare(self.cfg, None)
        stop.assert_called_once_with(self.cfg)
        self.assertEqual(self.running, {engine.MAG})

    def test_unload_during_comparison_is_blocked(self):
        with engine.lock(), patch.object(magnitude, "stop_model") as stop:
            with self.assertRaisesRegex(ValueError, "Уже выполняется"):
                engine.unload(self.cfg)
            stop.assert_not_called()

    def test_active_download_prevents_switch(self):
        self.fake_services()
        with patch.object(magnitude, "cli_models", return_value=[{"status": "downloading"}]):
            with self.assertRaisesRegex(ValueError, "скачивает"):
                engine.switch(self.cfg, "basalt")
        self.assertEqual(self.running, {engine.MAG})
        self.start.assert_not_called()

    def test_comparison_restores_basalt_on_interruption(self):
        self.fake_services()
        engine.switch(self.cfg, "basalt")
        before = freehand.read_config()
        with patch.object(bench, "measure", side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                engine.compare(self.cfg, None)
        self.assertEqual(self.running, {engine.BASE})
        self.assertTrue(basalt.selected())
        self.assertEqual(freehand.read_config(), before)

    def test_benchmark_identical_prompts_and_restore(self):
        self.fake_services()
        requests = []
        def stream(req, timeout):
            requests.append(json.loads(req.data))
            return io.BytesIO(b'data: {"choices":[{"delta":{"content":"hi"}}]}\n'
                              b'data: {"usage":{"completion_tokens":12}}\ndata: [DONE]\n')
        with patch("urllib.request.urlopen", side_effect=stream), patch.object(
            magnitude, "query_nvidia", return_value={"power_w": 100, "vram_used_mib": 8096}
        ), patch.object(magnitude, "stop_model"):
            self.assertEqual(engine.compare(self.cfg, None), 0)
        self.assertEqual(self.running, {engine.MAG})
        self.assertFalse(basalt.selected())
        self.assertEqual([r["max_tokens"] for r in requests], [16, 256, 16, 256])
        self.assertEqual(requests[1]["messages"], requests[3]["messages"])
        self.assertIn("GPU Вт", self.out.getvalue())

    def test_health_not_ready_during_load(self):
        with patch("urllib.request.urlopen", return_value=io.BytesIO(
                b'{"service":"basalt","loaded":false,"loading":true}')):
            self.assertFalse(basalt.ready())

    def test_failed_stop_aborts(self):
        with patch.object(basalt, "preflight"), patch.object(config, "run_cmd",
            return_value=subprocess.CompletedProcess([], 1, "", "busy")), patch.object(basalt, "start") as start:
            with self.assertRaisesRegex(ValueError, "busy"):
                engine.switch(self.cfg, "basalt")
            start.assert_not_called()
