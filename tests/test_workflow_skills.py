"""Exercise the shipped Markdown skills through the same CLI used by the menu."""
import contextlib
import io
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from ryo import addons, cli, config, freehand, uninstall


WORKFLOW_SKILLS = ("ryo-config-merge", "ryo-release-notes", "ryo-table-check")


class WorkflowSkillTests(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.dict(os.environ, HOME=str(self.home)))
        self.stdout = self.enterContext(contextlib.redirect_stdout(io.StringIO()))
        self.root = config.freehand_dir() / "skills"

    def test_individual_install_discovery_and_remove(self):
        for name in WORKFLOW_SKILLS:
            with self.subTest(name=name):
                self.assertEqual(cli.main(["fh", "addons", "install", name]), 0)
                path = self.root / name / "SKILL.md"
                text = path.read_text(encoding="utf-8")
                self.assertEqual(text, addons.skills()[name])
                meta, body = text.removeprefix("---\n").split("\n---\n", 1)
                title, desc = meta.splitlines()
                self.assertEqual(title, "name: " + name)
                self.assertTrue(desc.startswith("description: ") and desc[13:].strip())
                self.assertTrue(body.strip())
                self.assertIn(name, addons.read_state()["owned"])
                self.assertEqual(cli.main(["fh", "addons", "list"]), 0)
                self.assertIn(f"{name}: установлено", self.stdout.getvalue())
                self.assertEqual(cli.main(["fh", "addons", "remove", name]), 0)
                self.assertFalse(path.exists())

    def test_uninstall_preserves_user_copy_and_external_profile(self):
        profile = {"active_connection": "external", "mcp_servers": {"personal": {"command": "custom"}}}
        config.freehand_dir().mkdir()
        freehand.write_config(profile)
        for name in WORKFLOW_SKILLS:
            self.assertEqual(cli.main(["fh", "addons", "install", name]), 0)
        edited = self.root / WORKFLOW_SKILLS[0] / "SKILL.md"
        edited.write_text("Моя версия навыка", encoding="utf-8")
        uninstall.clean_integration(self.home)
        self.assertEqual(edited.read_text(encoding="utf-8"), "Моя версия навыка")
        for name in WORKFLOW_SKILLS[1:]:
            self.assertFalse((self.root / name).exists())
        self.assertEqual(freehand.read_config(), profile)
