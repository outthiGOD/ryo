"""Unit tests for ryo.wrapper (tokenized URL capture + SIGTERM -> SIGINT shutdown)."""
from __future__ import annotations

import os
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path


class TestFreeHandWrapper(unittest.TestCase):
    def test_url_capture_and_graceful_sigint(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_str:
            tmp = Path(tmp_str)
            bin_dir = tmp / ".local" / "bin"
            bin_dir.mkdir(parents=True)
            marker = tmp / "graceful.txt"
            mock_fh = bin_dir / "freehand"
            mock_fh.write_text(
                f"""#!/usr/bin/env python3
import sys, time
print("Freehand 0.1.5 is at http://127.0.0.1:8123/?token=testtok999", flush=True)
try:
    while True:
        time.sleep(0.05)
except KeyboardInterrupt:
    open({str(marker)!r}, "w").write("GRACEFUL_SIGINT")
    sys.exit(0)
""",
                encoding="utf-8",
            )
            mock_fh.chmod(0o755)

            env = {
                **os.environ,
                "HOME": str(tmp),
                "PATH": f"{bin_dir}:{os.environ['PATH']}",
                "PYTHONPATH": str(Path(__file__).resolve().parents[1] / "src"),
            }
            proc = subprocess.Popen(
                [sys.executable, "-m", "ryo.wrapper"],
                env=env,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
            )
            url_file = tmp / ".local" / "state" / "ryo" / "freehand-url"
            deadline = time.time() + 5.0
            while time.time() < deadline and not url_file.is_file():
                time.sleep(0.05)

            self.assertTrue(url_file.is_file())
            self.assertEqual(url_file.read_text(encoding="utf-8").strip(), "http://127.0.0.1:8123/?token=testtok999")
            self.assertEqual(url_file.stat().st_mode & 0o777, 0o600)

            proc.send_signal(signal.SIGTERM)
            ret = proc.wait(timeout=5)
            stdout, stderr = proc.communicate(timeout=5)
            self.assertNotIn("testtok999", stdout + stderr)
            self.assertIn("Freehand 0.1.5", stdout)
            self.assertEqual(ret, 0)
            self.assertTrue(marker.is_file())
            self.assertEqual(marker.read_text(encoding="utf-8"), "GRACEFUL_SIGINT")
            self.assertFalse(url_file.exists())


if __name__ == "__main__":
    unittest.main()
