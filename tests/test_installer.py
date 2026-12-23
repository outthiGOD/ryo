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
        # A file gives the installer a real BASH_SOURCE[0] on every Bash version.
        installer = Path(home) / "install.sh"
        installer.write_text(parser + stubs + model)
        for args in ([], ["--skip-model"], ["--skip-comfy"], ["--with-model"],
                     ["--with-model", "--skip-model"], ["--skip-model", "--with-model"]):
            with self.subTest(args=args):
                proc = subprocess.run(["bash", installer, *args],
                                      env=dict(os.environ, HOME=home), capture_output=True, text=True, stdin=subprocess.DEVNULL)
                self.assertEqual(proc.returncode, int(len(args) == 2), proc.stderr)
                self.assertEqual(proc.stderr.strip(), "Флаги --with-model и --skip-model несовместимы."
                                 if len(args) == 2 else "")
                calls = [s for s in proc.stdout.splitlines() if s.startswith("called ")]
                if args == ["--with-model"]:
                    self.assertEqual(len(calls), 2)
                    self.assertTrue(calls[0].startswith("called pull AtomicChat/"))
                    self.assertEqual(calls[1], "called preset agent")
                else:
                    self.assertEqual(calls, [])
