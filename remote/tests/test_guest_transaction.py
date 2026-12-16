import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fixtures import request
from test_upload_validation import upload
from guest_transaction import ApplyTransaction


class TransactionTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.home = Path(self.directory.name) / "home"
        self.workspace = Path(self.directory.name) / "workspace"
        self.home.mkdir()
        self.workspace.mkdir()

    def transaction(self, files=(), credentials=None, force=False, nix_files=()):
        payload = request("reload")
        payload.update(configFiles=list(files), nixFiles=list(nix_files), credentials=credentials or {}, force=force)
        return ApplyTransaction(self.home, self.workspace, os.getuid(), os.getgid(), payload)

    def test_transaction_itself_rejects_missing_desired_state_before_any_changes(self):
        for payload in [{}, {"configFiles": []}, {"credentials": {}}]:
            with self.subTest(payload=payload), self.assertRaisesRegex(ValueError, "Explicit"):
                ApplyTransaction(self.home, self.workspace, os.getuid(), os.getgid(), payload)
        self.assertEqual(list(self.home.iterdir()), [])

    def test_apply_replaces_managed_files_and_keeps_runtime_files(self):
        first = self.transaction([upload(".pi/agent/settings.json", b"old")])
        first.precheck()
        first.commit()
        runtime = self.home / ".pi/agent/sessions/session.json"
        runtime.parent.mkdir()
        runtime.write_text("session")
        second = self.transaction([upload(".zshrc", b"new", 0o755)])
        second.precheck()
        second.commit()
        self.assertFalse((self.home / ".pi/agent/settings.json").exists())
        self.assertEqual(runtime.read_text(), "session")
        self.assertEqual((self.home / ".zshrc").read_bytes(), b"new")
        self.assertEqual((self.home / ".zshrc").stat().st_mode & 0o777, 0o755)
        manifest = json.loads((self.home / ".config/dino/manifest.json").read_text())
        self.assertIn("home:.zshrc", manifest["files"])

    def test_first_adoption_identical_is_safe_but_different_refuses_whole_apply(self):
        (self.home / "existing").write_bytes(b"server")
        identical = self.transaction([upload("existing", b"server")])
        identical.precheck()
        identical.commit()
        (self.home / "existing").write_bytes(b"edited")
        next_apply = self.transaction([upload("new", b"new"), upload("existing", b"local")])
        with self.assertRaisesRegex(ValueError, "Server edits"):
            next_apply.precheck()
        self.assertFalse((self.home / "new").exists())
        self.assertEqual((self.home / "existing").read_bytes(), b"edited")
        (self.home / "unmanaged").write_bytes(b"server")
        with self.assertRaisesRegex(ValueError, "Server edits"):
            self.transaction([upload("unmanaged", b"local")]).precheck()

    def test_detects_mode_changes_and_deletions_but_accepts_matching_new_desired_state(self):
        initial = self.transaction([upload("file", b"old")])
        initial.precheck()
        initial.commit()
        path = self.home / "file"
        path.chmod(0o755)
        with self.assertRaisesRegex(ValueError, "Server edits"):
            self.transaction([upload("file", b"new")]).precheck()
        adopted = self.transaction([upload("file", b"old", 0o755)])
        adopted.precheck()
        adopted.commit()
        path.unlink()
        with self.assertRaisesRegex(ValueError, "Server edits"):
            self.transaction([upload("file", b"new")]).precheck()
        removed = self.transaction()
        removed.precheck()
        removed.commit()

    def test_force_backs_up_replacements_and_removals_but_never_credentials(self):
        first = self.transaction([upload("old", b"old")], {"files": [upload(".pi/.env", b"old-secret")]})
        first.precheck()
        first.commit()
        (self.home / "old").write_bytes(b"server")
        second = self.transaction([upload("new", b"local")], {"files": [upload(".pi/.env", b"new-secret")]}, force=True)
        second.precheck()
        result = second.commit()
        backup = self.home / result["backup"]
        self.assertEqual((backup / "home/old").read_bytes(), b"server")
        self.assertFalse((self.home / "old").exists())
        self.assertEqual((self.home / ".pi/.env").read_bytes(), b"new-secret")
        for path in backup.rglob("*"):
            if path.is_file():
                self.assertNotIn(b"secret", path.read_bytes())
        self.assertNotIn("secret", (self.home / ".config/dino/manifest.json").read_text())

    def test_authoritative_credentials_ignore_server_edits_and_removed_credentials_are_deleted(self):
        first = self.transaction(credentials={"files": [upload(".pi/agent/auth.json", b"token")]})
        first.precheck()
        first.commit()
        path = self.home / ".pi/agent/auth.json"
        path.write_bytes(b"refreshed-token")
        second = self.transaction(credentials={"files": [upload(".pi/agent/auth.json", b"local-token")]})
        second.precheck()
        second.commit()
        self.assertEqual(path.read_bytes(), b"local-token")
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        third = self.transaction()
        third.precheck()
        third.commit()
        self.assertFalse(path.exists())
        self.assertFalse((self.home / ".config/dino/backups").exists())

    def test_refuses_parent_and_leaf_symlinks_even_with_force(self):
        outside = Path(self.directory.name) / "outside"
        outside.mkdir()
        (outside / "file").write_bytes(b"safe")
        (self.home / "linked").symlink_to(outside, target_is_directory=True)
        (self.home / "leaf").symlink_to(outside / "file")
        for destination in ["linked/file", "leaf"]:
            with self.subTest(destination=destination), self.assertRaises((OSError, ValueError)):
                self.transaction([upload(destination)], force=True).precheck()
        self.assertEqual((outside / "file").read_bytes(), b"safe")

    def test_detects_edits_during_staging_before_any_writes(self):
        (self.home / "a").write_bytes(b"same")
        transaction = self.transaction([upload("a", b"same"), upload("b")])
        transaction.precheck()
        (self.home / "a").write_bytes(b"late edit")
        with self.assertRaisesRegex(ValueError, "while staging"):
            transaction.commit()
        self.assertFalse((self.home / "b").exists())

    def test_rechecks_the_manifest_used_to_plan_the_apply(self):
        first = self.transaction([upload("first")])
        second = self.transaction([upload("second")])
        first.precheck()
        first.commit()
        manifest = self.home / ".config/dino/manifest.json"
        baseline = manifest.read_bytes()
        with self.assertRaisesRegex(ValueError, "Manifest changed"):
            second.precheck()
            second.commit()
        self.assertFalse((self.home / "second").exists())
        self.assertEqual(manifest.read_bytes(), baseline)

    def test_rolls_back_files_secrets_and_manifest_after_write_failure(self):
        first = self.transaction([upload("a", b"old")], {"files": [upload(".pi/.env", b"old-secret")]})
        first.precheck()
        first.commit()
        original_manifest = (self.home / ".config/dino/manifest.json").read_bytes()
        second = self.transaction([upload("a", b"new"), upload("b", b"fail")], {"files": [upload(".pi/.env", b"new-secret")]})
        second.precheck()
        replace = os.replace
        def fail_b(source, destination, **kwargs):
            if destination == "b":
                raise OSError("disk failure")
            return replace(source, destination, **kwargs)
        with patch("os.replace", side_effect=fail_b), self.assertRaisesRegex(OSError, "disk failure"):
            second.commit()
        self.assertEqual((self.home / "a").read_bytes(), b"old")
        self.assertFalse((self.home / "b").exists())
        self.assertEqual((self.home / ".pi/.env").read_bytes(), b"old-secret")
        self.assertEqual((self.home / ".config/dino/manifest.json").read_bytes(), original_manifest)
        self.assertFalse(list(self.home.rglob(".dino-*")))

    def test_reports_incomplete_rollback_instead_of_claiming_success(self):
        first = self.transaction([upload("a", b"old")])
        first.precheck()
        first.commit()
        second = self.transaction([upload("a", b"new")])
        second.precheck()
        replace = os.replace
        def fail_a(source, destination, **kwargs):
            if destination == "a":
                raise OSError("disk unavailable")
            return replace(source, destination, **kwargs)
        with patch("os.replace", side_effect=fail_a), self.assertRaisesRegex(RuntimeError, "rollback incomplete"):
            second.commit()
        self.assertEqual((self.home / "a").read_bytes(), b"old")

    def test_checks_nix_conflicts_and_deletes_only_previously_managed_nix_files(self):
        def nix(path, content):
            item = upload(path, content)
            return {"path": path, "content": item["content"]}
        first = self.transaction(nix_files=[nix("modules/a.nix", b"old")])
        first.precheck()
        first.commit()
        (self.workspace / "unknown.nix").write_bytes(b"unknown")
        (self.workspace / "modules/a.nix").write_bytes(b"server")
        with self.assertRaisesRegex(ValueError, "Server edits"):
            self.transaction().precheck()
        forced = self.transaction(force=True)
        forced.precheck()
        forced.commit()
        self.assertFalse((self.workspace / "modules/a.nix").exists())
        self.assertEqual((self.workspace / "unknown.nix").read_bytes(), b"unknown")

    def test_refuses_directory_replacement_and_manifest_tampering(self):
        (self.home / "directory").mkdir()
        with self.assertRaisesRegex(ValueError, "Nonregular"):
            self.transaction([upload("directory")], force=True).precheck()
        state = self.home / ".config/dino"
        state.mkdir(parents=True)
        (state / "manifest.json").write_text('{"version":1,"files":{"home:.ssh/authorized_keys":{"sha256":"bad","mode":420}},"credentials":[]}')
        with self.assertRaises(ValueError):
            self.transaction()
