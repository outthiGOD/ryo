"""Unit tests for ryo.magnitude resilience (REL-002, FUN-011, FUN-013)."""
from __future__ import annotations

import subprocess
import unittest
from unittest import mock

from ryo import config, magnitude


class TestMagnitude(unittest.TestCase):
    def test_query_nvidia_handles_na_and_not_supported(self) -> None:
        """REL-002: nvidia-smi returning [N/A] or [Not Supported] must not crash."""
        cases = [
            "NVIDIA GeForce RTX 5070, 11000, 12227, [N/A], 42, [N/A]",
            "NVIDIA GeForce RTX 5070, 11000, [Not Supported], 45, 10, 88.5",
            "NVIDIA GeForce RTX 5070, [N/A], [N/A], [N/A], [N/A], [N/A]",
        ]
        for line in cases:
            with self.subTest(line=line):
                fake = subprocess.CompletedProcess(["nvidia-smi"], 0, line + "\n", "")
                with mock.patch.object(magnitude.shutil, "which", return_value="/usr/bin/nvidia-smi"):
                    with mock.patch.object(magnitude, "run_cmd", return_value=fake):
                        gpu = magnitude.query_nvidia()
                self.assertIsNotNone(gpu)
                assert gpu is not None
                self.assertEqual(gpu["name"], "NVIDIA GeForce RTX 5070")

    def test_is_model_loaded_no_false_positive_on_unloaded(self) -> None:
        """FUN-013: 'No models loaded' or 'unloaded' must return False."""
        fake_st = subprocess.CompletedProcess(
            ["magnitude", "status"],
            0,
            "Service: running\nModel: Qwen4-35B-A3B-Uncensored (unloaded)\nNo models loaded\n",
            "",
        )
        with mock.patch.object(magnitude, "cli_models", return_value=[]):
            with mock.patch.object(magnitude, "find_bin", return_value="/usr/bin/magnitude"):
                with mock.patch.object(magnitude, "run_cmd", return_value=fake_st):
                    self.assertFalse(magnitude.is_model_loaded("Qwen4-35B-A3B-Uncensored"))

    def test_magnitude_endpoint_parsing(self) -> None:
        """FUN-011: custom host/port from presets.toml must be respected."""
        cfg = {"general": {"magnitude_url": "http://127.0.0.1:11434/inference/v1"}}
        host, port, base = config.magnitude_endpoint(cfg)
        self.assertEqual((host, port, base), ("127.0.0.1", 11434, "http://127.0.0.1:11434/inference/v1"))


if __name__ == "__main__":
    unittest.main()
