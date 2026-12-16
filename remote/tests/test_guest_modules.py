import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import guest_bundle
import guest_runtime
from common import DinoError, Result
from guest_dependencies import PiDependencies
from guest_fs import SafeTree
from guest_manifest import environment_files, fingerprint, managed_environment_keys, parse_manifest
from guest_toolbox import Toolbox
from test_upload_validation import upload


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

    def test_safe_tree_preserves_mode_owner_atomically_replaces_and_prunes_empty_parents(self):
        self.tree.write("nested/deep/file", b"old", 0o644)
        self.tree.write("nested/deep/file", b"new", 0o755)
        self.assertEqual(self.tree.read("nested/deep/file"), (b"new", 0o755))
        self.assertEqual((self.root / "nested/deep/file").stat().st_uid, os.getuid())
        self.assertEqual((self.root / "nested/deep/file").stat().st_gid, os.getgid())

        # Default delete prunes empty parents strictly below root.
        self.tree.delete("nested/deep/file")
        self.assertIsNone(self.tree.read("nested/deep/file"))
        self.assertFalse((self.root / "nested").exists())
        self.assertTrue(self.root.is_dir())

        # prune_empty_parents=False preserves parent directory.
        self.tree.write("kept/file", b"data", 0o644)
        self.tree.delete("kept/file", prune_empty_parents=False)
        self.assertTrue((self.root / "kept").is_dir())

        # Non-empty sibling stops pruning cleanly.
        self.tree.write("shared/a", b"1", 0o644)
        self.tree.write("shared/sub/b", b"2", 0o644)
        self.tree.delete("shared/sub/b")
        self.assertFalse((self.root / "shared/sub").exists())
        self.assertEqual(self.tree.read("shared/a"), (b"1", 0o644))

    def test_safe_tree_ensure_dir_and_symlink_primitives(self):
        directory = self.tree.ensure_dir("a/b", mode=0o755)
        self.assertEqual(directory, self.root / "a/b")
        self.assertTrue(directory.is_dir())
        self.assertEqual(directory.stat().st_mode & 0o777, 0o755)

        self.tree.write("regular", b"data", 0o644)
        with self.assertRaisesRegex(ValueError, "Non-directory"):
            self.tree.ensure_dir("regular")

        self.assertIsNone(self.tree.readlink("links/missing"))
        self.tree.write_symlink("links/tool", "/target/v1")
        self.assertEqual(self.tree.readlink("links/tool"), "/target/v1")
        self.tree.write_symlink("links/tool", "/target/v2")
        self.assertEqual(self.tree.readlink("links/tool"), "/target/v2")

        with self.assertRaisesRegex(ValueError, "Non-symlink"):
            self.tree.readlink("regular")
        with self.assertRaisesRegex(ValueError, "Non-symlink"):
            self.tree.write_symlink("regular", "/target/bad")
        with self.assertRaisesRegex(ValueError, "Non-symlink"):
            self.tree.delete_symlink("regular")

        self.assertTrue(self.tree.delete_symlink("links/tool"))
        self.assertFalse(self.tree.delete_symlink("links/tool"))
        self.assertIsNone(self.tree.readlink("links/tool"))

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

    def test_credential_write_is_private_and_refuses_parent_symlink(self):
        self.tree.write(".pi/agent/auth.json", b"secret")
        target = self.root / ".pi/agent/auth.json"
        self.assertEqual(target.read_bytes(), b"secret")
        self.assertEqual(target.stat().st_mode & 0o777, 0o600)
        (self.root / "linked").symlink_to(self.root / ".pi", target_is_directory=True)
        with self.assertRaises((OSError, ValueError)):
            self.tree.write("linked/stolen", b"secret")
        self.assertFalse((self.root / ".pi/stolen").exists())

    def test_manifest_checksums_include_modes_and_reject_invalid_baselines(self):
        self.assertNotEqual(fingerprint((b"same", 0o644)), fingerprint((b"same", 0o755)))
        self.assertIsNone(fingerprint(None))
        empty = parse_manifest(None)
        self.assertEqual(empty.files, {})
        self.assertIsNone(empty.environment_keys)
        for manifest in [
            {"version": 2, "files": {}, "credentials": []},
            {"version": 1, "files": {"nix:bad.py": fingerprint((b"a", 0o644))}, "credentials": []},
            {"version": 1, "files": {}, "credentials": [".pi/agent/sessions/active"]},
            {"version": 1, "files": {}, "credentials": [], "environmentKeys": ["BAD; key"]},
        ]:
            with self.subTest(manifest=manifest), self.assertRaises(ValueError):
                parse_manifest((json.dumps(manifest).encode(), 0o600))

    def test_environment_files_quote_shell_values_and_parse_multiline_keys_without_execution(self):
        value = "token'" + chr(34) + "$HOME" + chr(92) + "value\nnext"
        exports, systemd = environment_files({"GH_TOKEN": value})
        path = self.root / "environment"
        path.write_text(exports)
        result = subprocess.run(
            ["bash", "-c", '. "$1"; printf %s "$GH_TOKEN"', "bash", str(path)],
            capture_output=True, text=True, check=True,
        )
        self.assertEqual(result.stdout, value)
        expected = 'GH_TOKEN="token\'' + chr(92) + chr(34) + "$HOME" + chr(92) * 2 + 'value\nnext"\n'
        self.assertEqual(systemd, expected)

        multi_exports, _ = environment_files({"GH_TOKEN": "secret\nexport FAKE_KEY=not-an-export", "NPM_TOKEN": "'quoted$HOME"})
        self.assertEqual(managed_environment_keys(multi_exports), {"GH_TOKEN", "NPM_TOKEN"})
        self.assertEqual(managed_environment_keys("unset OLD_TOKEN\n" + multi_exports), {"OLD_TOKEN", "GH_TOKEN", "NPM_TOKEN"})
        with self.assertRaisesRegex(ValueError, "Invalid managed environment"):
            managed_environment_keys("touch /tmp/never-run-this")

    def test_toolbox_refuses_profile_parent_symlink_and_broken_profile_symlink(self):
        outside = self.root / "outside"
        outside.mkdir()
        (self.root / ".local").symlink_to(outside, target_is_directory=True)
        stage = self.root / "stage"
        stage.mkdir()
        with self.assertRaises(OSError):
            Toolbox(self.account, stage, [])
        self.assertEqual(list(outside.iterdir()), [])

        # Broken symlink must raise ValueError rather than silently returning None.
        (self.root / ".local").unlink()
        (self.root / ".local/state/dino").mkdir(parents=True)
        (self.root / ".local/state/dino/toolbox").symlink_to(self.root / "missing-store-target")
        stage2 = self.root / "stage2"
        stage2.mkdir()
        with self.assertRaisesRegex(ValueError, "Broken Dino toolbox profile symlink"):
            Toolbox(self.account, stage2, [])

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
        with self.assertRaisesRegex(ValueError, "Invalid Pi dependency mode"):
            PiDependencies(self.account, stage, [], mode="bogus")

    def test_guest_runtime_command_converts_timeout_and_oserror_and_as_user_supports_argv_and_cwd(self):
        with patch("guest_runtime.subprocess.run", side_effect=subprocess.TimeoutExpired(["nix"], 10)):
            with self.assertRaisesRegex(RuntimeError, "Guest command could not complete: nix"):
                guest_runtime.command(["nix", "build"])
        with patch("guest_runtime.subprocess.run", side_effect=FileNotFoundError("no such file")):
            with self.assertRaisesRegex(RuntimeError, "Guest command could not complete: missing"):
                guest_runtime.command(["missing"])

        completed = subprocess.CompletedProcess([], 0, stdout="ok", stderr="")
        with patch("guest_runtime.subprocess.run", return_value=completed) as execute:
            self.assertEqual(guest_runtime.as_user(self.account, "true"), "ok")
        self.assertEqual(execute.call_args.args[0][-3:], ["--", "bash", "-c", "true"][-3:])
        self.assertEqual(execute.call_args.kwargs["cwd"], str(self.root))

        with patch("guest_runtime.subprocess.run", return_value=completed) as execute:
            self.assertEqual(guest_runtime.as_user(self.account, ["npm", "ci"], cwd=self.root / "sub"), "ok")
        self.assertEqual(
            execute.call_args.args[0],
            ["/usr/sbin/runuser", "--user", "dev", "--preserve-environment", "--", "npm", "ci"],
        )
        self.assertEqual(execute.call_args.kwargs["cwd"], str(self.root / "sub"))

    def test_install_pi_dependencies_handles_locks_skips_symlinks_and_rejects_non_dict_json(self):
        pi_root = self.root / ".pi"
        runtime = pi_root / "agent/extensions/runtime"
        development = pi_root / "agent/extensions/development"
        library = pi_root / "agent/lib/rex-terminal"
        outside = self.root / "outside"
        for directory in [runtime, development, library, outside]:
            directory.mkdir(parents=True)
        (runtime / "package.json").write_text('{"dependencies":{"gray-matter":"1.0.0"}}')
        (runtime / "package-lock.json").write_text("{}")
        (development / "package.json").write_text('{"devDependencies":{"vitest":"1.0.0"}}')
        (library / "package.json").write_text('{"dependencies":{"zod":"4.0.0"}}')
        (outside / "package.json").write_text('{"dependencies":{"evil":"1.0.0"}}')
        (pi_root / "agent/lib/linked").symlink_to(outside, target_is_directory=True)

        completed = subprocess.CompletedProcess([], 0, stdout="", stderr="")
        with patch("guest_runtime.subprocess.run", return_value=completed) as execute:
            managed = guest_runtime.install_pi_dependencies(self.account, pi_root)
        self.assertEqual(managed, [development, runtime, library])
        self.assertEqual(execute.call_count, 2)
        first_args, first_kwargs = execute.call_args_list[0].args[0], execute.call_args_list[0].kwargs
        second_args, second_kwargs = execute.call_args_list[1].args[0], execute.call_args_list[1].kwargs
        self.assertEqual(first_args[-6:], ["npm", "ci", "--omit=dev", "--ignore-scripts", "--no-audit", "--no-fund"])
        self.assertEqual(first_kwargs["cwd"], str(runtime))
        self.assertEqual(second_args[-6:], ["npm", "install", "--omit=dev", "--ignore-scripts", "--no-audit", "--no-fund"])
        self.assertEqual(second_kwargs["cwd"], str(library))

        # Non-dict JSON and invalid JSON in package.json must fail cleanly before any npm calls.
        for bad in ["[]", '"string"', "{bad-json"]:
            (library / "package.json").write_text(bad)
            with self.subTest(bad=bad), patch("guest_runtime.subprocess.run") as bad_exec:
                with self.assertRaisesRegex(ValueError, "Invalid Pi package.json"):
                    guest_runtime.install_pi_dependencies(self.account, pi_root)
                bad_exec.assert_not_called()

    def test_guest_bundle_guards_missing_loader_and_malformed_apply_responses(self):
        with patch("importlib.util.find_spec", return_value=None):
            with self.assertRaisesRegex(DinoError, "Missing guest module source"):
                guest_bundle.guest_source()

        class FakeIncus:
            def __init__(self, stdout):
                self.stdout = stdout

            def guest(self, _name, _source, _request, *, guest_progress=False):
                return Result(0, self.stdout)

        for malformed in ["not-json", "[]", '{"error": 123}', '{"changedFiles": "1", "restartRequired": true}']:
            with self.subTest(stdout=malformed), self.assertRaisesRegex(DinoError, "Invalid guest apply response"):
                guest_bundle.apply_guest(FakeIncus(malformed), "workspace", {})

        with self.assertRaisesRegex(DinoError, "Specific guest error"):
            guest_bundle.apply_guest(FakeIncus(json.dumps({"error": "Specific guest error"})), "workspace", {})

        ok = guest_bundle.apply_guest(
            FakeIncus(json.dumps({"changedFiles": 2, "backup": None, "restartRequired": True, "message": "done"})),
            "workspace", {},
        )
        self.assertEqual(ok["changedFiles"], 2)


if __name__ == "__main__":
    unittest.main()
