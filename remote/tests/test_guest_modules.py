import json
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from fixtures import request
from test_upload_validation import upload
from guest_dependencies import PiDependencies
from guest_fs import SafeTree
from guest_manifest import fingerprint, load_manifest
from guest_runtime import environment_files, managed_environment_keys
from guest_toolbox import Toolbox


class GuestModuleTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.account = SimpleNamespace(pw_dir=str(self.root), pw_name="dev", pw_uid=os.getuid(), pw_gid=os.getgid())
        self.tree = SafeTree(self.root, os.getuid(), os.getgid())

    def test_apply_lock_refuses_concurrent_apply_and_releases_after_failure(self):
        with self.tree.lock(".config/dino/apply.lock"):
            with self.assertRaisesRegex(ValueError, "Another apply"):
                with self.tree.lock(".config/dino/apply.lock"):
                    self.fail("Concurrent apply acquired the lock")
        with self.tree.lock(".config/dino/apply.lock"):
            self.assertEqual((self.root / ".config/dino/apply.lock").stat().st_mode & 0o777, 0o600)

    def test_safe_tree_preserves_mode_owner_and_atomically_replaces_files(self):
        self.tree.write("nested/file", b"old", 0o644)
        self.tree.write("nested/file", b"new", 0o755)
        self.assertEqual(self.tree.read("nested/file"), (b"new", 0o755))
        self.assertEqual((self.root / "nested/file").stat().st_uid, os.getuid())
        self.assertEqual((self.root / "nested/file").stat().st_gid, os.getgid())
        self.tree.delete("nested/file")
        self.assertIsNone(self.tree.read("nested/file"))
        self.assertTrue((self.root / "nested").is_dir())
        self.assertEqual(list((self.root / "nested").iterdir()), [])

    def test_safe_tree_refuses_symlink_reads_writes_deletes_and_root(self):
        self.tree.write("original", b"safe")
        (self.root / "linked").symlink_to(self.root / "original")
        for operation in [lambda: self.tree.read("linked"), lambda: self.tree.write("linked", b"bad"), lambda: self.tree.delete("linked")]:
            with self.assertRaises((OSError, ValueError)):
                operation()
        (self.root / "root-link").symlink_to(self.root, target_is_directory=True)
        with self.assertRaises(OSError):
            SafeTree(self.root / "root-link", os.getuid(), os.getgid()).write("bad", b"bad")
        self.assertEqual(self.tree.read("original")[0], b"safe")

    def test_manifest_checksums_include_modes_and_reject_invalid_baselines(self):
        self.assertNotEqual(fingerprint((b"same", 0o644)), fingerprint((b"same", 0o755)))
        self.assertIsNone(fingerprint(None))
        self.assertEqual(load_manifest(self.tree)["files"], {})
        for manifest in [
            {"version": 2, "files": {}, "credentials": []},
            {"version": 1, "files": {"nix:bad.py": fingerprint((b"a", 0o644))}, "credentials": []},
            {"version": 1, "files": {}, "credentials": [".pi/agent/sessions/active"]},
            {"version": 1, "files": {}, "credentials": [], "environmentKeys": ["BAD; key"]},
        ]:
            self.tree.write(".config/dino/manifest.json", json.dumps(manifest).encode())
            with self.subTest(manifest=manifest), self.assertRaises(ValueError):
                load_manifest(self.tree)

    def test_legacy_environment_keys_parse_quoted_multiline_values_without_execution(self):
        exports, _ = environment_files({"GH_TOKEN": "secret\nexport FAKE_KEY=not-an-export", "NPM_TOKEN": "'quoted$HOME"})
        self.assertEqual(managed_environment_keys(exports), {"GH_TOKEN", "NPM_TOKEN"})
        self.assertEqual(managed_environment_keys("unset OLD_TOKEN\n" + exports), {"OLD_TOKEN", "GH_TOKEN", "NPM_TOKEN"})
        with self.assertRaisesRegex(ValueError, "Invalid managed environment"):
            managed_environment_keys("touch /tmp/never-run-this")

    def test_toolbox_refuses_a_profile_parent_symlink_before_building(self):
        outside = self.root / "outside"
        outside.mkdir()
        (self.root / ".local").symlink_to(outside, target_is_directory=True)
        stage = self.root / "stage"
        stage.mkdir()
        with self.assertRaises(OSError):
            Toolbox(self.account, stage, [])
        self.assertEqual(list(outside.iterdir()), [])

    def test_toolbox_switch_requires_prepared_build(self):
        stage = self.root / "stage"
        stage.mkdir()
        toolbox = Toolbox(self.account, stage, [])
        with self.assertRaisesRegex(RuntimeError, "prepare"):
            toolbox.switch()
        toolbox.rollback()
        self.assertFalse((self.root / ".local").exists())

    def test_dependency_stage_never_includes_credential_files_and_skips_development_packages(self):
        stage = self.root / "stage"
        stage.mkdir()
        dependencies = PiDependencies(self.account, stage, [upload(".pi/agent/package.json", b'{"devDependencies":{"test":"1"}}')])
        with patch("guest_runtime.subprocess.run") as execute:
            dependencies.prepare(self.root / "toolbox")
        execute.assert_not_called()
        dependencies.switch()
        self.assertTrue((stage / ".pi/agent/package.json").exists())
        modules = self.root / ".pi/agent/node_modules"
        self.assertTrue(modules.is_dir())
        self.assertEqual(list(modules.iterdir()), [])
        self.assertEqual(modules.stat().st_uid, os.getuid())
        dependencies.rollback()
        self.assertFalse(modules.exists())
