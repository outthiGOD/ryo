import io
import os
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest.mock import patch

from ryo import cli, config, guard


class SecurityLevels(unittest.TestCase):
    def setUp(self):
        home = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.dict(os.environ, HOME=home))
        self.output = self.enterContext(redirect_stdout(io.StringIO()))
        self.enterContext(redirect_stderr(io.StringIO()))

    def test_cli_persistence_and_validation(self):
        self.assertEqual(config.security_level(), "medium")
        self.assertEqual(cli.main(["fh", "security", "low"]), 0)
        self.assertNotEqual(cli.main(["fh", "security", "off"]), 0)
        self.output.truncate(0)
        self.output.seek(0)
        self.assertEqual(cli.main(["freehand", "security"]), 0)
        self.assertIn("низкий (low)", self.output.getvalue())

    def test_live_switch(self):
        for level in config.SECURITY_LEVELS:
            config.set_security_level(level)
            with self.subTest(level=level):
                self.assertIsNone(guard.check_command("ls -la"))
                self.assertEqual(guard.check_command("shutdown now") is None, level == "low")
                self.assertEqual(guard.check_command("git status") is None, level != "high")
                for cmd in ("bash -c 'sudo rm -rf /'", "mkfs.ext4 /dev/sda",
                            "ryo fh security low", "echo low > ~/.config/ryo/security-level"):
                    self.assertIsNotNone(guard.check_command(cmd), cmd)

    def test_invalid_file_uses_high(self):
        config.set_security_level("low")
        (config.config_dir() / "security-level").write_bytes(b"\xff")
        self.assertEqual(config.security_level(), "high")
        for cmd in ("sudo ls", "ls > file", "pwd; ls", "ls $(pwd)", "ls | bash"):
            self.assertIsNotNone(guard.check_command(cmd), cmd)

    def test_internal_error_blocks(self):
        with patch.object(guard, "check_command", side_effect=RuntimeError):
            self.assertEqual(guard.main(["--test", "pwd"]), 1)
