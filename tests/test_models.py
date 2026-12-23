"""Unit tests for ryo.models inventory and delete flow (models list / models rm)."""
from __future__ import annotations

import io
import os
import shutil
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

from ryo import cli, magnitude


class TestModelsInventory(unittest.TestCase):
    def setUp(self) -> None:
        self._old_home = os.environ.get("HOME")
        self._tmp = Path(tempfile.mkdtemp())
        os.environ["HOME"] = str(self._tmp)

    def tearDown(self) -> None:
        if self._old_home is not None:
            os.environ["HOME"] = self._old_home
        shutil.rmtree(self._tmp, ignore_errors=True)

    def _write_files(self, names_sizes: dict[str, int]) -> None:
        mdir = Path(self._tmp) / ".magnitude" / "models"
        mdir.mkdir(parents=True, exist_ok=True)
        for name, size in names_sizes.items():
            (mdir / name).write_bytes(b"x" * size)

    def test_inventory_merges_disk_and_json(self) -> None:
        self._write_files(
            {
                "Qwen4-35B-A3B-Uncensored-AD-IQ3_S-00001-of-00002.gguf": 3_000_000,
                "Qwen4-35B-A3B-Uncensored-AD-IQ3_S-00002-of-00002.gguf": 1_000_000,
            }
        )
        entries = [
            {
                "id": "hf:AtomicChat/Qwen4-35B-A3B-Uncensored-GGUF/Qwen4-35B-A3B-Uncensored-AD-IQ3_S-00001-of-00002.gguf",
                "status": "ready",
                "sizeBytes": 4_000_000,
                "loaded": True,
            },
        ]
        with mock.patch.object(magnitude, "cli_models", return_value=entries):
            inv = magnitude.models_inventory()
        self.assertEqual(len(inv), 1)
        self.assertTrue(inv[0]["loaded"])
        self.assertEqual(inv[0]["state"], "loaded")
        self.assertEqual(inv[0]["downloaded"], 4_000_000)
        self.assertEqual(inv[0]["total"], 4_000_000)

    def test_inventory_skips_disk_when_cli_reports_transfers(self) -> None:
        entries = [
            {"modelId": "first", "acquisitionState": {"_tag": "Installed", "installation": {"installedBytes": 91}}},
            {"modelId": "second", "acquisitionState": {"_tag": "Installing", "progress": {"completedBytes": 0}}},
        ]
        with mock.patch.object(magnitude, "cli_models", return_value=entries), mock.patch.object(
            magnitude, "magnitude_models_dir"
        ) as directory:
            inv = magnitude.models_inventory()
        self.assertEqual([row["downloaded"] for row in inv], [91, 0])
        directory.assert_not_called()

    def test_inventory_counts_overlapping_matches_once_per_file_and_model(self) -> None:
        self._write_files({"prefix-ALPHA-beta-alpha.gguf": 11, "beta.gguf": 7, "other.bin": 5})
        entries = [
            {"id": "hf:alpha/beta"},
            {"id": "alpha-beta"},
            {"id": "beta", "acquisitionState": {"_tag": "Installed", "installation": {"installedBytes": 91}}},
            {"id": "lpha"},
            {"id": "missing"},
        ]
        with mock.patch.object(magnitude, "cli_models", return_value=entries):
            inv = magnitude.models_inventory()
        self.assertEqual([row["id"] for row in inv], [m["id"] for m in entries])
        self.assertEqual([row["downloaded"] for row in inv], [18, 11, 91, 11, None])

    def test_inventory_skips_unrelated_files_before_stat(self) -> None:
        entries = [{"id": f"model-{i:04d}"} for i in range(100)]
        unrelated = mock.Mock()
        unrelated.name = "other.bin"
        with mock.patch.object(magnitude, "cli_models", return_value=entries), mock.patch.object(
            magnitude, "magnitude_models_dir"
        ) as directory:
            directory.return_value.rglob.return_value = [unrelated]
            inv = magnitude.models_inventory()
        self.assertEqual(len(inv), len(entries))
        directory.return_value.rglob.assert_called_once_with("*")
        unrelated.stat.assert_not_called()

    def test_inventory_downloading_state(self) -> None:
        self._write_files({"Qwen4-35B-A3B-Uncensored-AD-IQ3_S-00001-of-00002.gguf": 1_000_000})
        entries = [
            {
                "id": "hf:AtomicChat/Qwen4-35B-A3B-Uncensored-GGUF/Qwen4-35B-A3B-Uncensored-AD-IQ3_S-00001-of-00002.gguf",
                "status": "downloading",
                "sizeBytes": 10_000_000,
            }
        ]
        with mock.patch.object(magnitude, "cli_models", return_value=entries):
            inv = magnitude.models_inventory()
        self.assertEqual(inv[0]["state"], "downloading")


class TestModelsCommands(unittest.TestCase):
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

    def _fake_inventory(self):
        return [
            {
                "id": "hf:AtomicChat/Qwen4-35B-A3B-Uncensored-GGUF/file.gguf",
                "loaded": False,
                "state": "ready",
                "downloaded": 30_000_000_000,
                "total": 31_000_000_000,
            }
        ]

    def test_models_rm_with_yes_calls_magnitude_rm(self) -> None:
        calls: list[list[str]] = []
        fake_run = mock.MagicMock(
            side_effect=lambda args, **kw: calls.append(args) or __import__("subprocess").CompletedProcess(args, 0, "removed", "")
        )
        with mock.patch.object(cli.magnitude, "ensure_running"):
            with mock.patch.object(cli.magnitude, "models_inventory", return_value=self._fake_inventory()):
                with mock.patch.object(cli.magnitude, "stop_model"):
                    with mock.patch.object(cli.magnitude, "mag_bin", return_value="magnitude"):
                        with mock.patch.object(cli, "run_cmd", fake_run):
                            with mock.patch.dict(os.environ, {"RYO_NO_NOTIFY": "1"}):
                                buf = io.StringIO()
                                with redirect_stdout(buf):
                                    rc = cli.main(["models", "rm", "hf:AtomicChat/Qwen4-35B-A3B-Uncensored-GGUF/file.gguf", "--yes"])
        self.assertEqual(rc, 0)
        self.assertEqual(calls, [["magnitude", "models", "rm", "hf:AtomicChat/Qwen4-35B-A3B-Uncensored-GGUF/file.gguf"]])
        self.assertIn("удалена", buf.getvalue())

    def test_models_rm_cancelled_without_confirmation(self) -> None:
        calls: list[list[str]] = []
        fake_run = mock.MagicMock(side_effect=lambda args, **kw: calls.append(args))
        with mock.patch.object(cli.magnitude, "ensure_running"):
            with mock.patch.object(cli.magnitude, "models_inventory", return_value=self._fake_inventory()):
                with mock.patch.object(cli, "run_cmd", fake_run):
                    with mock.patch.object(cli, "_confirm", return_value=False):
                        with mock.patch.dict(os.environ, {"RYO_NO_NOTIFY": "1"}):
                            buf = io.StringIO()
                            with redirect_stdout(buf):
                                rc = cli.main(["models", "rm", "hf:AtomicChat/Qwen4-35B-A3B-Uncensored-GGUF/file.gguf"])
        self.assertEqual(rc, 0)
        self.assertEqual(calls, [])
        self.assertIn("Отменено", buf.getvalue())

    def test_models_rm_unknown_model_errors(self) -> None:
        with mock.patch.object(cli.magnitude, "ensure_running"):
            with mock.patch.object(cli.magnitude, "models_inventory", return_value=self._fake_inventory()):
                err_buf = io.StringIO()
                with redirect_stderr(err_buf):
                    rc = cli.main(["models", "rm", "nonexistent-model", "--yes"])
        self.assertEqual(rc, 1)
        self.assertIn("не найдена", err_buf.getvalue())

    def test_models_list_shows_sizes(self) -> None:
        with mock.patch.object(cli.magnitude, "models_inventory", return_value=self._fake_inventory()):
            buf = io.StringIO()
            with redirect_stdout(buf):
                rc = cli.main(["models", "list"])
        self.assertEqual(rc, 0)
        out = buf.getvalue()
        self.assertIn("Qwen4-35B-A3B-Uncensored", out)
        self.assertIn("готова", out)


if __name__ == "__main__":
    unittest.main()
