import os
import io
from contextlib import redirect_stdout
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from types import SimpleNamespace

from fixtures import rebuild_request

import guest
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
        self.assertEqual(result["piCommit"], "a" * 40)
        deletes = [args for args, _ in runner.calls if "delete" in args]
        self.assertEqual(deletes, [["incus", "--force-local", "--project", "dino", "delete", "workspace", "--force"]])
        self.assertFalse(any("secret-token" in " ".join(args) for args, _ in runner.calls))
        self.assertTrue(any(stdin and "secret-token" in stdin for _, stdin in runner.calls))
        copy_index = next(i for i, (args, _) in enumerate(runner.calls) if "copy" in args)
        delete_index = next(i for i, (args, _) in enumerate(runner.calls) if "delete" in args)
        self.assertLess(copy_index, delete_index)

    def test_rebuild_reads_pi_commit_as_the_workspace_user(self):
        test = self
        class CommitRunner(FakeRunner):
            def run(self, args, **options):
                if "exec" in args and "rev-parse" in args[-1]:
                    with patch("subprocess.check_output", return_value="a" * 40) as git, redirect_stdout(io.StringIO()):
                        exec(args[-1], {})
                    test.assertEqual(git.call_args.args[0], [
                        "/usr/sbin/runuser", "--user", "dev", "--", "/home/dev/.local/bin/git",
                        "-C", "/home/dev/.pi", "rev-parse", "HEAD",
                    ])
                return super().run(args, **options)
        runner = CommitRunner()
        payload = rebuild_request()
        host.bootstrap(Incus(runner), payload["config"])
        self.assertEqual(provision.rebuild(Incus(runner), payload)["piCommit"], "a" * 40)

    def test_user_commands_start_in_the_guest_home_directory(self):
        account = SimpleNamespace(pw_dir="/home/dev", pw_name="dev", pw_uid=1001)
        completed = subprocess.CompletedProcess([], 0, stdout="ok", stderr="")
        with patch("guest.subprocess.run", return_value=completed) as execute:
            self.assertEqual(guest.as_user(account, "true"), "ok")
        self.assertEqual(execute.call_args.args[0][0], "/usr/sbin/runuser")
        self.assertEqual(execute.call_args.kwargs["cwd"], "/home/dev")
        self.assertEqual(execute.call_args.kwargs["env"]["HOME"], "/home/dev")

    def test_credential_write_is_private_and_refuses_parent_symlink(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            guest.safe_write(root, ".pi/agent/auth.json", b"secret", os.getuid(), os.getgid())
            target = root / ".pi/agent/auth.json"
            self.assertEqual(target.read_bytes(), b"secret")
            self.assertEqual(target.stat().st_mode & 0o777, 0o600)
            (root / "linked").symlink_to(root / ".pi", target_is_directory=True)
            with self.assertRaises((OSError, ValueError)):
                guest.safe_write(root, "linked/stolen", b"secret", os.getuid(), os.getgid())
            self.assertFalse((root / ".pi/stolen").exists())

    def test_environment_files_quote_shell_values_without_execution(self):
        value = "token'" + chr(34) + "$HOME" + chr(92) + "value\nnext"
        exports, systemd = guest.environment_files({"GH_TOKEN": value})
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
            with patch("guest.subprocess.run", return_value=completed) as execute:
                guest.install_pi_dependencies(account)
            self.assertEqual(execute.call_count, 1)
            script = execute.call_args.args[0][-1]
            self.assertIn("npm ci --omit=dev --ignore-scripts --no-audit --no-fund", script)
            self.assertIn(str(runtime), script)

    def test_install_script_is_valid_shell_and_disallows_lock_updates(self):
        from guest_scripts import READINESS, install_script
        script = install_script("https://github.com/example/config.git", "feature/config")
        self.assertIn("--no-update-lock-file", script)
        self.assertIn("--no-write-lock-file", script)
        self.assertIn("!gh auth git-credential", script)
        self.assertNotIn("import-environment", script)
        self.assertIn("os.kill(os.getpid(), 0)", READINESS)
        for source in [script, READINESS]:
            subprocess.run(["bash", "-n"], input=source, text=True, capture_output=True, check=True)


if __name__ == "__main__":
    unittest.main()
