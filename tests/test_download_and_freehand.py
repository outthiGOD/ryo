"""Unit tests for ryo.magnitude download progress tracking and ryo.cli cmd_freehand separation."""
from __future__ import annotations

import io
import os
import shutil
import subprocess
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

from ryo import cli, config, magnitude, systemd


class TestDownloadProgress(unittest.TestCase):
    def setUp(self) -> None:
        self._old_home = os.environ.get("HOME")
        self._tmp = Path(tempfile.mkdtemp())
        os.environ["HOME"] = str(self._tmp)

    def tearDown(self) -> None:
        if self._old_home is not None:
            os.environ["HOME"] = self._old_home
        shutil.rmtree(self._tmp, ignore_errors=True)

    def _write_model_files(self, names_sizes: dict[str, int]) -> Path:
        mdir = Path(self._tmp) / ".magnitude" / "models"
        mdir.mkdir(parents=True, exist_ok=True)
        for name, size in names_sizes.items():
            f = mdir / name
            with f.open("wb") as fh:
                fh.write(b"x")
                fh.truncate(size)  # sparse file: no memory blow-up on multi-GB sizes
        return mdir

    def test_disk_scan_and_percent(self) -> None:
        self._write_model_files(
            {
                "Qwen4-35B-A3B-Uncensored-AD-IQ3_S-00001-of-00002.gguf": 2_000_000,
                "Qwen4-35B-A3B-Uncensored-AD-IQ3_S-00002-of-00002.gguf": 500_000,
            }
        )
        entry = {
            "id": "hf:AtomicChat/Qwen4-35B-A3B-Uncensored-GGUF/Qwen4-35B-A3B-Uncensored-AD-IQ3_S-00001-of-00002.gguf",
            "status": "downloading",
            "sizeBytes": 10_000_000,
            "progressPercent": 25,
        }
        with mock.patch.object(magnitude, "cli_models", return_value=[entry]):
            prog = magnitude.download_progress("AtomicChat/Qwen4-35B-A3B-Uncensored-GGUF:AD-IQ3_S")
        self.assertEqual(prog["state"], "downloading")
        self.assertEqual(prog["downloaded"], 2_500_000)
        self.assertEqual(prog["total"], 10_000_000)
        self.assertEqual(prog["percent"], 25.0)

    def test_ready_state_when_complete(self) -> None:
        self._write_model_files({"Qwen4-35B-A3B-Uncensored-AD-IQ3_S-00001-of-00002.gguf": 5_000_000})
        entry = {
            "id": "hf:AtomicChat/Qwen4-35B-A3B-Uncensored-GGUF/Qwen4-35B-A3B-Uncensored-AD-IQ3_S-00001-of-00002.gguf",
            "status": "ready",
            "sizeBytes": 5_000_000,
        }
        with mock.patch.object(magnitude, "cli_models", return_value=[entry]):
            prog = magnitude.download_progress("Qwen4-35B-A3B-Uncensored-AD-IQ3_S-00001-of-00002.gguf")
        self.assertEqual(prog["state"], "ready")

    def test_download_state_wrapper_and_unknown(self) -> None:
        with mock.patch.object(magnitude, "cli_models", return_value=[]):
            self.assertIsNone(magnitude.download_state("nonexistent-model"))
        entry = {"id": "hf:x/SomeModel-GGUF/file.gguf", "status": "downloading"}
        with mock.patch.object(magnitude, "cli_models", return_value=[entry]):
            self.assertEqual(magnitude.download_state("SomeModel"), "downloading")

    def test_companion_file_gap_never_stuck_downloading(self) -> None:
        """
        Regression: model shards fully on disk (31.1 GB) while total counts projector+drafter
        (32.8 GB) under filenames the disk scan cannot see -> size math says 94.8% forever.
        State must come from explicit signals only: a done model stays 'ready'.
        """
        self._write_model_files(
            {"Qwen4-35B-A3B-Uncensored-AD-IQ3_S-00001-of-00002.gguf": 15_000_000_000,
             "Qwen4-35B-A3B-Uncensored-AD-IQ3_S-00002-of-00002.gguf": 16_100_000_000}
        )
        entry = {
            "id": "hf:AtomicChat/Qwen4-35B-A3B-Uncensored-GGUF/Qwen4-35B-A3B-Uncensored-AD-IQ3_S-00001-of-00002.gguf",
            "status": "ready",
            "sizeBytes": 35_200_000_000,
        }
        with mock.patch.object(magnitude, "cli_models", return_value=[entry]):
            prog = magnitude.download_progress("Qwen4-35B-A3B-Uncensored-AD-IQ3_S-00001-of-00002.gguf")
        self.assertEqual(prog["state"], "ready")

        # Without a status or a confirmed installation, disk math cannot prove readiness.
        entry2 = {"id": entry["id"], "sizeBytes": 35_200_000_000}
        with mock.patch.object(magnitude, "cli_models", return_value=[entry2]):
            prog2 = magnitude.download_progress("Qwen4-35B-A3B-Uncensored-AD-IQ3_S-00001-of-00002.gguf")
        self.assertEqual(prog2["state"], "unknown")

    def test_listed_model_is_not_proof_of_installation(self) -> None:
        for extra in ({}, {"acquisitionState": {"_tag": "NotInstalled"}},
                      {"acquisitionState": {"_tag": "Failed"}}, {"status": "unrecognized"}):
            with self.subTest(extra=extra), mock.patch.object(
                magnitude, "cli_models", return_value=[{"id": "example", **extra}]
            ), mock.patch.object(magnitude, "_show_progress", return_value={}), mock.patch.object(
                magnitude, "_disk_downloaded_bytes", return_value=2000
            ):
                self.assertIsNone(magnitude.download_state("example"))

    def test_explicit_legacy_installation_remains_ready(self) -> None:
        for extra in ({"loaded": True}, {"status": "installed"}, {"status": "downloaded"}):
            with self.subTest(extra=extra), mock.patch.object(
                magnitude, "cli_models", return_value=[{"id": "example", **extra}]
            ), mock.patch.object(magnitude, "_show_progress", return_value={}), mock.patch.object(
                magnitude, "_disk_downloaded_bytes", return_value=None
            ):
                self.assertEqual(magnitude.download_state("example"), "ready")

    def test_done_words_win_over_busy_words(self) -> None:
        self.assertEqual(magnitude._state_from_signals("Download complete"), "ready")
        self.assertEqual(magnitude._state_from_signals("downloading shard 2"), "downloading")
        self.assertIsNone(magnitude._state_from_signals(""))

    def test_show_progress_parser(self) -> None:
        text = (
            "Model ID: hf:AtomicChat/Qwen4-35B-A3B-Uncensored-GGUF/x.gguf\n"
            "x-00001.gguf  10.5 GiB / 15.2 GiB  69%\n"
            "x-00002.gguf  8.0 GiB / 8.0 GiB  100%\n"
            "vision-projector.gguf  899 MB / 899 MB  100%\n"
            "drafter.gguf  100 MB / 790 MB  13%\n"
            "Downloading…\n"
        )
        fake = subprocess.CompletedProcess(["magnitude"], 0, text, "")
        with mock.patch.object(magnitude, "find_bin", return_value="/usr/bin/magnitude"):
            with mock.patch.object(magnitude, "run_cmd", return_value=fake):
                out = magnitude._show_progress("AtomicChat/Qwen4-35B-A3B-Uncensored-GGUF:AD-IQ3_S")
        self.assertEqual(out["state"], "downloading")
        expected_total = 23.2 * 1024**3 + 1689 * 1024**2  # 15.2+8.0 GiB + 899+790 MB
        self.assertAlmostEqual(out["total"], expected_total, delta=0.01 * expected_total)
        self.assertLess(out["downloaded"], out["total"])
        expected_pct = 100.0 * out["downloaded"] / out["total"]
        self.assertAlmostEqual(out["percent"], expected_pct, delta=0.01)
        self.assertGreater(out["percent"], 70.0)
        self.assertLess(out["percent"], 95.0)

        done_text = "x.gguf 31.1 GB / 31.1 GB 100%\nDownload complete\n"
        fake2 = subprocess.CompletedProcess(["magnitude"], 0, done_text, "")
        with mock.patch.object(magnitude, "find_bin", return_value="/usr/bin/magnitude"):
            with mock.patch.object(magnitude, "run_cmd", return_value=fake2):
                out2 = magnitude._show_progress("SomeModel")
        self.assertEqual(out2["state"], "ready")

    def test_await_download_with_bar_returns_true_when_ready(self) -> None:
        with mock.patch.object(magnitude, "download_progress", return_value={"state": "ready", "downloaded": 1, "total": 1, "percent": 100.0}):
            self.assertTrue(cli.await_download_with_bar("SomeModel"))

    def test_pull_notifies_only_on_confirmed_completion(self) -> None:
        for state in ("unknown", "ready"):
            with self.subTest(state=state), redirect_stdout(io.StringIO()), (
                mock.patch.object(cli, "system_resources", return_value={"disk_free_gb": 50})
            ), mock.patch.object(magnitude, "ensure_running"), mock.patch.object(
                magnitude, "mag_bin", return_value="magnitude"
            ), mock.patch.object(cli, "run_cmd", return_value=subprocess.CompletedProcess([], 0)), mock.patch.object(
                magnitude, "download_progress", return_value={"state": state}
            ) as progress, mock.patch.object(cli.notify, "send") as send:
                self.assertEqual(cli.cmd_pull({}, ["example"]), 0)
                progress.assert_called_once_with("example")
                self.assertEqual(send.call_count, int(state == "ready"))

    def test_ctrl_c_in_progress_bar_does_not_raise(self) -> None:
        """Ctrl-C inside the progress loop must return False (not raise KeyboardInterrupt)."""
        downloading = {"state": "downloading", "downloaded": 100, "total": 1000, "percent": 10.0}
        with mock.patch.object(
            magnitude,
            "download_progress",
            side_effect=[downloading, downloading, KeyboardInterrupt()],
        ):
            with redirect_stdout(io.StringIO()):
                self.assertFalse(cli.await_download_with_bar("SomeModel", poll_s=0.01))

    def test_main_returns_130_on_keyboard_interrupt(self) -> None:
        """Global Ctrl-C guard: no traceback, clean exit code 130."""
        with mock.patch.object(cli, "_main_impl", side_effect=KeyboardInterrupt()):
            with mock.patch.dict(os.environ, {"RYO_NO_NOTIFY": "1"}):
                self.assertEqual(cli.main([]), 130)


class TestFreeHandSeparation(unittest.TestCase):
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

    def test_freehand_stop_does_not_touch_model(self) -> None:
        """ryo freehand stop must stop ONLY the freehand service — never unload the model."""
        calls: list[list[str]] = []
        fake_stop = mock.MagicMock(side_effect=lambda unit: calls.append(["stop", unit]))
        with mock.patch.object(systemd, "is_active", return_value=True):
            with mock.patch.object(systemd, "stop", fake_stop):
                with mock.patch.object(cli.magnitude, "stop_model", side_effect=lambda *a, **k: calls.append(["stop_model"])):
                    with mock.patch.dict(os.environ, {"RYO_NO_NOTIFY": "1"}):
                        buf = io.StringIO()
                        with redirect_stdout(buf):
                            rc = cli.main(["freehand", "stop"])
        self.assertEqual(rc, 0)
        self.assertEqual(calls, [["stop", "ryo-freehand.service"]])

    def test_freehand_open_never_loads_model_or_stops_comfy(self) -> None:
        """ryo freehand open must not load models and must not touch ComfyUI."""
        calls: list[str] = []
        fake_url = "http://127.0.0.1:8123/?token=t"
        with mock.patch.object(cli.systemd, "is_active", return_value=False):
            with mock.patch.object(cli.freehand, "ensure_web_running", return_value=fake_url):
                with mock.patch.object(cli.magnitude, "ensure_running", side_effect=lambda *a: calls.append("ensure_magnitude")):
                    with mock.patch.object(cli, "stop_comfy_if_running", side_effect=lambda: calls.append("stop_comfy")):
                        with mock.patch.object(cli, "magnitude_load_model", side_effect=lambda *a, **k: calls.append("load_model")):
                            with mock.patch.object(cli, "open_url"):
                                with mock.patch.dict(os.environ, {"RYO_NO_NOTIFY": "1"}):
                                    buf = io.StringIO()
                                    with redirect_stdout(buf):
                                        rc = cli.main(["freehand", "open"])
        self.assertEqual(rc, 0)
        self.assertNotIn("stop_comfy", calls)
        self.assertNotIn("load_model", calls)
        self.assertIn("http://127.0.0.1:8123/?token=t", buf.getvalue())

    def test_unknown_freehand_action_returns_error(self) -> None:
        err_buf = io.StringIO()
        from contextlib import redirect_stderr

        with redirect_stderr(err_buf):
            rc = cli.main(["freehand", "frobnicate"])
        self.assertEqual(rc, 1)
        self.assertIn("Неизвестное действие", err_buf.getvalue())


if __name__ == "__main__":
    unittest.main()
