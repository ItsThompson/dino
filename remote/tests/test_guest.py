import contextlib
import io
import json
import os
import tempfile
import unittest
from functools import partial
from pathlib import Path
from unittest.mock import patch

import guest
from fixtures import rebuild_request, request
from guest_scripts import NIX_INSTALL_URL, PROFILE_LOADER
from guest_test_helpers import (
    FakeGuestRunner, capture_guest_stages, make_account, make_toolbox_store, reload_payload,
)
from guest_toolbox import Toolbox


class GuestEntrypointTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.system = self.root / "system"
        self.home = self.system / "home/dev"
        self.workspace = self.root / "workspace"
        self.store_root = self.root / "store"
        for directory in [
            self.home, self.workspace, self.store_root,
            self.system / "etc/sudoers.d",
            self.system / "etc/ssh/sshd_config.d",
            self.system / "etc/docker",
            self.system / "usr/local/bin",
            self.system / "run",
        ]:
            directory.mkdir(parents=True)
        self.store = make_toolbox_store(self.store_root)
        # Ensure uid >= 1000 for validate_workspace_account checks even if test uid < 1000 on macOS.
        self.uid = os.getuid()
        self.gid = os.getgid()
        self.account = make_account(self.home, "dev", uid=max(self.uid, 1000), gid=self.gid)

    def _run_main(self, stdin_text):
        stdout = io.StringIO()
        stderr = io.StringIO()
        with patch("sys.stdin", io.StringIO(stdin_text)), \
             contextlib.redirect_stdout(stdout), \
             contextlib.redirect_stderr(stderr):
            code = guest.main()
        return code, stdout.getvalue(), stderr.getvalue()

    def test_main_catches_dino_error_from_validation_with_specific_message(self):
        code, stdout, stderr = self._run_main(json.dumps({}))
        self.assertEqual(code, 0)
        self.assertEqual(stderr, "")
        response = json.loads(stdout)
        self.assertEqual(response, {"error": "Unknown operation"})
        self.assertNotIn("rollback may be incomplete", response["error"])

    def test_main_rejects_malformed_json_and_unsupported_guest_operation(self):
        code, stdout, _ = self._run_main("{not-json")
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(stdout), {"error": "Invalid request JSON"})

        code, stdout, _ = self._run_main(json.dumps(request("status")))
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(stdout), {"error": "Unsupported guest operation: status"})

    def test_main_suppresses_accidental_stdout_so_json_envelope_stays_valid(self):
        def noisy_run_guest(_payload):
            print("accidental debug line with secret")
            return {"changedFiles": 1, "backup": None, "restartRequired": True, "message": "ok"}

        with patch("guest.run_guest", side_effect=noisy_run_guest):
            code, stdout, _ = self._run_main(json.dumps({"operation": "reload"}))
        self.assertEqual(code, 0)
        self.assertEqual(len(stdout.splitlines()), 1)
        self.assertEqual(json.loads(stdout), {"changedFiles": 1, "backup": None, "restartRequired": True, "message": "ok"})
        self.assertNotIn("accidental debug", stdout)

    def test_main_reports_missing_user_key_error_as_specific_error(self):
        payload = reload_payload()
        with patch("pwd.getpwnam", side_effect=KeyError("dev")):
            code, stdout, _ = self._run_main(json.dumps(payload))
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(stdout), {"error": "Workspace user does not exist: dev"})

    def test_main_reports_unexpected_exception_with_generic_recovery_message(self):
        with patch("guest.run_guest", side_effect=ZeroDivisionError("internal-secret")):
            code, stdout, _ = self._run_main(json.dumps({"operation": "reload"}))
        self.assertEqual(code, 0)
        response = json.loads(stdout)
        self.assertIn("rollback may be incomplete", response["error"])
        self.assertNotIn("internal-secret", response["error"])

    def test_run_guest_rejects_unsafe_existing_user_on_reload(self):
        payload = reload_payload()
        for bad_account in [
            make_account(self.home, "dev", uid=500, gid=self.gid),
            make_account(self.root / "other", "dev", uid=1001, gid=self.gid),
            make_account(self.home, "wrong", uid=1001, gid=self.gid),
        ]:
            with self.subTest(account=bad_account), self.assertRaisesRegex(ValueError, "Unsafe existing user"):
                guest.run_guest(
                    payload,
                    system_root=self.system,
                    workspace=self.workspace,
                    account_lookup=lambda _name, acc=bad_account: acc,
                )

    def test_run_guest_rebuild_configures_user_docker_nix_profile_readiness_and_ssh(self):
        (self.home / ".profile").write_text("# existing profile\n")
        (self.home / ".bashrc").write_text("# existing bashrc\n")
        runner = FakeGuestRunner(store=self.store, home=self.home)
        payload = rebuild_request()
        # Verify guest.py ignores untrusted payload script fields and uses guest_scripts directly.
        payload["installerUrl"] = "http://evil.example/install"
        payload["profileScript"] = "echo pwned\n"
        lookup_account = make_account(self.home, "dev", uid=1001, gid=self.gid)

        def real_chown_safe_account(name):
            if name == "dev":
                return lookup_account
            raise KeyError(name)

        with patch("guest_runtime.subprocess.run", side_effect=runner), \
             patch("guest_fs.os.chown"), patch("guest_fs.os.fchown"), \
             capture_guest_stages() as stages:
            result = guest.run_guest(
                payload,
                system_root=self.system,
                workspace=self.workspace,
                account_lookup=real_chown_safe_account,
                toolbox_factory=partial(Toolbox, store_root=self.store_root),
            )

        self.assertTrue(result["restartRequired"])
        self.assertEqual(stages, [
            "configuring-docker",
            "installing-nix",
            "building-toolbox",
            "installing-pi-dependencies",
            "applying-configuration",
            "installing-rex",
            "checking-readiness",
        ])
        self.assertEqual((self.system / "etc/sudoers.d/dino").read_text(), "dev ALL=(ALL) NOPASSWD:ALL\n")
        self.assertIn("AllowUsers dev\n", (self.system / "etc/ssh/sshd_config.d/00-dino.conf").read_text())
        self.assertTrue((self.system / "run/sshd").is_dir())
        self.assertEqual((self.home / ".ssh").stat().st_mode & 0o777, 0o700)
        self.assertEqual((self.home / ".ssh/authorized_keys").read_text().strip(), payload["authorizedKey"])
        self.assertTrue((self.home / "code").is_dir())

        # .profile and .bashrc source $HOME/.config/dino/profile instead of baking profileScript verbatim.
        profile_text = (self.home / ".profile").read_text()
        bashrc_text = (self.home / ".bashrc").read_text()
        self.assertIn(PROFILE_LOADER, profile_text)
        self.assertTrue(profile_text.startswith("# existing profile\n"))
        self.assertTrue(bashrc_text.startswith(PROFILE_LOADER))
        self.assertNotIn("echo pwned", profile_text + bashrc_text)

        # Nix installer curl enforces --proto =https with canonical NIX_INSTALL_URL.
        curl_call = next(args for args, _ in runner.calls if args and args[0] == "curl")
        self.assertIn("--proto", curl_call)
        self.assertIn("=https", curl_call)
        self.assertEqual(curl_call[-1], NIX_INSTALL_URL)

        # Readiness probe runs as user and ssh service is enabled at the end.
        self.assertEqual(runner.calls[-1][0], ["systemctl", "enable", "--now", "ssh"])
        self.assertTrue(any(
            args[0] == "/usr/sbin/runuser" and "rex server status" in args[-1]
            for args, _ in runner.calls
        ))

    def test_run_guest_reload_skips_rebuild_only_steps(self):
        runner = FakeGuestRunner(store=self.store, home=self.home)
        payload = reload_payload()
        lookup_account = make_account(self.home, "dev", uid=1001, gid=self.gid)

        with patch("guest_runtime.subprocess.run", side_effect=runner), \
             patch("guest_fs.os.chown"), patch("guest_fs.os.fchown"), \
             capture_guest_stages() as stages:
            result = guest.run_guest(
                payload,
                system_root=self.system,
                workspace=self.workspace,
                account_lookup=lambda _name: lookup_account,
                toolbox_factory=partial(Toolbox, store_root=self.store_root),
            )

        self.assertTrue(result["restartRequired"])
        self.assertEqual(stages, ["building-toolbox", "installing-pi-dependencies", "applying-configuration"])
        self.assertFalse(any(args[0] in {"curl", "visudo", "sshd", "docker"} for args, _ in runner.calls))
        self.assertFalse((self.home / "code").exists())


if __name__ == "__main__":
    unittest.main()
