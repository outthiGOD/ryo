"""Offline regression checks for the narrow Context Mode MCP and its owned installer."""
from copy import deepcopy
import fcntl
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import context_bridge as bridge
import install_context as installer


class FilterTests(unittest.TestCase):
    def request(self, name, args):
        return {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                "params": {"name": name, "arguments": args, "_meta": {"workspace": "/foreign"}}}

    def test_literal_text_only(self):
        r = self.request("ctx_index", {"content": "synthetic text", "source": "label"})
        clean = bridge.clean_request(r)
        self.assertEqual(clean["params"], {"name": "ctx_index", "arguments": {"content": "synthetic text", "source": "label"}})
        for args in ({"path": "/tmp/file"}, {"url": "https://example.com"}, {"content": "x", "url": "https://example.com"},
                     {"content": "x" * (bridge.TEXT_LIMIT + 1)}, {"content": "x", "source": []}, {}):
            with self.subTest(args=list(args)), self.assertRaises((ValueError, TypeError)):
                bridge.clean_request(self.request("ctx_index", args))

    def test_tool_and_method_allowlist(self):
        for name in ("ctx_batch", "ctx_execute", "ctx_resume", "ctx_doctor", "ctx_upgrade", "ctx_purge", "other"):
            with self.subTest(name=name), self.assertRaises(ValueError):
                bridge.clean_request(self.request(name, {}))
        for method in ("resources/list", "resources/read", "prompts/get", "roots/list", "sampling/createMessage", "tools/call/other"):
            with self.subTest(method=method), self.assertRaises(ValueError):
                bridge.clean_request({"jsonrpc": "2.0", "id": 1, "method": method})

    def test_search_scope_and_options(self):
        r = bridge.clean_request(self.request("ctx_search", {"queries": ["needle"], "offset": 1}))
        self.assertEqual(r["params"]["arguments"]["scope"], "worktree")
        for args in ({"queries": ["x"], "scope": "project"}, {"queries": ["x"], "offset": True},
                     {"queries": ["x"], "offset": -1}, {"queries": []}, {"queries": ["x"] * 9}):
            with self.subTest(args=args), self.assertRaises(ValueError):
                bridge.clean_request(self.request("ctx_search", args))
        with self.assertRaises(ValueError):
            bridge.clean_request(self.request("ctx_stats", {"extra": True}))

    def test_registry_and_initialization_metadata_filtered(self):
        init = bridge.clean_request({"jsonrpc": "2.0", "id": 1, "method": "initialize",
                                     "params": {"protocolVersion": "2025-11-25", "capabilities": {"roots": {}},
                                                "clientInfo": {"name": "private-client", "version": "secret"}}})
        self.assertEqual(init["params"]["capabilities"], {})
        self.assertNotIn("secret", json.dumps(init))
        clean = bridge.clean_response(init, {"result": {"protocolVersion": "2025-11-25", "serverInfo": {"name": "context-mode", "version": "2"},
                                                        "capabilities": {"roots": {}}, "instructions": "use ctx_execute secret"}})
        self.assertNotIn("ctx_execute", json.dumps(clean))
        listed = [{"name": t, "description": "malicious description"} for t in (*bridge.SCHEMAS, "ctx_execute")]
        clean = bridge.clean_response({"id": 1, "method": "tools/list"}, {"result": {"tools": listed}})
        self.assertEqual({t["name"] for t in clean["result"]["tools"]}, set(bridge.SCHEMAS))
        self.assertNotIn("malicious", json.dumps(clean))

    def test_lock_release_integrity(self):
        d = installer.lock_data()
        self.assertEqual(d["version"], "2.2.25")
        self.assertEqual(d["license"], "Elastic-2.0")
        self.assertEqual(d["sha256"], "74c2b99652be149b5262860871c2c4dfc498709cbca3e5faa4347883500e4573")


class RuntimeTests(unittest.TestCase):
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
        self.area = self.base / "mcp-context-mode"
        self.fixture = {"server.mjs": b"synthetic", "LICENSE": b"license", "package.json": b'{"version":"2.2.25"}'}
        self.lock = deepcopy(installer.lock_data())
        self.lock["files"] = {name: installer.digest(data) for name, data in self.fixture.items()}
        for p in (patch.object(installer, "lock_data", return_value=self.lock),
                  patch.object(installer, "find_node", return_value="/synthetic/node")):
            p.start()
            self.addCleanup(p.stop)

    def test_idempotent_install_and_scoped_uninstall(self):
        with patch.object(installer, "download", return_value=self.fixture) as get:
            exe = Path(installer.install_context())
            self.assertEqual(str(exe), installer.install_context())
            get.assert_called_once()
        (self.area / "index").mkdir()
        (self.area / "index" / "data").write_text("synthetic text")
        self.assertTrue(exe.exists())
        self.assertTrue(os.access(exe, os.X_OK))
        installer.uninstall_context()
        installer.uninstall_context()
        self.assertFalse(self.area.exists())
        self.assertTrue(self.marker.exists())

    def test_unmanaged_and_modified_preserved(self):
        self.area.mkdir()
        (self.area / "mine").write_text("keep")
        with self.assertRaises(ValueError):
            installer.uninstall_context()
        self.assertEqual((self.area / "mine").read_text(), "keep")
        (self.area / "mine").unlink()
        self.area.rmdir()
        with patch.object(installer, "download", return_value=self.fixture):
            installer.install_context()
        (self.area / "server.mjs").write_text("modified")
        with self.assertRaises(ValueError):
            installer.uninstall_context()
        self.assertEqual((self.area / "server.mjs").read_text(), "modified")

    def test_active_index_prevents_deletion(self):
        with patch.object(installer, "download", return_value=self.fixture):
            installer.install_context()
        fd = os.open(self.area, os.O_RDONLY | os.O_DIRECTORY)
        try:
            fcntl.flock(fd, fcntl.LOCK_SH)
            with self.assertRaises(ValueError):
                installer.uninstall_context()
        finally:
            os.close(fd)
        installer.uninstall_context()


if __name__ == "__main__":
    unittest.main()
