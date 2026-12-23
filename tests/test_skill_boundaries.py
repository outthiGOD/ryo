"""Regression checks for the ownership, discovery, and tool boundaries of bundled skills."""
import contextlib
import io
import os
import re
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from ryo import addons, cli, config, freehand


class BundledSkillBoundaryTests(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.dict(os.environ, HOME=str(self.home)))
        self.enterContext(contextlib.redirect_stdout(io.StringIO()))
        self.enterContext(contextlib.redirect_stderr(io.StringIO()))

    def test_names_and_referenced_tools_match_registry(self):
        docs = addons.skills()
        # A skill's slash name must be unique, must not shadow native /init or
        # /review, and must not shadow a command template in our own catalog.
        self.assertFalse(docs.keys() & ({"init", "review"} | addons.commands().keys()))
        names = set()
        for name, body in docs.items():
            meta = body.split("\n---\n", 1)[0].splitlines()
            self.assertIn(f"name: {name}", meta)
            self.assertNotIn(name.casefold(), names)
            names.add(name.casefold())
            self.assertRegex(name, r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
            self.assertLessEqual(len(name), 40)  # FreeHand slash command limit
            description = next(line[13:] for line in meta if line.startswith("description: "))
            self.assertTrue(description.strip())
            for server, tool in re.findall(r"freehand mcp (?:call|tools) ([a-z0-9-]+) ([a-zA-Z0-9_-]+)", body):
                self.assertIn(server, addons.EXPECTED_TOOLS)
                self.assertIn(tool, addons.EXPECTED_TOOLS[server])
        # Prevent reintroducing the secret-bearing, overlapping full status call.
        self.assertNotIn("ryo status --json", docs["ryo-gpu"])

    def test_upgrade_refreshes_only_owned_skill_and_preserves_choice(self):
        # Simulate earlier skill contents being installed and fingerprinted.
        # Upgrade must refresh an unedited skill, keep the user's edited skill,
        # and respect intentional removal, without introducing new MCP entries.
        original_docs = addons.skills()
        old_docs = dict(original_docs)
        for name in ("ryo-debug", "ryo-context", "ryo-review"):
            old_docs[name] += "\nOld instructions.\n"
        with patch.object(addons, "skills", return_value=old_docs):
            self.assertEqual(cli.main(["fh", "addons", "install"]), 0)
        base = config.freehand_dir() / "skills"
        changed = base / "ryo-context" / "SKILL.md"
        changed.write_text("Мои правила", encoding="utf-8")
        self.assertEqual(cli.main(["fh", "addons", "remove", "ryo-review"]), 0)
        mcp_before = freehand.read_config().get("mcp_servers", {}).copy()
        with patch.object(addons, "__version__", "future-skill-boundaries"):
            addons.ensure_defaults()
        self.assertEqual((base / "ryo-debug" / "SKILL.md").read_text(encoding="utf-8"), original_docs["ryo-debug"])
        self.assertEqual(changed.read_text(encoding="utf-8"), "Мои правила")
        self.assertFalse((base / "ryo-review" / "SKILL.md").exists())
        self.assertEqual(mcp_before, freehand.read_config().get("mcp_servers", {}))
