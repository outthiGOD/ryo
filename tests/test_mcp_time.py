"""Ownership and idempotence of the opt-in MCP service, without any downloads."""
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import install_time as m


class TimeTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        home = Path(tmp.name)
        env = patch.dict(os.environ, {"HOME": str(home)})
        env.start()
        self.addCleanup(env.stop)
        self.base = home / ".local/share/ryo-freehand-only"
        self.base.mkdir(parents=True)
        self.marker = self.base / ".ryo-freehand-runtime-v1.json"
        self.marker.write_text('{"owner":"ryo-freehand-only-v1"}')
        self.area = self.base / "mcp-time"

    def test_locked_wheel_and_idempotent(self):
        calls = []
        def fake(cmd, **kwargs):
            calls.append(cmd)
            if "venv" in cmd:
                bin = Path(cmd[-1]) / "bin"
                bin.mkdir(parents=True)
                exe = bin / "mcp-server-time"
                exe.write_text("#!/bin/sh\n")
                exe.chmod(0o700)
        with patch.object(m.subprocess, "run", fake):
            exe = Path(m.install_time())
            self.assertEqual(str(exe), m.install_time())
        self.assertEqual(len(calls), 2)
        self.assertIn("--require-hashes", calls[1])
        self.assertIn("--only-binary=:all:", calls[1])
        self.assertIn("d640d8985bcc3611d0e56e68adc066739254316e20b5976e2463c43f9e96d547", m.LOCK.read_text())
        m.uninstall_time()
        m.uninstall_time()
        self.assertFalse(exe.exists())
        self.assertTrue(self.marker.is_file())

    def test_unmanaged_and_symlink_directories_preserved(self):
        self.area.mkdir()
        (self.area / "mine").write_text("keep")
        with self.assertRaises(ValueError):
            m.uninstall_time()
        self.assertEqual((self.area / "mine").read_text(), "keep")
        elsewhere = self.base / "other"
        self.area.rename(elsewhere)
        self.area.symlink_to(elsewhere, target_is_directory=True)
        with self.assertRaises(ValueError):
            m.uninstall_time()
        self.assertTrue((elsewhere / "mine").is_file())

    def test_refuses_unrelated_parent(self):
        self.marker.unlink()
        with self.assertRaises(ValueError):
            m.install_time()
        self.assertFalse(self.area.exists())

    def test_preserves_unexpected_content(self):
        self.area.mkdir()
        (self.area / ".owner").write_text(m.OWNER)
        (self.area / "mine").write_text("mine")
        with self.assertRaises(ValueError):
            m.uninstall_time()
        self.assertTrue((self.area / "mine").exists())
