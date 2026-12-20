"""Exercise the actual flag parser and model step without system installation."""
import os
import subprocess
import tempfile
import unittest
from pathlib import Path


class InstallerTest(unittest.TestCase):
    def test_model_opt_in(self):
        script = (Path(__file__).resolve().parents[1] / "install.sh").read_text()
        home = self.enterContext(tempfile.TemporaryDirectory())
        parser = script[:script.index('if [[ "$(id -u)"')]
        model = script[script.index('step "10/10'):].split('\nprintf ', 1)[0]
        stubs = """
step() { :; }
ok() { :; }
warn() { :; }
python3() { echo 100; }
ryo() { echo "called $*"; }
"""
        for args in ([], ["--skip-model"], ["--skip-comfy"], ["--with-model"],
                     ["--with-model", "--skip-model"], ["--skip-model", "--with-model"]):
            with self.subTest(args=args):
                proc = subprocess.run(["bash", "-c", parser + stubs + model, "install.sh", *args],
                                      env=dict(os.environ, HOME=home), capture_output=True, text=True, stdin=subprocess.DEVNULL)
                self.assertEqual(proc.returncode, int(len(args) == 2), proc.stderr)
                calls = [s for s in proc.stdout.splitlines() if s.startswith("called ")]
                if args == ["--with-model"]:
                    self.assertEqual(len(calls), 2)
                    self.assertTrue(calls[0].startswith("called pull AtomicChat/"))
                    self.assertEqual(calls[1], "called preset agent")
                else:
                    self.assertEqual(calls, [])
