"""Project-owned temporary paths can be safely identified at uninstall."""
from pathlib import Path
import tempfile
import os
import unittest
from unittest.mock import patch

from ryo import config, context_mode


class TemporaryFiles(unittest.TestCase):
    def test_project_tmp_dir_is_private_and_under_cache(self):
        with tempfile.TemporaryDirectory() as home:
            with patch.object(Path, "home", return_value=Path(home)):
                root = config.temporary_dir()
                self.assertEqual(root, Path(home) / ".cache/ryo/tmp")
                self.assertTrue(root.is_dir())
                self.assertEqual(root.stat().st_mode & 0o777, 0o700)

    def test_atomic_write_has_named_staging_and_keeps_other_files(self):
        with tempfile.TemporaryDirectory() as dirname:
            root = Path(dirname)
            target = root / "example.json"
            unrelated = root / "tmp-user"
            unrelated.write_text("unchanged")
            actual = tempfile.TemporaryDirectory
            with patch.object(config.tempfile, "TemporaryDirectory", wraps=actual) as factory:
                config._write_private(target, b'{}\n')
                factory.assert_called_once_with(prefix="ryo-tmp-", dir=root)
            self.assertEqual(target.read_bytes(), b'{}\n')
            self.assertEqual(unrelated.read_text(), "unchanged")
            self.assertFalse(list(root.glob("ryo-tmp-*")))


    def test_context_index_separate_by_default_and_user_override_preserved(self):
        with tempfile.TemporaryDirectory() as home:
            with patch.object(Path, "home", return_value=Path(home)), patch.dict(os.environ, {}, clear=True):
                env = context_mode.data_environment()
                root = Path(home) / ".local/state/ryo/context-mode"
                self.assertEqual(env["CONTEXT_MODE_DATA_DIR"], str(root))
                self.assertTrue(root.is_dir())
                self.assertFalse((Path(home) / ".context-mode").exists())
            with patch.dict(os.environ, {"CONTEXT_MODE_DATA_DIR": "/custom/index"}, clear=True):
                self.assertEqual(context_mode.data_environment()["CONTEXT_MODE_DATA_DIR"], "/custom/index")


if __name__ == "__main__":
    unittest.main()
