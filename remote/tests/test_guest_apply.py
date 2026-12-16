import json
import unittest

from fixtures import rebuild_request
from guest_test_helpers import FakeGuestRunner, GuestApplyTestCase, reload_payload
from test_upload_validation import credential_upload, upload


class GuestApplyCoreTests(GuestApplyTestCase):

    def test_reload_stages_tools_and_dependencies_preserves_sessions_and_keeps_git_settings(self):
        payload = reload_payload()
        payload["configFiles"] = [
            upload(".gitconfig", b"[core]\n\tpager = delta\n"),
            upload(".zshrc", b"export EDITOR=nvim\n"),
            upload(".pi/agent/extensions/runtime/package.json", b'{"dependencies":{"example":"1.0.0"}}'),
            upload(".pi/agent/extensions/runtime/package-lock.json", b"{}"),
        ]
        payload["credentials"] = {
            "environment": {"GH_TOKEN": "super-secret"},
            "files": [credential_upload(".pi/agent/auth.json", b"secret-token")],
        }
        sessions = self.home / ".pi/agent/sessions"
        sessions.mkdir(parents=True)
        (sessions / "active.json").write_text("live")

        result, runner, stages = self._run_apply(payload)

        self.assertTrue(result["restartRequired"])
        self.assertEqual(stages, ["building-toolbox", "installing-pi-dependencies", "applying-configuration"])
        self.assertEqual(
            result["message"],
            "Applied. Open new shells for environment changes. Run Pi /reload yourself for configuration changes. "
            "Reinstall or restart Rex manually if needed; existing sessions stay running.",
        )
        self.assertEqual((sessions / "active.json").read_text(), "live")
        self.assertEqual((self.home / ".gitconfig").read_bytes(), b"[core]\n\tpager = delta\n")
        self.assertIn("gh auth git-credential", (self.system / "etc/gitconfig.dino").read_text())
        self.assertEqual((self.home / ".pi/agent/extensions/runtime/node_modules/runtime.js").read_text(), "installed")
        self.assertIn(".local/state/dino/toolbox/bin", (self.home / ".config/dino/profile").read_text())
        self.assertEqual((self.system / "usr/local/bin/dino-zsh").readlink(), self.home / ".local/state/dino/toolbox/bin/zsh")
        self.assertIn("/usr/local/bin/dino-zsh", (self.system / "etc/shells").read_text())

        # Verify Nix build ran with clean env and only Nix files staged (no .pi files).
        self.assertEqual(runner.nix_build_sources, [{"flake.lock": b"{}", "flake.nix": b"{}"}])
        nix_call, _ = next((args, opts) for args, opts in runner.calls if "--out-link" in args)
        self.assertIn("--no-update-lock-file", nix_call)
        self.assertIn("--no-write-lock-file", nix_call)
        self.assertIn("-i", nix_call)
        self.assertFalse(any(token == "HOME=" + str(self.home) for token in nix_call))

        # Verify npm ran with argv + cwd without leaking secrets in env.
        npm_call, npm_opts = next((args, opts) for args, opts in runner.calls if "npm" in args)
        self.assertEqual(runner.runuser_argv(npm_call), ["npm", "ci", "--omit=dev", "--ignore-scripts", "--no-audit", "--no-fund"])
        self.assertNotIn("GH_TOKEN", npm_opts["env"])
        self.assertTrue(npm_opts["cwd"].endswith("/.pi/agent/extensions/runtime"))

        # Verify legacy shims work on PATH.
        legacy_rex_shell = self.actual_run(
            ["/bin/bash", "-c", "command -v zsh; command -v pi"],
            env={"PATH": str(self.home / ".local/bin") + ":/usr/bin:/bin"},
            capture_output=True, text=True, check=True,
        )
        self.assertEqual(
            legacy_rex_shell.stdout.splitlines(),
            [str(self.home / ".local/bin/zsh"), str(self.home / ".local/bin/pi")],
        )
        self.assertIn(["usermod", "--shell", "/usr/local/bin/dino-zsh", "dev"], [args for args, _ in runner.calls])
        self.assertFalse(any(set(args) & {"restart", "stop", "start", "--now"} for args, _ in runner.calls))
        for path in [self.home / ".config/dino/manifest.json", self.home / ".config/dino/profile"]:
            self.assertNotIn("secret", path.read_text())

        # Re-applying identical state creates no backups.
        self._run_apply(payload)
        self.assertFalse((self.home / ".config/dino/backups").exists())

    def test_native_tailscale_reconciles_dropin_and_rex_service_symmetrically(self):
        payload = reload_payload()
        _, runner, _ = self._run_apply(payload)
        dropin = self.home / ".config/systemd/user/rex.service.d/dino.conf"
        original = dropin.read_bytes()
        self.assertNotIn(b"ExecStart=", original)
        self.assertNotIn(b"--tailscale", original)
        self.assertFalse(runner.rex_boot_enabled)

        unmanaged = dropin.with_name("tailscale.conf")
        unmanaged.write_bytes(b"[Service]\n# Unmanaged native Rex settings\n")
        unmanaged_original = unmanaged.read_bytes()

        # Enable Tailscale: dropin updated and rex.service enabled.
        payload["config"]["rex"]["tailscale"] = True
        payload["config"]["ssh"]["alias"] = "research-workspace"
        _, enable_runner, _ = self._run_apply(payload)

        command = (
            b"ExecStart=\n"
            b"ExecStart=%h/.local/state/dino/toolbox/bin/rex server run "
            b"--log-format text --tailscale --tailscale-hostname research-workspace\n"
        )
        self.assertEqual(dropin.read_bytes(), original + command)
        self.assertEqual(unmanaged.read_bytes(), unmanaged_original)
        manifest = json.loads((self.home / ".config/dino/manifest.json").read_text())
        self.assertIn("home:.config/systemd/user/rex.service.d/dino.conf", manifest["files"])
        self.assertNotIn("home:.config/systemd/user/rex.service.d/tailscale.conf", manifest["files"])

        user_argvs = [enable_runner.runuser_argv(args) for args, _ in enable_runner.calls if args[0] == "/usr/sbin/runuser"]
        self.assertIn(["systemctl", "--user", "daemon-reload"], user_argvs)
        self.assertEqual(user_argvs[-1], ["systemctl", "--user", "enable", "rex.service"])
        self.assertTrue(enable_runner.rex_boot_enabled)
        for args, _ in enable_runner.calls:
            self.assertFalse(set(args) & {"restart", "stop", "start", "on", "--now"})
            self.assertNotIn("install", args)

        # Flip Tailscale back to False: dropin restored and rex.service symmetrically disabled.
        payload["config"]["rex"]["tailscale"] = False
        disable_runner = FakeGuestRunner(store=self.store, home=self.home)
        disable_runner.rex_boot_enabled = True
        self._run_apply(payload, runner=disable_runner)
        disable_argvs = [disable_runner.runuser_argv(args) for args, _ in disable_runner.calls if args[0] == "/usr/sbin/runuser"]
        self.assertEqual(disable_argvs[-1], ["systemctl", "--user", "disable", "rex.service"])
        self.assertFalse(disable_runner.rex_boot_enabled)
        self.assertEqual(dropin.read_bytes(), original)
        self.assertEqual(unmanaged.read_bytes(), unmanaged_original)

    def test_native_tailscale_refuses_server_edits_to_managed_dropin_before_build(self):
        payload = reload_payload()
        self._run_apply(payload)
        dropin = self.home / ".config/systemd/user/rex.service.d/dino.conf"
        edited = dropin.read_bytes() + b"# server edit\n"
        dropin.write_bytes(edited)
        payload["config"]["rex"]["tailscale"] = True
        runner = FakeGuestRunner(store=self.store, home=self.home)
        with self.assertRaisesRegex(ValueError, "Server edits.*rex.service.d/dino.conf"):
            self._run_apply(payload, runner=runner)
        self.assertEqual(runner.calls, [])
        self.assertEqual(dropin.read_bytes(), edited)

    def test_native_tailscale_rebuild_installs_rex_and_emits_installing_rex_stage(self):
        payload = rebuild_request()
        payload["config"]["rex"]["tailscale"] = True
        _, runner, stages = self._run_apply(payload)
        self.assertEqual(stages, [
            "building-toolbox", "installing-pi-dependencies", "applying-configuration", "installing-rex",
        ])
        user_argvs = [runner.runuser_argv(args) for args, _ in runner.calls if args[0] == "/usr/sbin/runuser"]
        self.assertIn(["rex", "terminfo", "setup"], user_argvs)
        self.assertIn(["rex", "server", "install"], user_argvs)
        self.assertIn(["systemctl", "--user", "daemon-reload"], user_argvs)
        self.assertEqual(user_argvs[-1], ["systemctl", "--user", "enable", "rex.service"])
        for argv in user_argvs:
            self.assertFalse(set(argv) & {"restart", "stop", "start", "--now", "--tailscale"})
        dropin = self.home / ".config/systemd/user/rex.service.d/dino.conf"
        self.assertIn("--tailscale-hostname dino-workspace", dropin.read_text())

    def test_retained_manifest_with_empty_production_dependencies_removes_stale_modules_without_npm(self):
        for manifest in [b'{"dependencies":{}}', b'{"optionalDependencies":{}}', b'{"devDependencies":{"test":"1"}}']:
            with self.subTest(manifest=manifest):
                payload = reload_payload()
                payload["configFiles"] = [upload(".pi/agent/package.json", b'{"dependencies":{"example":"1.0.0"}}')]
                self._run_apply(payload)
                modules = self.home / ".pi/agent/node_modules"
                self.assertTrue((modules / "runtime.js").is_file())
                payload["configFiles"] = [upload(".pi/agent/package.json", manifest)]
                _, runner, _ = self._run_apply(payload)
                self.assertTrue(modules.is_dir())
                self.assertEqual(list(modules.iterdir()), [])
                self.assertFalse(any("npm" in args for args, _ in runner.calls))
                self.assertFalse(list((self.home / ".config/dino").glob("staging-*")))

    def test_removed_manifest_keeps_runtime_cache_without_installing_or_deleting_it(self):
        payload = reload_payload()
        payload["configFiles"] = [upload(".pi/agent/package.json", b'{"dependencies":{"example":"1.0.0"}}')]
        self._run_apply(payload)
        payload["configFiles"] = []
        _, runner, _ = self._run_apply(payload)
        self.assertFalse((self.home / ".pi/agent/package.json").exists())
        self.assertEqual((self.home / ".pi/agent/node_modules/runtime.js").read_text(), "installed")
        self.assertFalse(any("npm" in args for args, _ in runner.calls))

    def test_removed_environment_keys_are_unset_even_in_new_shells_from_stale_rex_parent(self):
        payload = reload_payload()
        payload["credentials"] = {"environment": {"OLD_TOKEN": "old", "CURRENT_TOKEN": "before"}, "files": []}
        self._run_apply(payload)
        payload["credentials"] = {"environment": {"CURRENT_TOKEN": "after"}}
        self._run_apply(payload)
        self._run_apply(payload)
        exports = (self.home / ".config/dino/environment").read_text()
        self.assertIn("unset OLD_TOKEN", exports)
        self.assertNotIn("OLD_TOKEN", (self.home / ".config/dino/systemd-environment").read_text())
        manifest = json.loads((self.home / ".config/dino/manifest.json").read_text())
        self.assertEqual(manifest["environmentKeys"], ["CURRENT_TOKEN", "OLD_TOKEN"])
        result = self.actual_run(
            ["bash", "-c", '. "$1"; test "${OLD_TOKEN+x}" != x; test "$CURRENT_TOKEN" = after', "bash", str(self.home / ".config/dino/environment")],
            env={"PATH": "/usr/bin:/bin", "OLD_TOKEN": "inherited", "CURRENT_TOKEN": "inherited"},
            capture_output=True, text=True, check=True,
        )
        self.assertEqual(result.stdout, "")

    def test_first_adoption_scrubs_keys_from_legacy_dino_environment(self):
        state = self.home / ".config/dino"
        state.mkdir(parents=True)
        (state / "environment").write_text("export OLD_TOKEN='old\\nvalue'\n")
        payload = reload_payload()
        payload["credentials"] = {"environment": {"CURRENT_TOKEN": "new"}}
        self._run_apply(payload)
        exports = (state / "environment").read_text()
        self.assertIn("unset OLD_TOKEN", exports)
        self.assertIn("export CURRENT_TOKEN=new", exports)
        manifest = json.loads((state / "manifest.json").read_text())
        self.assertEqual(manifest["environmentKeys"], ["CURRENT_TOKEN", "OLD_TOKEN"])

    def test_whole_transaction_conflict_is_checked_before_building(self):
        (self.home / ".zshrc").write_text("server edit")
        payload = reload_payload()
        payload["configFiles"] = [upload(".zshrc", b"local")]
        runner = FakeGuestRunner(store=self.store, home=self.home)
        with self.assertRaisesRegex(ValueError, "Server edits"):
            self._run_apply(payload, runner=runner)
        self.assertEqual(runner.calls, [])


if __name__ == "__main__":
    unittest.main()
