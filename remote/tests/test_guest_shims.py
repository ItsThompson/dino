import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from common import RollbackError
from guest_shims import ToolShims


class ShimTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.home = self.root / "home"
        self.store = self.root / "store"
        (self.home / ".local/bin").mkdir(parents=True)
        (self.store / "bin").mkdir(parents=True)
        self.account = SimpleNamespace(pw_dir=str(self.home), pw_uid=os.getuid(), pw_gid=os.getgid())
        for binary in ["zsh", "nvim", "pi"]:
            path = self.store / "bin" / binary
            path.write_bytes(b"#!/bin/sh\n")
            path.chmod(0o755)

    def test_adopts_legacy_shims_and_rolls_back_to_original_links(self):
        legacy = self.home / ".nix-profile/bin/pi"
        (self.home / ".local/bin/pi").symlink_to(legacy)
        shims = ToolShims(self.account, self.store, [])
        shims.switch()
        self.assertEqual((self.home / ".local/bin/pi").readlink(), self.home / ".local/state/dino/toolbox/bin/pi")
        self.assertTrue((self.home / ".local/bin/zsh").is_symlink())
        self.assertTrue((self.home / ".local/bin/nvim").is_symlink())
        shims.rollback()
        self.assertEqual((self.home / ".local/bin/pi").readlink(), legacy)
        self.assertFalse((self.home / ".local/bin/zsh").is_symlink())

    def test_removes_only_recorded_shims_missing_from_new_toolbox(self):
        (self.home / ".local/bin/removed").symlink_to(self.home / ".local/state/dino/toolbox/bin/removed")
        unknown = self.home / ".local/bin/unknown"
        unknown.write_text("user command")
        shims = ToolShims(self.account, self.store, ["removed"])
        shims.switch()
        self.assertFalse((self.home / ".local/bin/removed").is_symlink())
        self.assertEqual(unknown.read_text(), "user command")
        shims.rollback()
        self.assertTrue((self.home / ".local/bin/removed").is_symlink())

    def test_refuses_foreign_regular_files_and_symlinks(self):
        path = self.home / ".local/bin/zsh"
        path.write_text("custom")
        with self.assertRaisesRegex(ValueError, "Foreign toolbox shim"):
            ToolShims(self.account, self.store, [])
        self.assertEqual(path.read_text(), "custom")
        path.unlink()
        path.symlink_to("/usr/bin/zsh")
        with self.assertRaisesRegex(ValueError, "Foreign toolbox shim"):
            ToolShims(self.account, self.store, [])
        self.assertEqual(path.readlink(), Path("/usr/bin/zsh"))

    def test_detects_late_changes_before_switching_any_shims(self):
        shims = ToolShims(self.account, self.store, [])
        (self.home / ".local/bin/zsh").write_text("late user change")
        with self.assertRaises(ValueError):
            shims.switch()
        self.assertFalse((self.home / ".local/bin/pi").is_symlink())

    def test_rollback_is_best_effort_across_multiple_shims_and_reports_failed_names(self):
        legacy = self.home / ".nix-profile/bin/nvim"
        (self.home / ".local/bin/nvim").symlink_to(legacy)
        shims = ToolShims(self.account, self.store, [])
        shims.switch()
        # Tamper with "pi" so rolling back "pi" fails, while "nvim" and "zsh" must still roll back.
        (self.home / ".local/bin/pi").unlink()
        (self.home / ".local/bin/pi").write_text("concurrent user file")

        with self.assertRaisesRegex(RollbackError, "shims rollback failed: pi"):
            shims.rollback()

        self.assertEqual((self.home / ".local/bin/nvim").readlink(), legacy)
        self.assertFalse((self.home / ".local/bin/zsh").is_symlink())
        self.assertEqual((self.home / ".local/bin/pi").read_text(), "concurrent user file")


if __name__ == "__main__":
    unittest.main()
