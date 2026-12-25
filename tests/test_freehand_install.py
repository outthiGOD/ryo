"""Entry-point integration using a synthetic external CLI and offline addon fixture."""
import os
import json
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

SOURCE = Path(__file__).resolve().parents[1]
ASSET = """#!/usr/bin/env python3
from pathlib import Path
import sys, os
assert sys.argv[1] in ('install', 'uninstall', 'list')
assert Path(__file__).resolve().with_name('addons.lock.json').is_file()
if sys.argv[1] == 'install' and os.environ.get('TEST_ADDON_FAIL'):
    sys.exit(7)
with (Path.home() / 'test-addon-events').open('a') as f:
    f.write(sys.argv[1]+'\\n')
"""


class InstallTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        base = Path(self.tmp.name)
        self.root = base / "checkout with spaces"
        self.root.mkdir()
        for name in ("runtime.py", "install.sh", "uninstall.sh", "freehand-runtime.lock", "install_time.py", "mcp-time.lock",
                     "install_context.py", "context-mode.lock.json", "context_bridge.py", "document_style.py",
                     "install_markitdown.py", "markitdown-runtime.lock", "markitdown_bridge.py"):
            shutil.copy2(SOURCE / name, self.root / name)
        (self.root / "addons.py").write_text(ASSET)
        (self.root / "addons.lock.json").write_text("{}")
        self.home = base / "home"
        self.home.mkdir()
        self.external = base / "upstream" / "freehand"
        self.external.parent.mkdir()
        self.external.write_text('#!/bin/sh\nif [ "$1" = "--version" ]; then echo "freehand 0.1.6"; else printf "%s\\n" "$@"; fi\n')
        self.external.chmod(0o755)
        self.env = {**os.environ, "HOME": str(self.home),
                    "PATH": str(self.external.parent) + os.pathsep + os.environ["PATH"]}
        self.env.pop("FREEHAND_HOME", None)
        self.env.pop("XDG_STATE_HOME", None)
        self.bindir = self.home / ".local/bin"
        self.owned = self.home / ".local/share/ryo-freehand-only"
        self.profile = self.home / ".freehand" / "config.json"
        self.profile.parent.mkdir()
        self.profile.write_text('{"provider":"synthetic"}')

    def cmd(self, name, *args, ok=True, **extra):
        r = subprocess.run([str(name), *args], env={**self.env, **extra}, capture_output=True, text=True)
        self.assertEqual(r.returncode == 0, ok, r.stdout + r.stderr)
        return r

    def install(self, **kw):
        return self.cmd(self.root / "install.sh", **kw)

    def uninstall(self, **kw):
        return self.cmd(self.root / "uninstall.sh", **kw)

    def test_existing_freehand_lifecycle_no_download(self):
        self.install()
        self.install()
        self.assertFalse((self.owned / "venv").exists())
        self.assertEqual(self.cmd(self.bindir / "ryo-freehand", "--version").stdout.strip(), "freehand 0.1.6")
        self.assertEqual(self.cmd(self.bindir / "ryo-freehand", "web").stdout.strip(), "web")
        self.cmd(self.bindir / "ryo-freehand-addons", "list")
        self.assertTrue((self.bindir / "ryo-doc-style").is_symlink())
        self.uninstall()
        self.uninstall()
        self.assertTrue(self.external.is_file())
        self.assertFalse(self.owned.exists())
        self.assertFalse((self.bindir / "ryo-freehand").is_symlink())
        self.assertFalse((self.bindir / "ryo-doc-style").is_symlink())
        self.assertEqual(self.profile.read_text(), '{"provider":"synthetic"}')
        self.assertEqual((self.home / "test-addon-events").read_text().split(), ["install", "install", "list", "uninstall"])

    def test_failure_does_not_publish_aliases_and_is_retryable(self):
        self.install(ok=False, TEST_ADDON_FAIL="1")
        self.assertFalse((self.bindir / "ryo-freehand").is_symlink())
        self.install()
        self.uninstall()

    def test_conflicting_launcher_refused(self):
        self.bindir.mkdir(parents=True)
        (self.bindir / "ryo-freehand").write_text("mine")
        self.install(ok=False)
        self.assertEqual((self.bindir / "ryo-freehand").read_text(), "mine")
        self.assertFalse(self.owned.exists())

    def test_unknown_install_root_and_symlinks_refused(self):
        self.owned.mkdir(parents=True)
        (self.owned / "mine").write_text("keep")
        self.uninstall(ok=False)
        self.install(ok=False)
        self.assertEqual((self.owned / "mine").read_text(), "keep")
        self.owned.rename(self.owned.with_name("unrelated"))
        self.owned.symlink_to(self.owned.with_name("unrelated"), target_is_directory=True)
        self.uninstall(ok=False)
        self.assertTrue((self.owned / "mine").is_file())

    def test_modified_addon_asset_and_profile_mismatch_refused(self):
        self.install()
        self.uninstall(ok=False, FREEHAND_HOME=str(self.home / ".other"))
        f = self.owned / "addons.py"
        f.write_text("changed")
        self.uninstall(ok=False)
        self.install(ok=False)
        self.assertEqual(f.read_text(), "changed")
        self.assertTrue(self.external.is_file())

    def test_reinstall_after_uninstall_preserves_other_or_referenced_files(self):
        self.install()
        retained = self.owned / "extra"
        retained.write_text("user-owned")
        self.uninstall()
        self.assertEqual(retained.read_text(), "user-owned")
        self.assertFalse((self.bindir / "ryo-freehand").is_symlink())
        self.install()
        self.assertTrue((self.bindir / "ryo-freehand").is_symlink())
        retained.unlink()
        self.uninstall()
        self.assertFalse(self.owned.exists())

    def test_previous_manifest_uninstalls_with_new_entrypoint(self):
        self.install()
        state_file = self.owned / ".ryo-freehand-runtime-v1.json"
        state = json.loads(state_file.read_text())
        for new_asset in ("install_context.py", "context-mode.lock.json", "context_bridge.py", "document_style.py",
                     "install_markitdown.py", "markitdown-runtime.lock", "markitdown_bridge.py"):
            (self.owned / new_asset).unlink()
            state["assets"].pop(new_asset)
        state_file.write_text(json.dumps(state))
        doc = self.bindir / "ryo-doc-style"
        doc.unlink()
        doc.write_text("external user launcher")
        # No downgrade/upgrade writes before explicit uninstall.
        self.install(ok=False)
        self.uninstall()
        self.assertEqual(doc.read_text(), "external user launcher")
        self.assertEqual(self.profile.read_text(), '{"provider":"synthetic"}')
        self.assertTrue(self.external.is_file())
        self.assertFalse(self.owned.exists())
        doc.unlink()
        self.install()
        self.uninstall()

    def test_previous_dormant_manifest_can_install_new_assets(self):
        self.install()
        state_file = self.owned / ".ryo-freehand-runtime-v1.json"
        state = json.loads(state_file.read_text())
        for new_asset in ("install_context.py", "context-mode.lock.json", "context_bridge.py", "document_style.py",
                     "install_markitdown.py", "markitdown-runtime.lock", "markitdown_bridge.py"):
            (self.owned / new_asset).unlink()
            state["assets"].pop(new_asset)
        state_file.write_text(json.dumps(state))
        (self.bindir / "ryo-doc-style").unlink()
        foreign = self.owned / "preserve"
        foreign.write_text("user-owned")
        self.uninstall()
        self.install()
        self.assertEqual(foreign.read_text(), "user-owned")
        self.assertTrue((self.bindir / "ryo-doc-style").is_symlink())
        foreign.unlink()
        self.uninstall()
        self.assertFalse(self.owned.exists())

    def test_expanded_manifest_uninstalls_with_latest_entrypoint(self):
        self.install()
        state_file = self.owned / ".ryo-freehand-runtime-v1.json"
        state = json.loads(state_file.read_text())
        for new_asset in ("install_markitdown.py", "markitdown-runtime.lock", "markitdown_bridge.py"):
            (self.owned / new_asset).unlink()
            state["assets"].pop(new_asset)
        state_file.write_text(json.dumps(state))
        self.assertTrue((self.bindir / "ryo-doc-style").is_symlink())
        self.install(ok=False)
        self.uninstall()
        self.assertFalse((self.bindir / "ryo-doc-style").is_symlink())
        self.assertTrue(self.external.is_file())
        self.assertEqual(self.profile.read_text(), '{"provider":"synthetic"}')
        self.assertFalse(self.owned.exists())
        self.install()
        self.uninstall()

    def test_incompatible_external_refused_without_download(self):
        self.external.write_text("#!/bin/sh\necho 'freehand 0.1.0'\n")
        self.install(ok=False)
        self.assertFalse(self.owned.exists())

    def test_managed_install_pins_all_wheels_no_local_backends(self):
        lines = [s for s in (self.root / "freehand-runtime.lock").read_text().splitlines() if not s.startswith("#")]
        self.assertTrue(all("==" in s and "--hash=sha256:" in s for s in lines))
        self.assertTrue(any(s.startswith("freehand-ai==0.1.6 ") for s in lines))
        self.assertFalse(any(s.partition("==")[0] in ("torch", "magnitude", "llama-cpp-python", "comfyui")
                             for s in lines))


if __name__ == "__main__":
    unittest.main()
