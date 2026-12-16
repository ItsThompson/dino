import json
import os
import shlex
import subprocess
import tempfile
import unittest
from functools import partial
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from fixtures import rebuild_request
from test_upload_validation import credential_upload, upload
from guest_apply import apply
from guest_toolbox import REQUIRED_TOOLS, Toolbox


class ApplyTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.home = self.root / "home"
        self.workspace = self.root / "workspace"
        self.system = self.root / "system"
        self.store_root = self.root / "store"
        for directory in [self.home, self.workspace, self.system / "etc", self.system / "usr/local/bin", self.store_root]:
            directory.mkdir(parents=True)
        self.account = SimpleNamespace(pw_name="dev", pw_dir=str(self.home), pw_uid=os.getuid(), pw_gid=os.getgid())
        self.store = self.store_root / "built-toolbox"
        (self.store / "bin").mkdir(parents=True)
        for binary in REQUIRED_TOOLS:
            executable = self.store / "bin" / binary
            executable.write_text("#!/bin/sh\nexit 0\n")
            executable.chmod(0o755)
        self.calls = []
        self.actual_run = subprocess.run
        self.fail_build = False
        self.fail_npm = False
        self.fail_shell = False
        self.fail_rex_enable = False
        self.rex_boot_enabled = False
        self.before_shell_failure = None
        process_patch = patch("guest_runtime.subprocess.run", side_effect=self.run_process)
        process_patch.start()
        self.addCleanup(process_patch.stop)

    def run_process(self, args, **options):
        self.calls.append((args, options))
        script = args[-1] if args[0] == "/usr/sbin/runuser" else ""
        tokens = shlex.split(script.removeprefix("set -eu; "))
        code = 0
        if "--out-link" in tokens:
            self.assertIn("--no-update-lock-file", tokens)
            self.assertIn("--no-write-lock-file", tokens)
            self.assertIn("-i", tokens)
            self.assertFalse(any(token == "HOME=" + str(self.home) for token in tokens))
            nix_source = Path(tokens[-1].removeprefix("path:").removesuffix("#default"))
            self.assertEqual((nix_source / "flake.nix").read_bytes(), b"{}")
            self.assertFalse((nix_source / ".pi").exists())
            if self.fail_build:
                code = 1
            else:
                Path(tokens[tokens.index("--out-link") + 1]).symlink_to(self.store)
        elif "--profile" in tokens:
            self.assertNotIn("--upgrade", tokens)
            profile = Path(tokens[tokens.index("--profile") + 1])
            self.assertEqual(profile, self.home / ".local/state/dino/toolbox")
            if profile.is_symlink():
                profile.unlink()
            profile.symlink_to(tokens[-1])
        elif "npm " in script:
            self.assertIn("--omit=dev --ignore-scripts --no-audit --no-fund", script)
            self.assertNotIn("GH_TOKEN", options["env"])
            directory = Path(script.split("; cd ", 1)[1].split("; npm", 1)[0].strip("'"))
            if self.fail_npm:
                code = 1
            else:
                modules = directory / "node_modules"
                modules.mkdir()
                (modules / "runtime.js").write_text("installed")
        elif script == "systemctl --user enable rex.service":
            self.rex_boot_enabled = True
            if self.fail_rex_enable:
                code = 1
        elif args[0] == "usermod" and self.fail_shell:
            if self.before_shell_failure is not None:
                self.before_shell_failure()
            code = 1
        return subprocess.CompletedProcess(args, code, stdout="", stderr="suppressed-private-error")

    def payload(self):
        payload = rebuild_request()
        payload["operation"] = "reload"
        del payload["authorizedKey"]
        return payload

    def apply(self, payload):
        return apply(
            self.account, payload, workspace=self.workspace, system_root=self.system,
            toolbox_factory=partial(Toolbox, store_root=self.store_root),
        )

    def test_reload_stages_tools_and_dependencies_preserves_sessions_and_keeps_git_settings(self):
        payload = self.payload()
        payload["configFiles"] = [
            upload(".gitconfig", b"[core]\n\tpager = delta\n"),
            upload(".zshrc", b"export EDITOR=nvim\n"),
            upload(".pi/agent/extensions/runtime/package.json", b'{"dependencies":{"example":"1.0.0"}}'),
            upload(".pi/agent/extensions/runtime/package-lock.json", b"{}"),
        ]
        payload["credentials"] = {"environment": {"GH_TOKEN": "super-secret"}, "files": [credential_upload(".pi/agent/auth.json", b"secret-token")]}
        sessions = self.home / ".pi/agent/sessions"
        sessions.mkdir(parents=True)
        (sessions / "active.json").write_text("live")
        result = self.apply(payload)
        self.assertTrue(result["restartRequired"])
        self.assertEqual(result["message"], "Applied. Open new shells for environment changes. Run Pi /reload yourself for configuration changes. Reinstall or restart Rex manually if needed; existing sessions stay running.")
        self.assertEqual((sessions / "active.json").read_text(), "live")
        self.assertEqual((self.home / ".gitconfig").read_bytes(), b"[core]\n\tpager = delta\n")
        self.assertIn("gh auth git-credential", (self.system / "etc/gitconfig.dino").read_text())
        self.assertEqual((self.home / ".pi/agent/extensions/runtime/node_modules/runtime.js").read_text(), "installed")
        self.assertIn(".local/state/dino/toolbox/bin", (self.home / ".config/dino/profile").read_text())
        self.assertEqual((self.system / "usr/local/bin/dino-zsh").readlink(), self.home / ".local/state/dino/toolbox/bin/zsh")
        self.assertIn("/usr/local/bin/dino-zsh", (self.system / "etc/shells").read_text())
        legacy_rex_shell = self.actual_run(
            ["/bin/bash", "-c", "command -v zsh; command -v pi"],
            env={"PATH": str(self.home / ".local/bin") + ":/usr/bin:/bin"},
            capture_output=True, text=True, check=True,
        )
        self.assertEqual(legacy_rex_shell.stdout.splitlines(), [str(self.home / ".local/bin/zsh"), str(self.home / ".local/bin/pi")])
        self.assertIn(["usermod", "--shell", "/usr/local/bin/dino-zsh", "dev"], [args for args, _ in self.calls])
        self.assertFalse(any("restart" in " ".join(args) or "stop" in " ".join(args) for args, _ in self.calls))
        for path in [self.home / ".config/dino/manifest.json", self.home / ".config/dino/profile"]:
            self.assertNotIn("secret", path.read_text())
        self.apply(payload)
        self.assertFalse((self.home / ".config/dino/backups").exists())

    def test_native_tailscale_updates_managed_dropin_without_changing_running_rex(self):
        payload = self.payload()
        self.apply(payload)
        dropin = self.home / ".config/systemd/user/rex.service.d/dino.conf"
        original = dropin.read_bytes()
        self.assertNotIn(b"ExecStart=", original)
        self.assertNotIn(b"--tailscale", original)
        unmanaged = dropin.with_name("tailscale.conf")
        unmanaged.write_bytes(b"[Service]\n# Unmanaged native Rex settings\n")
        unmanaged_original = unmanaged.read_bytes()
        payload["config"]["rex"]["tailscale"] = True
        payload["config"]["ssh"]["alias"] = "research-workspace"
        self.calls.clear()

        self.apply(payload)

        command = b"ExecStart=\nExecStart=%h/.local/state/dino/toolbox/bin/rex server run --log-format text --tailscale --tailscale-hostname research-workspace\n"
        self.assertEqual(dropin.read_bytes(), original + command)
        self.assertEqual(unmanaged.read_bytes(), unmanaged_original)
        manifest = json.loads((self.home / ".config/dino/manifest.json").read_text())
        self.assertIn("home:.config/systemd/user/rex.service.d/dino.conf", manifest["files"])
        self.assertNotIn("home:.config/systemd/user/rex.service.d/tailscale.conf", manifest["files"])
        scripts = [args[-1] for args, _ in self.calls if args[0] == "/usr/sbin/runuser"]
        self.assertIn("systemctl --user daemon-reload", scripts)
        self.assertEqual(scripts[-1], "systemctl --user enable rex.service")
        self.assertEqual(self.calls[-1][0][-1], "systemctl --user enable rex.service")
        self.assertTrue(self.rex_boot_enabled)
        for args, _ in self.calls:
            self.assertFalse(set(shlex.split(" ".join(args))) & {"restart", "stop", "start", "on", "--now"})
            self.assertNotIn("rex server install", " ".join(args))
        self.assertFalse(any("--allow-anonymous" in script or "--tailscale-allow-tailnet-members" in script for script in scripts))
        payload["config"]["rex"]["tailscale"] = False
        self.calls.clear()
        self.apply(payload)
        self.assertTrue(self.rex_boot_enabled)
        self.assertFalse(any(set(shlex.split(" ".join(args))) & {"enable", "disable"} for args, _ in self.calls))
        self.assertEqual(dropin.read_bytes(), original)
        self.assertEqual(unmanaged.read_bytes(), unmanaged_original)

    def test_native_tailscale_change_rolls_back_dropin_and_manifest_bytes_after_late_failure(self):
        payload = self.payload()
        for enabled in [False, True]:
            with self.subTest(previously_enabled=enabled):
                payload["config"]["rex"]["tailscale"] = enabled
                self.apply(payload)
                dropin = self.home / ".config/systemd/user/rex.service.d/dino.conf"
                manifest = self.home / ".config/dino/manifest.json"
                original = dropin.read_bytes()
                original_manifest = manifest.read_bytes()
                payload["config"]["rex"]["tailscale"] = not enabled
                self.fail_shell = True
                self.calls.clear()
                self.before_shell_failure = lambda: self.assertNotEqual(dropin.read_bytes(), original)
                with self.assertRaisesRegex(RuntimeError, "Guest command failed"):
                    self.apply(payload)
                self.assertEqual(dropin.read_bytes(), original)
                self.assertEqual(dropin.stat().st_mode & 0o777, 0o644)
                self.assertEqual(manifest.read_bytes(), original_manifest)
                self.assertFalse(any(args[-1] == "systemctl --user enable rex.service" for args, _ in self.calls))
                self.assertEqual(self.calls[-1][0][-1], "systemctl --user daemon-reload")
                self.fail_shell = False

    def test_failed_boot_enable_restores_dropin_and_reloads_previous_flags_without_disabling_services(self):
        payload = self.payload()
        self.apply(payload)
        dropin = self.home / ".config/systemd/user/rex.service.d/dino.conf"
        manifest = self.home / ".config/dino/manifest.json"
        original = dropin.read_bytes()
        original_manifest = manifest.read_bytes()
        payload["config"]["rex"]["tailscale"] = True
        self.fail_rex_enable = True
        self.calls.clear()

        with self.assertRaisesRegex(RuntimeError, "Guest command failed"):
            self.apply(payload)

        self.assertTrue(self.rex_boot_enabled)
        self.assertEqual(dropin.read_bytes(), original)
        self.assertEqual(manifest.read_bytes(), original_manifest)
        self.assertEqual(self.calls[-1][0][-1], "systemctl --user daemon-reload")
        self.assertFalse(any(set(shlex.split(" ".join(args))) & {"disable", "start", "stop", "restart", "--now"} for args, _ in self.calls))
        self.assertFalse(any("rex.socket" in " ".join(args) for args, _ in self.calls))

    def test_native_tailscale_refuses_server_edits_to_managed_dropin_before_build(self):
        payload = self.payload()
        self.apply(payload)
        dropin = self.home / ".config/systemd/user/rex.service.d/dino.conf"
        edited = dropin.read_bytes() + b"# server edit\n"
        dropin.write_bytes(edited)
        payload["config"]["rex"]["tailscale"] = True
        self.calls.clear()
        with self.assertRaisesRegex(ValueError, "Server edits.*rex.service.d/dino.conf"):
            self.apply(payload)
        self.assertEqual(self.calls, [])
        self.assertEqual(dropin.read_bytes(), edited)

    def test_native_tailscale_rebuild_installs_rex_without_unsupported_server_flags(self):
        payload = rebuild_request()
        payload["config"]["rex"]["tailscale"] = True
        self.apply(payload)
        scripts = [args[-1] for args, _ in self.calls if args[0] == "/usr/sbin/runuser"]
        self.assertIn("set -eu; rex terminfo setup; rex server install", scripts)
        self.assertIn("systemctl --user daemon-reload", scripts)
        self.assertEqual(scripts[-1], "systemctl --user enable rex.service")
        for script in scripts:
            self.assertNotIn("--tailscale", script)
            self.assertFalse(set(shlex.split(script)) & {"restart", "stop", "start", "on", "--now"})
        dropin = self.home / ".config/systemd/user/rex.service.d/dino.conf"
        self.assertIn("--tailscale-hostname dino-workspace", dropin.read_text())

    def test_build_or_npm_stage_failure_keeps_original_state_and_allows_retry(self):
        payload = self.payload()
        payload["configFiles"] = [upload(".zshrc", b"old")]
        self.apply(payload)
        original_manifest = (self.home / ".config/dino/manifest.json").read_bytes()
        payload["configFiles"] = [upload(".zshrc", b"new"), upload(".pi/agent/package.json", b'{"dependencies":{"example":"1.0.0"}}')]
        for failure in ["fail_build", "fail_npm"]:
            setattr(self, failure, True)
            with self.subTest(failure=failure), self.assertRaisesRegex(RuntimeError, "Guest command failed"):
                self.apply(payload)
            setattr(self, failure, False)
            self.assertEqual((self.home / ".zshrc").read_bytes(), b"old")
            self.assertEqual((self.home / ".config/dino/manifest.json").read_bytes(), original_manifest)
            self.assertEqual((self.home / ".local/state/dino/toolbox").resolve(), self.store)
            self.assertFalse(list((self.home / ".config/dino").glob("staging-*")))
        self.assertTrue(self.apply(payload)["restartRequired"])
        self.assertEqual((self.home / ".zshrc").read_bytes(), b"new")

    def test_retained_manifest_with_empty_production_dependencies_removes_stale_modules_without_npm(self):
        for manifest in [b'{"dependencies":{}}', b'{"optionalDependencies":{}}', b'{"devDependencies":{"test":"1"}}']:
            with self.subTest(manifest=manifest):
                payload = self.payload()
                payload["configFiles"] = [upload(".pi/agent/package.json", b'{"dependencies":{"example":"1.0.0"}}')]
                self.apply(payload)
                modules = self.home / ".pi/agent/node_modules"
                self.assertTrue((modules / "runtime.js").is_file())
                payload["configFiles"] = [upload(".pi/agent/package.json", manifest)]
                self.calls.clear()
                self.apply(payload)
                self.assertTrue(modules.is_dir())
                self.assertEqual(list(modules.iterdir()), [])
                self.assertFalse(any("npm " in args[-1] for args, _ in self.calls))
                self.assertFalse(list((self.home / ".config/dino").glob("staging-*")))

    def test_shared_library_dependencies_are_staged_and_restored_after_late_failure(self):
        payload = self.payload()
        manifest = ".pi/agent/lib/rex-terminal/package.json"
        original = b'{"dependencies":{"zod":"4.0.0"}}'
        payload["configFiles"] = [upload(manifest, original)]
        self.apply(payload)
        modules = self.home / ".pi/agent/lib/rex-terminal/node_modules/runtime.js"
        self.assertEqual(modules.read_text(), "installed")
        modules.write_text("original-library-runtime")
        payload["configFiles"] = [upload(manifest, b'{"dependencies":{"zod":"4.1.0"}}')]
        self.fail_shell = True
        self.before_shell_failure = lambda: self.assertEqual(modules.read_text(), "installed")

        with self.assertRaisesRegex(RuntimeError, "Guest command failed"):
            self.apply(payload)

        self.assertEqual(modules.read_text(), "original-library-runtime")
        self.assertEqual((self.home / manifest).read_bytes(), original)
        self.assertFalse(list((self.home / ".config/dino").glob("staging-*")))

    def test_shared_library_install_failure_preserves_existing_deployment(self):
        payload = self.payload()
        manifest = ".pi/agent/lib/rex-terminal/package.json"
        original = b'{"dependencies":{"zod":"4.0.0"}}'
        payload["configFiles"] = [upload(manifest, original)]
        self.apply(payload)
        modules = self.home / ".pi/agent/lib/rex-terminal/node_modules/runtime.js"
        self.assertEqual(modules.read_text(), "installed")
        payload["configFiles"] = [upload(manifest, b'{"dependencies":{"zod":"4.1.0"}}')]
        self.fail_npm = True

        with self.assertRaisesRegex(RuntimeError, "Guest command failed"):
            self.apply(payload)

        self.assertEqual(modules.read_text(), "installed")
        self.assertEqual((self.home / manifest).read_bytes(), original)
        self.assertFalse(list((self.home / ".config/dino").glob("staging-*")))

    def test_empty_dependency_replacement_restores_old_runtime_after_late_failure(self):
        payload = self.payload()
        original = b'{"dependencies":{"example":"1.0.0"}}'
        payload["configFiles"] = [upload(".pi/agent/package.json", original)]
        self.apply(payload)
        modules = self.home / ".pi/agent/node_modules"
        (modules / "runtime.js").write_text("original-runtime")
        payload["configFiles"] = [upload(".pi/agent/package.json", b'{"devDependencies":{"test":"1"}}')]
        self.fail_shell = True
        self.before_shell_failure = lambda: self.assertEqual(list(modules.iterdir()), [])
        self.calls.clear()
        with self.assertRaisesRegex(RuntimeError, "Guest command failed"):
            self.apply(payload)
        self.assertEqual((modules / "runtime.js").read_text(), "original-runtime")
        self.assertEqual((self.home / ".pi/agent/package.json").read_bytes(), original)
        self.assertFalse(any("npm " in args[-1] for args, _ in self.calls))
        self.assertFalse(list((self.home / ".config/dino").glob("staging-*")))

    def test_removed_manifest_keeps_runtime_cache_without_installing_or_deleting_it(self):
        payload = self.payload()
        payload["configFiles"] = [upload(".pi/agent/package.json", b'{"dependencies":{"example":"1.0.0"}}')]
        self.apply(payload)
        payload["configFiles"] = []
        self.calls.clear()
        self.apply(payload)
        self.assertFalse((self.home / ".pi/agent/package.json").exists())
        self.assertEqual((self.home / ".pi/agent/node_modules/runtime.js").read_text(), "installed")
        self.assertFalse(any("npm " in args[-1] for args, _ in self.calls))

    def test_late_failure_restores_previous_files_credentials_profile_and_runtime_dependencies(self):
        payload = self.payload()
        payload["configFiles"] = [upload(".zshrc", b"old"), upload(".pi/agent/package.json", b'{"dependencies":{"example":"1.0.0"}}')]
        payload["credentials"] = {"environment": {"GH_TOKEN": "old-token"}, "files": []}
        self.apply(payload)
        modules = self.home / ".pi/agent/node_modules/runtime.js"
        modules.write_text("old-runtime")
        old_store = self.store
        self.store = self.store_root / "second-toolbox"
        (self.store / "bin").mkdir(parents=True)
        for binary in REQUIRED_TOOLS:
            (self.store / "bin" / binary).symlink_to(old_store / "bin" / binary)
        payload["configFiles"][0] = upload(".zshrc", b"new")
        payload["credentials"]["environment"]["GH_TOKEN"] = "new-token"
        self.fail_shell = True
        with self.assertRaisesRegex(RuntimeError, "Guest command failed"):
            self.apply(payload)
        self.assertEqual((self.home / ".zshrc").read_bytes(), b"old")
        self.assertEqual((self.home / ".local/state/dino/toolbox").resolve(), old_store)
        self.assertEqual(modules.read_text(), "old-runtime")
        self.assertIn("old-token", (self.home / ".config/dino/environment").read_text())
        self.assertNotIn("new-token", (self.home / ".config/dino/environment").read_text())

    def test_failed_dependency_restore_keeps_private_original_backup_and_reports_recovery_path(self):
        payload = self.payload()
        payload["configFiles"] = [upload(".pi/agent/package.json", b'{"dependencies":{"example":"1.0.0"}}')]
        payload["credentials"] = {"environment": {"GH_TOKEN": "original-secret"}, "files": [credential_upload(".pi/agent/auth.json", b"original-auth-secret")]}
        self.apply(payload)
        modules = self.home / ".pi/agent/node_modules"
        (modules / "runtime.js").write_text("only-original-copy")
        payload["credentials"] = {"environment": {"GH_TOKEN": "replacement-secret"}, "files": [credential_upload(".pi/agent/auth.json", b"replacement-auth-secret")]}
        rename = os.rename
        failures = []
        def fail_switch_and_restore(source, destination, **options):
            if destination == "node_modules" and Path(source).name == "node_modules" and "switch" not in failures:
                failures.append("switch")
                raise OSError("runtime switch failed")
            if destination == "node_modules" and Path(source).name == "node-modules-backup-0" and "restore" not in failures:
                failures.append("restore")
                raise OSError("runtime restore failed")
            return rename(source, destination, **options)
        with patch("os.rename", side_effect=fail_switch_and_restore), self.assertRaisesRegex(RuntimeError, "rollback incomplete.*recovery directory:") as failed:
            self.apply(payload)
        self.assertEqual(failures, ["switch", "restore"])
        recovery = Path(str(failed.exception).split("recovery directory: ", 1)[1])
        self.assertEqual(recovery.parent, self.home / ".config/dino")
        self.assertTrue(recovery.is_dir())
        self.assertEqual(recovery.stat().st_mode & 0o777, 0o700)
        self.assertEqual(recovery.stat().st_uid, self.account.pw_uid)
        self.assertEqual(recovery.stat().st_gid, self.account.pw_gid)
        self.assertEqual((recovery / "node-modules-backup-0/runtime.js").read_text(), "only-original-copy")
        for path in recovery.rglob("*"):
            if path.is_file():
                self.assertNotIn(b"original-secret", path.read_bytes())
                self.assertNotIn(b"replacement-secret", path.read_bytes())
                self.assertNotIn(b"original-auth-secret", path.read_bytes())
                self.assertNotIn(b"replacement-auth-secret", path.read_bytes())
        self.assertFalse((self.home / ".config/dino/backups").exists())
        self.assertEqual((self.home / ".pi/agent/auth.json").read_bytes(), b"original-auth-secret")

    def test_file_transaction_incomplete_rollback_also_retains_private_stage(self):
        payload = self.payload()
        payload["configFiles"] = [upload(".zshrc", b"old")]
        self.apply(payload)
        payload["configFiles"] = [upload(".zshrc", b"new")]
        replace = os.replace
        def fail_write_and_restore(source, destination, **options):
            if destination == ".zshrc":
                raise OSError("file write and restoration unavailable")
            return replace(source, destination, **options)
        with patch("os.replace", side_effect=fail_write_and_restore), self.assertRaisesRegex(RuntimeError, "rollback incomplete.*recovery directory:") as failed:
            self.apply(payload)
        recovery = Path(str(failed.exception).split("recovery directory: ", 1)[1])
        self.assertTrue(recovery.is_dir())
        self.assertEqual(recovery.stat().st_mode & 0o777, 0o700)
        self.assertEqual(recovery.stat().st_uid, self.account.pw_uid)
        self.assertEqual((self.home / ".zshrc").read_bytes(), b"old")

    def test_removed_environment_keys_are_unset_even_in_new_shells_from_stale_rex_parent(self):
        payload = self.payload()
        payload["credentials"] = {"environment": {"OLD_TOKEN": "old", "CURRENT_TOKEN": "before"}, "files": []}
        self.apply(payload)
        payload["credentials"] = {"environment": {"CURRENT_TOKEN": "after"}}
        self.apply(payload)
        self.apply(payload)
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
        payload = self.payload()
        payload["credentials"] = {"environment": {"CURRENT_TOKEN": "new"}}
        self.apply(payload)
        exports = (state / "environment").read_text()
        self.assertIn("unset OLD_TOKEN", exports)
        self.assertIn("export CURRENT_TOKEN=new", exports)
        manifest = json.loads((state / "manifest.json").read_text())
        self.assertEqual(manifest["environmentKeys"], ["CURRENT_TOKEN", "OLD_TOKEN"])

    def selected(self, files, *, toolbox=False):
        payload = self.payload()
        payload["configFiles"] = files
        payload["selection"] = {"files": [item["destination"] for item in files], "toolbox": toolbox}
        if not toolbox:
            payload["nixFiles"] = []
        return payload

    def test_selected_viewer_and_toolbox_preserve_unselected_state_and_later_lockfile_conflict(self):
        viewer = ".config/nvim/lua/viewer.lua"
        lock = ".config/nvim/lazy-lock.json"
        secret = ".pi/agent/auth.json"
        payload = self.payload()
        payload["configFiles"] = [upload(viewer, b"old viewer"), upload(lock, b"old lock"), upload(".zshrc")]
        payload["nixFiles"].append({"path": "old.nix", "content": "e30="})
        payload["credentials"] = {"environment": {"TOKEN": "secret"}, "files": [credential_upload(secret, b"auth")]}
        self.apply(payload)
        manifest = self.home / ".config/dino/manifest.json"
        baseline = json.loads(manifest.read_text())
        (self.home / lock).write_bytes(b"server lock")
        (self.home / ".zshrc").write_bytes(b"server shell config")
        # Reading any of these paths through SafeTree would fail.
        for path in [self.home / secret, self.home / ".config/dino/environment", self.home / ".config/dino/profile", self.workspace / "old.nix"]:
            path.unlink()
            path.symlink_to(self.root / "absent")
        (self.store / "bin/fancy-cat").symlink_to(self.store / "bin/git")
        self.calls.clear()
        selected = self.selected([upload(viewer, b"new viewer")], toolbox=True)
        selected["nixFiles"][1]["content"] = "bmV3"
        self.apply(selected)
        self.assertTrue((self.home / ".local/bin/fancy-cat").is_symlink())
        self.assertEqual((self.workspace / "flake.lock").read_bytes(), b"new")
        self.assertEqual((self.home / viewer).read_bytes(), b"new viewer")
        self.assertEqual((self.home / ".zshrc").read_bytes(), b"server shell config")
        updated = json.loads(manifest.read_text())
        self.assertNotEqual(updated["files"]["home:" + viewer], baseline["files"]["home:" + viewer])
        baseline["files"]["home:" + viewer] = updated["files"]["home:" + viewer]
        baseline["files"]["nix:flake.lock"] = updated["files"]["nix:flake.lock"]
        baseline["toolboxBins"] = sorted([*baseline["toolboxBins"], "fancy-cat"])
        self.assertEqual(updated, baseline)

        self.calls.clear()
        next_reload = self.selected([upload(lock, b"local lock")])
        with self.assertRaisesRegex(ValueError, "Server edits.*lazy-lock"):
            self.apply(next_reload)
        self.assertEqual((self.home / lock).read_bytes(), b"server lock")
        self.assertEqual(json.loads(manifest.read_text()), updated)
        next_reload["force"] = True
        result = self.apply(next_reload)
        self.assertEqual((self.home / result["backup"] / "home" / lock).read_bytes(), b"server lock")
        self.assertEqual((self.home / lock).read_bytes(), b"local lock")
        self.assertEqual(self.calls, [])

    def test_selected_package_manifest_skips_runtime_and_defers_legacy_environment_adoption(self):
        state = self.home / ".config/dino"
        state.mkdir(parents=True)
        legacy = state / "environment"
        legacy.symlink_to(self.root / "absent")
        package = upload(".pi/agent/package.json", b'{"dependencies":{"example":"1.0.0"}}')
        self.apply(self.selected([package]))
        self.assertEqual(self.calls, [])
        self.assertFalse((self.home / ".pi/agent/node_modules").exists())
        self.assertTrue(legacy.is_symlink())
        self.assertFalse((self.system / "etc/gitconfig.dino").exists())
        legacy.unlink()
        legacy.write_text("export OLD_TOKEN=legacy\n")
        self.apply(self.payload())
        self.assertIn("unset OLD_TOKEN", legacy.read_text())

    def test_selected_switch_failure_restores_toolbox_files_shims_and_manifest(self):
        payload = self.payload()
        payload["configFiles"] = [upload("viewer", b"old")]
        self.apply(payload)
        original = self.store
        self.store = self.store_root / "new-toolbox"
        (self.store / "bin").mkdir(parents=True)
        for name in [*REQUIRED_TOOLS, "adding", "failing"]:
            (self.store / "bin" / name).symlink_to(original / "bin/git")
        manifest = self.home / ".config/dino/manifest.json"
        before = manifest.read_bytes()
        selected = self.selected([upload("viewer", b"new")], toolbox=True)
        selected["nixFiles"][1]["content"] = "bmV3"
        replace = os.replace

        def fail_shim(source, destination, **options):
            if destination == "failing":
                raise OSError("shim write failed")
            return replace(source, destination, **options)

        with patch("os.replace", side_effect=fail_shim), self.assertRaisesRegex(OSError, "shim write failed"):
            self.apply(selected)
        self.assertEqual(manifest.read_bytes(), before)
        self.assertEqual((self.home / "viewer").read_bytes(), b"old")
        self.assertEqual((self.workspace / "flake.lock").read_bytes(), b"{}")
        self.assertEqual((self.home / ".local/state/dino/toolbox").resolve(), original)
        self.assertFalse((self.home / ".local/bin/adding").is_symlink())
        self.assertFalse((self.home / ".local/bin/failing").is_symlink())

    def test_files_only_write_failure_restores_earlier_writes_and_manifest(self):
        self.apply(self.selected([upload("first", b"old")]))
        manifest = self.home / ".config/dino/manifest.json"
        before = manifest.read_bytes()
        replace = os.replace

        def fail_new_file(source, destination, **options):
            if destination == "second":
                raise OSError("disk full")
            return replace(source, destination, **options)

        selected = self.selected([upload("first", b"new"), upload("second")])
        with patch("os.replace", side_effect=fail_new_file), self.assertRaisesRegex(OSError, "disk full"):
            self.apply(selected)
        self.assertEqual((self.home / "first").read_bytes(), b"old")
        self.assertFalse((self.home / "second").exists())
        self.assertEqual(manifest.read_bytes(), before)
        self.assertEqual(self.calls, [])

    def test_toolbox_only_checks_workspace_files_before_build(self):
        self.apply(self.payload())
        lock = self.workspace / "flake.lock"
        lock.write_bytes(b"server")
        self.calls.clear()
        selected = self.selected([], toolbox=True)
        with self.assertRaisesRegex(ValueError, "Server edits.*nix:flake.lock"):
            self.apply(selected)
        self.assertEqual(self.calls, [])
        self.assertEqual(lock.read_bytes(), b"server")
        selected["force"] = True
        result = self.apply(selected)
        self.assertEqual((self.home / result["backup"] / "nix/flake.lock").read_bytes(), b"server")
        self.assertEqual(lock.read_bytes(), b"{}")

    def test_selected_file_conflicts_on_server_deletion_but_skips_matching_contents_and_mode(self):
        selected = self.selected([upload("viewer", b"old")])
        self.apply(selected)
        path = self.home / "viewer"
        path.unlink()
        selected["configFiles"] = [upload("viewer", b"new", 0o755)]
        with self.assertRaisesRegex(ValueError, "Server edits.*viewer"):
            self.apply(selected)
        self.assertFalse(path.exists())
        path.write_bytes(b"new")
        path.chmod(0o755)
        self.assertEqual(self.apply(selected)["changedFiles"], 0)
        self.assertEqual(self.calls, [])

    def test_selected_file_cannot_overlap_an_unselected_baseline_after_server_deletion(self):
        self.apply(self.selected([upload("parent")]))
        (self.home / "parent").unlink()
        selected = self.selected([upload("parent/child")])
        selected["force"] = True
        with self.assertRaisesRegex(ValueError, "overlap"):
            self.apply(selected)
        self.assertFalse((self.home / "parent").exists())
        self.apply(self.selected([upload("nested/ordinary")]))
        (self.home / "nested/ordinary").unlink()
        (self.home / "nested").rmdir()
        with self.assertRaisesRegex(ValueError, "overlap"):
            self.apply(self.selected([upload("nested")]))
        self.assertFalse((self.home / "nested").exists())

    def test_whole_transaction_conflict_is_checked_before_building(self):
        (self.home / ".zshrc").write_text("server edit")
        payload = self.payload()
        payload["configFiles"] = [upload(".zshrc", b"local")]
        with self.assertRaisesRegex(ValueError, "Server edits"):
            self.apply(payload)
        self.assertEqual(self.calls, [])
