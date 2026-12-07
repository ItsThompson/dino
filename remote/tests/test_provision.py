import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from types import SimpleNamespace

from fixtures import rebuild_request

import guest_runtime
from guest_fs import safe_write
import host
import provision
from common import DinoError, Incus, MARKER, OWNER
from fake_incus import FakeRunner


class ProvisionTests(unittest.TestCase):
    def test_rebuild_selects_the_exact_container_image_on_incus_six(self):
        class LegacyRunner(FakeRunner):
            def run(self, args, **options):
                if "image" in args and "info" in args and "--format=json" in args:
                    raise DinoError("Incus 6 image info does not support --format")
                return super().run(args, **options)
        runner = LegacyRunner()
        incus = Incus(runner)
        payload = rebuild_request()
        host.bootstrap(incus, payload["config"])
        with patch("platform.machine", return_value="x86_64"):
            result = provision.rebuild(incus, payload)
        self.assertEqual(result["ipv4"], "10.1.2.3")
        initialize = next(args for args, _ in runner.calls if "init" in args)
        self.assertEqual(initialize[initialize.index("init") + 1], "b" * 64)

    def test_rebuild_refuses_foreign_instance_before_deletion(self):
        runner = FakeRunner()
        incus = Incus(runner)
        payload = rebuild_request()
        host.bootstrap(incus, payload["config"])
        runner.resources["/1.0/instances"] = [{"name": "workspace", "config": {}}]
        with self.assertRaisesRegex(DinoError, "foreign instance"):
            provision.rebuild(incus, payload)
        self.assertFalse(any("delete" in args for args, _ in runner.calls))

    def test_rebuild_refuses_marked_virtual_machine(self):
        runner = FakeRunner()
        incus = Incus(runner)
        payload = rebuild_request()
        host.bootstrap(incus, payload["config"])
        runner.resources["/1.0/instances"] = [{
            "name": "workspace", "type": "virtual-machine", "config": {MARKER: OWNER},
            "profiles": ["dino"], "devices": {}
        }]
        with self.assertRaisesRegex(DinoError, "non-container"):
            provision.rebuild(incus, payload)
        self.assertFalse(any("delete" in args for args, _ in runner.calls))

    def test_rebuild_passes_secrets_only_on_stdin_and_returns_trusted_keys(self):
        runner = FakeRunner()
        incus = Incus(runner)
        payload = rebuild_request()
        payload["credentials"] = {"environment": {"GH_TOKEN": "secret-token"}, "files": []}
        host.bootstrap(incus, payload["config"])
        runner.resources["/1.0/instances"] = [{
            "name": "workspace", "type": "container", "config": {MARKER: OWNER}, "profiles": ["dino"], "devices": {}
        }]
        result = provision.rebuild(incus, payload)
        self.assertEqual(result["ipv4"], "10.1.2.3")
        self.assertTrue(result["hostKey"].startswith("ssh-ed25519 "))
        self.assertEqual(set(result), {"ipv4", "hostKey"})
        deletes = [args for args, _ in runner.calls if "delete" in args]
        self.assertEqual(deletes, [["incus", "--force-local", "--project", "dino", "delete", "workspace", "--force"]])
        self.assertFalse(any("secret-token" in " ".join(args) for args, _ in runner.calls))
        self.assertTrue(any(stdin and "secret-token" in stdin for _, stdin in runner.calls))
        copy_index = next(i for i, (args, _) in enumerate(runner.calls) if "copy" in args)
        delete_index = next(i for i, (args, _) in enumerate(runner.calls) if "delete" in args)
        self.assertLess(copy_index, delete_index)

    def test_rebuild_applies_uploaded_pi_files_without_repository_operations(self):
        runner = FakeRunner()
        payload = rebuild_request()
        payload["configFiles"] = [{"destination": ".pi/agent/settings.json", "content": "e30=", "mode": 420}]
        host.bootstrap(Incus(runner), payload["config"])
        provision.rebuild(Incus(runner), payload)
        uploads = [stdin for args, stdin in runner.calls if "exec" in args and stdin]
        self.assertTrue(any('"configFiles"' in stdin and 'settings.json' in stdin for stdin in uploads))
        self.assertFalse(any("rev-parse" in " ".join(args) or "git clone" in " ".join(args) for args, _ in runner.calls))

    def test_user_commands_start_in_the_guest_home_directory(self):
        account = SimpleNamespace(pw_dir="/home/dev", pw_name="dev", pw_uid=1001)
        completed = subprocess.CompletedProcess([], 0, stdout="ok", stderr="")
        with patch("guest_runtime.subprocess.run", return_value=completed) as execute:
            self.assertEqual(guest_runtime.as_user(account, "true"), "ok")
        self.assertEqual(execute.call_args.args[0][0], "/usr/sbin/runuser")
        self.assertEqual(execute.call_args.kwargs["cwd"], "/home/dev")
        self.assertEqual(execute.call_args.kwargs["env"]["HOME"], "/home/dev")

    def test_credential_write_is_private_and_refuses_parent_symlink(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            safe_write(root, ".pi/agent/auth.json", b"secret", os.getuid(), os.getgid())
            target = root / ".pi/agent/auth.json"
            self.assertEqual(target.read_bytes(), b"secret")
            self.assertEqual(target.stat().st_mode & 0o777, 0o600)
            (root / "linked").symlink_to(root / ".pi", target_is_directory=True)
            with self.assertRaises((OSError, ValueError)):
                safe_write(root, "linked/stolen", b"secret", os.getuid(), os.getgid())
            self.assertFalse((root / ".pi/stolen").exists())

    def test_environment_files_quote_shell_values_without_execution(self):
        value = "token'" + chr(34) + "$HOME" + chr(92) + "value\nnext"
        exports, systemd = guest_runtime.environment_files({"GH_TOKEN": value})
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "environment"
            path.write_text(exports)
            result = subprocess.run(["bash", "-c", '. "$1"; printf %s "$GH_TOKEN"', "bash", str(path)], capture_output=True, text=True, check=True)
        self.assertEqual(result.stdout, value)
        expected = 'GH_TOKEN="token\'' + chr(92) + chr(34) + "$HOME" + chr(92) * 2 + 'value\nnext"\n'
        self.assertEqual(systemd, expected)

    def test_pi_runtime_dependencies_use_committed_locks_without_lifecycle_scripts(self):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            runtime = home / ".pi/agent/extensions/runtime"
            development = home / ".pi/agent/extensions/development"
            runtime.mkdir(parents=True)
            development.mkdir()
            (runtime / "package.json").write_text('{"dependencies":{"gray-matter":"1.0.0"}}')
            (runtime / "package-lock.json").write_text('{}')
            (development / "package.json").write_text('{"devDependencies":{"vitest":"1.0.0"}}')
            account = SimpleNamespace(pw_dir=directory, pw_name="dev", pw_uid=1001)
            completed = subprocess.CompletedProcess([], 0, stdout="", stderr="")
            with patch("guest_runtime.subprocess.run", return_value=completed) as execute:
                guest_runtime.install_pi_dependencies(account)
            self.assertEqual(execute.call_count, 1)
            script = execute.call_args.args[0][-1]
            self.assertIn("npm ci --omit=dev --ignore-scripts --no-audit --no-fund", script)
            self.assertIn(str(runtime), script)

    def test_shared_pi_library_dependencies_install_from_their_own_manifest(self):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            library = home / ".pi/agent/lib/rex-terminal"
            library.mkdir(parents=True)
            (library / "package.json").write_text('{"dependencies":{"zod":"4.0.0"}}')
            account = SimpleNamespace(pw_dir=directory, pw_name="dev", pw_uid=1001)
            completed = subprocess.CompletedProcess([], 0, stdout="", stderr="")
            for locked in [False, True]:
                with self.subTest(locked=locked):
                    if locked:
                        (library / "package-lock.json").write_text('{}')
                    with patch("guest_runtime.subprocess.run", return_value=completed) as execute:
                        managed = guest_runtime.install_pi_dependencies(account)
                    self.assertEqual(managed, [library])
                    execute.assert_called_once()
                    script = execute.call_args.args[0][-1]
                    operation = "ci" if locked else "install"
                    self.assertIn("npm " + operation + " --omit=dev --ignore-scripts --no-audit --no-fund", script)
                    self.assertIn(str(library), script)

    def test_shared_pi_library_discovery_skips_symlinked_packages(self):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            outside = home / "outside"
            outside.mkdir()
            (outside / "package.json").write_text('{"dependencies":{"zod":"4.0.0"}}')
            libraries = home / ".pi/agent/lib"
            libraries.mkdir(parents=True)
            (libraries / "linked").symlink_to(outside, target_is_directory=True)
            account = SimpleNamespace(pw_dir=directory, pw_name="dev", pw_uid=1001)
            with patch("guest_runtime.subprocess.run") as execute:
                self.assertEqual(guest_runtime.install_pi_dependencies(account), [])
            execute.assert_not_called()

    def test_install_script_bootstraps_nix_without_repository_or_profile_changes(self):
        from guest_scripts import READINESS, install_script
        script = install_script()
        self.assertIn("--no-daemon --yes", script)
        self.assertNotIn("git clone", script)
        self.assertNotIn("profile install", script)
        self.assertNotIn("import-environment", script)
        self.assertIn("os.kill(os.getpid(), 0)", READINESS)
        for source in [script, READINESS]:
            subprocess.run(["bash", "-n"], input=source, text=True, capture_output=True, check=True)


if __name__ == "__main__":
    unittest.main()
