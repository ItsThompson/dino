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
from test_upload_validation import upload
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
        elif args[0] == "usermod" and self.fail_shell:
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
        payload["credentials"] = {"environment": {"GH_TOKEN": "super-secret"}, "files": [upload(".pi/agent/auth.json", b"secret-token")]}
        sessions = self.home / ".pi/agent/sessions"
        sessions.mkdir(parents=True)
        (sessions / "active.json").write_text("live")
        result = self.apply(payload)
        self.assertTrue(result["restartRequired"])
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

    def test_whole_transaction_conflict_is_checked_before_building(self):
        (self.home / ".zshrc").write_text("server edit")
        payload = self.payload()
        payload["configFiles"] = [upload(".zshrc", b"local")]
        with self.assertRaisesRegex(ValueError, "Server edits"):
            self.apply(payload)
        self.assertEqual(self.calls, [])
