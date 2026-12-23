"""Prevent accidental collisions and stale MCP references in the shipped catalog."""
import unittest
from unittest.mock import patch

from ryo import addons, menu, config, engine, mcp


class CatalogIntegrity(unittest.TestCase):
    def test_disjoint_namespaces_and_unique_server_routes(self):
        names = [name.casefold() for group in (addons.skills(), addons.servers(), addons.commands()) for name in group]
        # FreeHand uses the same slash namespace for commands and skills; ryo
        # uses one addon selection namespace for skills, commands and MCPs.
        self.assertEqual(len(names), len(set(names)))
        routes = [addons.fingerprint(spec) for spec in addons.servers().values()]
        self.assertEqual(len(routes), len(set(routes)))
        self.assertTrue(addons.OPTIONAL <= set(names))

    def test_tools_match_registry(self):
        self.assertEqual(set(addons.servers()), set(addons.EXPECTED_TOOLS))
        for server, tool_map in mcp.TOOLS.items():
            self.assertEqual(set(tool_map), addons.EXPECTED_TOOLS[server])

    def test_optional_catalog_has_menu_actions_when_engine_off(self):
        def leaves(items):
            for item in items:
                if item.children:
                    yield from leaves(item.children)
                else:
                    yield item
        with patch.object(engine, "current", return_value="off"), patch.object(config, "security_level", return_value="medium"), patch.object(config, "load_state", return_value={}):
            tree = menu.actions({"general": {}, "presets": {}})
        commands = {item.args for item in leaves(tree)}
        for name in addons.OPTIONAL:
            with self.subTest(name=name):
                self.assertIn(("fh", "addons", "install", name), commands)
                self.assertIn(("fh", "addons", "remove", name), commands)
