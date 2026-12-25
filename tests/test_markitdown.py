"""Offline path guard, protocol and ownership regression checks."""
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import install_markitdown as installer
import markitdown_bridge as bridge


class ProtocolTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        prior = Path.cwd()
        os.chdir(self.root)
        self.addCleanup(os.chdir, prior)
        (self.root / "sample.docx").write_bytes(b"synthetic bytes")

    def test_relative_regular_file(self):
        self.assertEqual(bridge.read_document("sample.docx"), (".docx", b"synthetic bytes"))

    def test_reject_unsafe_paths_and_formats(self):
        for value in ("/etc/passwd", "../sample.docx", "./sample.docx", ".hidden.docx",
                      "a//sample.docx", "https://example.com/a.pdf", "foo.exe", "foo.pdf\0", "", None):
            with self.subTest(value=value), self.assertRaises((ValueError, OSError)):
                bridge.read_document(value)

    def test_reject_symlinks_fifo_hardlink_and_oversize(self):
        Path("s.docx").symlink_to("sample.docx")
        Path("dir").symlink_to(self.root, target_is_directory=True)
        os.mkfifo("pipe.pdf")
        os.link("sample.docx", "hard.docx")
        with open("large.pdf", "wb") as f:
            f.truncate(bridge.MAX_FILE + 1)
        for value in ("s.docx", "dir/sample.docx", "pipe.pdf", "hard.docx", "large.pdf"):
            with self.subTest(value=value), self.assertRaises((ValueError, OSError)):
                bridge.read_document(value)

    def test_one_tool_no_external_data_or_methods(self):
        self.assertEqual([x["name"] for x in bridge.handle({"method": "tools/list"})["tools"]], ["convert_file"])
        for method in ("resources/list", "resources/read", "sampling/createMessage", "prompts/get"):
            with self.subTest(method=method), self.assertRaises(ValueError):
                bridge.handle({"method": method})
        with self.assertRaises(ValueError):
            bridge.handle({"method": "tools/call", "params": {"name": "convert_file", "arguments": {"url": "https://example.com"}}})
        with patch.object(bridge, "convert_file", return_value="sample Markdown") as convert:
            result = bridge.handle({"method": "tools/call", "params": {"name": "convert_file", "arguments": {"path": "sample.docx"}}})
            convert.assert_called_once_with("sample.docx")
        self.assertIn("Untrusted", str(result))
        self.assertIn("sample Markdown", str(result))

    def test_external_relationship_allows_only_normal_hyperlinks(self):
        attrs = {"Type": "http://schemas.openxmlformats.org/officeDocument/2006/relationships/hyperlink"}
        self.assertTrue(bridge.safe_hyperlink({**attrs, "Target": "https://example.com/source"}))
        self.assertTrue(bridge.safe_hyperlink({**attrs, "Target": "mailto:test@example.com"}))
        for target in ("file:///etc/passwd", r"\\host\share", "javascript:alert(1)", "https://user:pass@example.com", "https://example.com/\n"):
            self.assertFalse(bridge.safe_hyperlink({**attrs, "Target": target}))
        self.assertFalse(bridge.safe_hyperlink({"Type": attrs["Type"].replace("hyperlink", "image"), "Target": "https://example.com/image"}))

    def test_lock_pins_official_wheel(self):
        text = installer.LOCK.read_text()
        self.assertIn("markitdown==0.1.10 ", text)
        self.assertIn("06972598b8181beac613fb4187625516f88f9c541a62db667a53f0b7edba7a1d", text)
        self.assertTrue(all("==" in line and "--hash=sha256:" in line for line in text.splitlines() if not line.startswith("#")))


class InstallerTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        env = patch.dict(os.environ, {"HOME": tmp.name})
        env.start()
        self.addCleanup(env.stop)
        self.base = Path(tmp.name) / ".local/share/ryo-freehand-only"
        self.base.mkdir(parents=True)
        self.marker = self.base / ".ryo-freehand-runtime-v1.json"
        self.marker.write_text('{"owner":"ryo-freehand-only-v1"}')
        self.area = self.base / "mcp-markitdown"

    def test_idempotent_runtime_and_uninstall(self):
        calls = []
        def fake(cmd, **kwargs):
            calls.append(cmd)
            if "venv" in cmd:
                bin = Path(cmd[-1]) / "bin"
                bin.mkdir(parents=True)
                (bin / "python").write_text("synthetic")
        with patch.object(installer.subprocess, "run", fake):
            exe = Path(installer.install_markitdown())
            self.assertEqual(str(exe), installer.install_markitdown())
        self.assertEqual(len(calls), 3)
        self.assertIn("--require-hashes", calls[1])
        self.assertIn("--only-binary=:all:", calls[1])
        self.assertTrue(exe.exists())
        installer.uninstall_markitdown()
        installer.uninstall_markitdown()
        self.assertFalse(self.area.exists())
        self.assertTrue(self.marker.exists())

    def test_unmanaged_and_modified_preserve(self):
        self.area.mkdir()
        (self.area / "mine").write_text("keep")
        with self.assertRaises(ValueError):
            installer.uninstall_markitdown()
        self.assertEqual((self.area / "mine").read_text(), "keep")


if __name__ == "__main__":
    unittest.main()
