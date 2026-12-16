import os
import unittest
from pathlib import Path
from unittest.mock import patch

from common import RollbackError
from guest_apply import SystemConfig, configure_shell
from guest_test_helpers import FakeGuestRunner, GuestApplyTestCase, make_toolbox_store, reload_payload
from test_upload_validation import credential_upload, upload


class GuestApplyRollbackTests(GuestApplyTestCase):

    def test_configure_shell_rejects_foreign_regular_file_as_value_error(self):
        foreign = self.system / "usr/local/bin/dino-zsh"
        foreign.write_text("#!/bin/sh\n")
        with self.assertRaisesRegex(ValueError, "Foreign Dino shell executable"):
            configure_shell(self.account, root=self.system)
        self.assertEqual(foreign.read_text(), "#!/bin/sh\n")

    def test_build_or_npm_stage_failure_keeps_original_state_and_allows_retry(self):
        payload = reload_payload()
        payload["configFiles"] = [upload(".zshrc", b"old")]
        self._run_apply(payload)
        original_manifest = (self.home / ".config/dino/manifest.json").read_bytes()
        payload["configFiles"] = [
            upload(".zshrc", b"new"),
            upload(".pi/agent/package.json", b'{"dependencies":{"example":"1.0.0"}}'),
        ]
        for failure in ["nix-build", "npm"]:
            with self.subTest(failure=failure), self.assertRaisesRegex(RuntimeError, "Guest command failed"):
                self._run_apply(payload, runner=FakeGuestRunner(store=self.store, home=self.home, fail_on={failure}))
            self.assertEqual((self.home / ".zshrc").read_bytes(), b"old")
            self.assertEqual((self.home / ".config/dino/manifest.json").read_bytes(), original_manifest)
            self.assertEqual((self.home / ".local/state/dino/toolbox").resolve(), self.store)
            self.assertFalse(list((self.home / ".config/dino").glob("staging-*")))

        result, _, _ = self._run_apply(payload)
        self.assertTrue(result["restartRequired"])
        self.assertEqual((self.home / ".zshrc").read_bytes(), b"new")

    def test_initial_post_switch_system_failure_rolls_back_git_shell_and_generation_links(self):
        (self.system / "etc/gitconfig").write_text("[user]\n\tname = existing\n")
        (self.system / "etc/shells").write_text("/bin/bash\n")
        payload = reload_payload()
        payload["configFiles"] = [upload(".zshrc", b"fresh")]
        runner = FakeGuestRunner(store=self.store, home=self.home, fail_on={"usermod"}, create_generation_link=True)

        with self.assertRaisesRegex(RuntimeError, "Guest command failed: usermod"):
            self._run_apply(payload, runner=runner)

        self.assertFalse((self.system / "etc/gitconfig.dino").exists())
        self.assertEqual((self.system / "etc/gitconfig").read_text(), "[user]\n\tname = existing\n")
        self.assertEqual((self.system / "etc/shells").read_text(), "/bin/bash\n")
        self.assertFalse((self.system / "usr/local/bin/dino-zsh").exists())
        self.assertFalse((self.system / "usr/local/bin/dino-zsh").is_symlink())
        self.assertFalse((self.home / ".zshrc").exists())
        self.assertFalse((self.home / ".config/dino/manifest.json").exists())
        self.assertFalse((self.home / ".local/state/dino/toolbox").is_symlink())
        self.assertEqual(list((self.home / ".local/state/dino").glob("toolbox-*-link")), [])

    def test_failed_rex_enable_rolls_back_usermod_shell_git_dropin_and_reloads_daemon(self):
        payload = reload_payload()
        self._run_apply(payload)
        dropin = self.home / ".config/systemd/user/rex.service.d/dino.conf"
        manifest = self.home / ".config/dino/manifest.json"
        original = dropin.read_bytes()
        original_manifest = manifest.read_bytes()

        payload["config"]["rex"]["tailscale"] = True
        runner = FakeGuestRunner(store=self.store, home=self.home, fail_on={"rex-enable"})
        with self.assertRaisesRegex(RuntimeError, "Guest command failed"):
            self._run_apply(payload, runner=runner)

        self.assertFalse(runner.rex_boot_enabled)
        self.assertEqual(runner.user_shell, "/bin/bash")
        self.assertEqual(dropin.read_bytes(), original)
        self.assertEqual(manifest.read_bytes(), original_manifest)
        self.assertEqual(runner.runuser_argv(runner.calls[-1][0]), ["systemctl", "--user", "daemon-reload"])
        self.assertFalse(any(set(args) & {"disable", "start", "stop", "restart", "--now"} for args, _ in runner.calls))

    def test_native_tailscale_change_rolls_back_dropin_and_manifest_bytes_after_late_failure(self):
        payload = reload_payload()
        for enabled in [False, True]:
            with self.subTest(previously_enabled=enabled):
                payload["config"]["rex"]["tailscale"] = enabled
                self._run_apply(payload)
                dropin = self.home / ".config/systemd/user/rex.service.d/dino.conf"
                manifest = self.home / ".config/dino/manifest.json"
                original = dropin.read_bytes()
                original_manifest = manifest.read_bytes()
                payload["config"]["rex"]["tailscale"] = not enabled

                observed_during_switch = []

                def observe_before_usermod(args, _opts):
                    if args and args[0] == "usermod":
                        observed_during_switch.append(dropin.read_bytes())

                runner = FakeGuestRunner(
                    store=self.store, home=self.home, fail_on={"usermod"}, on_call=observe_before_usermod,
                )
                with self.assertRaisesRegex(RuntimeError, "Guest command failed"):
                    self._run_apply(payload, runner=runner)
                self.assertEqual(len(observed_during_switch), 1)
                self.assertNotEqual(observed_during_switch[0], original)
                self.assertEqual(dropin.read_bytes(), original)
                self.assertEqual(dropin.stat().st_mode & 0o777, 0o644)
                self.assertEqual(manifest.read_bytes(), original_manifest)
                self.assertEqual(runner.runuser_argv(runner.calls[-1][0]), ["systemctl", "--user", "daemon-reload"])

    def test_shared_library_and_empty_dependency_rollbacks_restore_original_runtime(self):
        payload = reload_payload()
        lib_manifest = ".pi/agent/lib/rex-terminal/package.json"
        agent_manifest = ".pi/agent/package.json"
        payload["configFiles"] = [
            upload(lib_manifest, b'{"dependencies":{"zod":"4.0.0"}}'),
            upload(agent_manifest, b'{"dependencies":{"example":"1.0.0"}}'),
        ]
        self._run_apply(payload)
        lib_mod = self.home / ".pi/agent/lib/rex-terminal/node_modules/runtime.js"
        agent_mod = self.home / ".pi/agent/node_modules/runtime.js"
        lib_mod.write_text("original-lib")
        agent_mod.write_text("original-agent")

        payload["configFiles"] = [
            upload(lib_manifest, b'{"dependencies":{"zod":"4.1.0"}}'),
            upload(agent_manifest, b'{"devDependencies":{"test":"1"}}'),
        ]
        with self.assertRaisesRegex(RuntimeError, "Guest command failed"):
            self._run_apply(payload, runner=FakeGuestRunner(store=self.store, home=self.home, fail_on={"usermod"}))

        self.assertEqual(lib_mod.read_text(), "original-lib")
        self.assertEqual(agent_mod.read_text(), "original-agent")
        self.assertFalse(list((self.home / ".config/dino").glob("staging-*")))

    def test_late_failure_restores_previous_files_credentials_profile_and_runtime_dependencies(self):
        payload = reload_payload()
        payload["configFiles"] = [upload(".zshrc", b"old"), upload(".pi/agent/package.json", b'{"dependencies":{"example":"1.0.0"}}')]
        payload["credentials"] = {"environment": {"GH_TOKEN": "old-token"}, "files": []}
        self._run_apply(payload)
        modules = self.home / ".pi/agent/node_modules/runtime.js"
        modules.write_text("old-runtime")
        old_store = self.store
        self.store = make_toolbox_store(self.store_root, "second-toolbox")
        payload["configFiles"][0] = upload(".zshrc", b"new")
        payload["credentials"]["environment"]["GH_TOKEN"] = "new-token"

        with self.assertRaisesRegex(RuntimeError, "Guest command failed"):
            self._run_apply(payload, runner=FakeGuestRunner(store=self.store, home=self.home, fail_on={"usermod"}))

        self.assertEqual((self.home / ".zshrc").read_bytes(), b"old")
        self.assertEqual((self.home / ".local/state/dino/toolbox").resolve(), old_store)
        self.assertEqual(modules.read_text(), "old-runtime")
        self.assertIn("old-token", (self.home / ".config/dino/environment").read_text())
        self.assertNotIn("new-token", (self.home / ".config/dino/environment").read_text())

    def test_best_effort_multi_item_pi_dependency_rollback_preserves_diagnostics_and_recovery_path(self):
        payload = reload_payload()
        payload["configFiles"] = [
            upload(".pi/agent/package.json", b'{"dependencies":{"example":"1.0.0"}}'),
            upload(".pi/agent/lib/rex-terminal/package.json", b'{"dependencies":{"zod":"4.0.0"}}'),
        ]
        payload["credentials"] = {
            "environment": {"GH_TOKEN": "original-secret"},
            "files": [credential_upload(".pi/agent/auth.json", b"original-auth-secret")],
        }
        self._run_apply(payload)
        (self.home / ".pi/agent/node_modules/runtime.js").write_text("only-original-agent")
        (self.home / ".pi/agent/lib/rex-terminal/node_modules/runtime.js").write_text("only-original-lib")

        payload["credentials"] = {
            "environment": {"GH_TOKEN": "replacement-secret"},
            "files": [credential_upload(".pi/agent/auth.json", b"replacement-auth-secret")],
        }
        rename = os.rename
        restore_failed = []

        def fail_second_backup_restore(source, destination, **options):
            # Fail restoring backup-1 (lib), but allow backup-0 (agent) to roll back best-effort.
            if destination == "node_modules" and Path(source).name == "node-modules-backup-1":
                restore_failed.append(source)
                raise OSError("restore lib failed")
            return rename(source, destination, **options)

        runner = FakeGuestRunner(store=self.store, home=self.home, fail_on={"usermod"})
        with patch("os.rename", side_effect=fail_second_backup_restore), self.assertRaises(RollbackError) as failed:
            self._run_apply(payload, runner=runner)

        self.assertEqual(len(restore_failed), 1)
        message = str(failed.exception)
        self.assertIn("Apply failed during system (RuntimeError)", message)
        self.assertIn("pi-dependencies rollback failed: .pi/agent/lib/rex-terminal/node_modules", message)
        self.assertIsInstance(failed.exception.__cause__, RuntimeError)
        self.assertNotIn("secret", message)

        # Agent node_modules was still restored despite lib restore failing!
        self.assertEqual((self.home / ".pi/agent/node_modules/runtime.js").read_text(), "only-original-agent")
        self.assertEqual((self.home / ".pi/agent/auth.json").read_bytes(), b"original-auth-secret")

        recovery = Path(message.split("recovery directory: ", 1)[1])
        self.assertEqual(recovery.parent, self.home / ".config/dino")
        self.assertTrue(recovery.is_dir())
        self.assertEqual(recovery.stat().st_mode & 0o777, 0o700)
        self.assertEqual((recovery / "node-modules-backup-1/runtime.js").read_text(), "only-original-lib")
        for path in recovery.rglob("*"):
            if path.is_file():
                data = path.read_bytes()
                self.assertNotIn(b"original-secret", data)
                self.assertNotIn(b"replacement-secret", data)
                self.assertNotIn(b"original-auth-secret", data)
                self.assertNotIn(b"replacement-auth-secret", data)

    def test_file_transaction_incomplete_rollback_retains_private_stage_with_diagnostics(self):
        payload = reload_payload()
        payload["configFiles"] = [upload(".zshrc", b"old")]
        self._run_apply(payload)
        payload["configFiles"] = [upload(".zshrc", b"new")]
        replace = os.replace

        def fail_write_and_restore(source, destination, **options):
            if destination == ".zshrc":
                raise OSError("file write and restoration unavailable")
            return replace(source, destination, **options)

        with patch("os.replace", side_effect=fail_write_and_restore), self.assertRaises(RollbackError) as failed:
            self._run_apply(payload)

        message = str(failed.exception)
        self.assertIn("Apply failed during transaction (RollbackError)", message)
        self.assertIn("home:.zshrc", message)
        recovery = Path(message.split("recovery directory: ", 1)[1])
        self.assertTrue(recovery.is_dir())
        self.assertEqual(recovery.stat().st_mode & 0o777, 0o700)
        self.assertEqual((self.home / ".zshrc").read_bytes(), b"old")

    def test_system_config_rollback_reverts_rex_service_symmetrically_and_recovers_best_effort(self):
        config = reload_payload()["config"]
        config["rex"]["tailscale"] = True
        runner = FakeGuestRunner(store=self.store, home=self.home)
        system_config = SystemConfig(
            self.account, config, system_root=self.system, install_rex=False, previous_tailscale=False,
        )
        with patch("guest_runtime.subprocess.run", side_effect=runner):
            system_config.switch()
            self.assertTrue(runner.rex_boot_enabled)
            self.assertEqual(runner.user_shell, "/usr/local/bin/dino-zsh")
            system_config.rollback()

        self.assertFalse(runner.rex_boot_enabled)
        self.assertEqual(runner.user_shell, "/bin/bash")
        self.assertFalse((self.system / "etc/gitconfig.dino").exists())
        self.assertFalse((self.system / "usr/local/bin/dino-zsh").is_symlink())

        # If rex.service rollback fails, remaining system mutations still roll back best-effort.
        system_config2 = SystemConfig(
            self.account, config, system_root=self.system, install_rex=False, previous_tailscale=False,
        )
        with patch("guest_runtime.subprocess.run", side_effect=runner):
            system_config2.switch()
            runner.fail_on.add("rex-disable")
            with self.assertRaisesRegex(RollbackError, "system rollback failed: rex.service"):
                system_config2.rollback()
        self.assertEqual(runner.user_shell, "/bin/bash")
        self.assertFalse((self.system / "etc/gitconfig.dino").exists())
        self.assertFalse((self.system / "usr/local/bin/dino-zsh").is_symlink())


if __name__ == "__main__":
    unittest.main()
