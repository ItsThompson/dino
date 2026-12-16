import json
import os
import unittest
from unittest.mock import patch

from guest_test_helpers import (
    FakeGuestRunner, GuestApplyTestCase, make_toolbox_store, reload_payload, selective_payload,
)
from test_upload_validation import credential_upload, upload


class GuestApplySelectiveTests(GuestApplyTestCase):

    def test_selective_toolbox_deletes_removed_nix_files_while_preserving_unselected_home_state(self):
        viewer = ".config/nvim/lua/viewer.lua"
        lock = ".config/nvim/lazy-lock.json"
        secret = ".pi/agent/auth.json"
        payload = reload_payload()
        payload["configFiles"] = [upload(viewer, b"old viewer"), upload(lock, b"old lock"), upload(".zshrc")]
        payload["nixFiles"].append({"path": "modules/old.nix", "content": "e30="})
        payload["credentials"] = {"environment": {"TOKEN": "secret"}, "files": [credential_upload(secret, b"auth")]}
        self._run_apply(payload)

        manifest = self.home / ".config/dino/manifest.json"
        baseline = json.loads(manifest.read_text())
        self.assertTrue((self.workspace / "modules/old.nix").is_file())
        self.assertIn("nix:modules/old.nix", baseline["files"])

        (self.home / lock).write_bytes(b"server lock")
        (self.home / ".zshrc").write_bytes(b"server shell config")
        # Unselected home/credential paths must never be read or touched.
        for path in [self.home / secret, self.home / ".config/dino/environment", self.home / ".config/dino/profile"]:
            path.unlink()
            path.symlink_to(self.root / "absent")

        (self.store / "bin/fancy-cat").symlink_to(self.store / "bin/git")
        selected = selective_payload([upload(viewer, b"new viewer")], toolbox=True)
        selected["nixFiles"][1]["content"] = "bmV3"
        _, _, stages = self._run_apply(selected)

        self.assertEqual(stages, ["building-toolbox", "installing-pi-dependencies", "applying-configuration"])
        self.assertTrue((self.home / ".local/bin/fancy-cat").is_symlink())
        self.assertEqual((self.workspace / "flake.lock").read_bytes(), b"new")
        self.assertFalse((self.workspace / "modules/old.nix").exists())
        self.assertFalse((self.workspace / "modules").exists())
        self.assertEqual((self.home / viewer).read_bytes(), b"new viewer")
        self.assertEqual((self.home / ".zshrc").read_bytes(), b"server shell config")

        updated = json.loads(manifest.read_text())
        self.assertNotIn("nix:modules/old.nix", updated["files"])
        expected = dict(baseline)
        expected["files"] = {k: v for k, v in baseline["files"].items() if k != "nix:modules/old.nix"}
        expected["files"]["home:" + viewer] = updated["files"]["home:" + viewer]
        expected["files"]["nix:flake.lock"] = updated["files"]["nix:flake.lock"]
        expected["toolboxBins"] = sorted([*baseline["toolboxBins"], "fancy-cat"])
        self.assertEqual(updated, expected)

        # Later selective reload of lockfile still detects server edit conflict.
        next_reload = selective_payload([upload(lock, b"local lock")])
        runner = FakeGuestRunner(store=self.store, home=self.home)
        with self.assertRaisesRegex(ValueError, "Server edits.*lazy-lock"):
            self._run_apply(next_reload, runner=runner)
        self.assertEqual((self.home / lock).read_bytes(), b"server lock")
        self.assertEqual(json.loads(manifest.read_text()), updated)

        next_reload["force"] = True
        result, force_runner, force_stages = self._run_apply(next_reload)
        self.assertEqual(force_stages, ["applying-configuration"])
        self.assertEqual((self.home / result["backup"] / "home" / lock).read_bytes(), b"server lock")
        self.assertEqual((self.home / lock).read_bytes(), b"local lock")
        self.assertEqual(force_runner.calls, [])

    def test_selective_pi_package_json_refreshes_dependencies_and_defers_legacy_environment_adoption(self):
        state = self.home / ".config/dino"
        state.mkdir(parents=True)
        legacy = state / "environment"
        legacy.symlink_to(self.root / "absent")
        # Existing lockfile on disk must be honored so selective package.json update uses npm ci.
        agent_dir = self.home / ".pi/agent"
        agent_dir.mkdir(parents=True)
        (agent_dir / "package-lock.json").write_text("{}")

        package = upload(".pi/agent/package.json", b'{"dependencies":{"example":"1.0.0"}}')
        _, runner, stages = self._run_apply(selective_payload([package]))

        self.assertEqual(stages, ["installing-pi-dependencies", "applying-configuration"])
        npm_calls = [runner.runuser_argv(args) for args, _ in runner.calls if "npm" in args]
        self.assertEqual(npm_calls, [["npm", "ci", "--omit=dev", "--ignore-scripts", "--no-audit", "--no-fund"]])
        self.assertEqual((self.home / ".pi/agent/node_modules/runtime.js").read_text(), "installed")
        self.assertTrue(legacy.is_symlink())
        self.assertFalse((self.system / "etc/gitconfig.dino").exists())

        # Legacy environment adoption still happens on the next full reload.
        legacy.unlink()
        legacy.write_text("export OLD_TOKEN=legacy\n")
        self._run_apply(reload_payload())
        self.assertIn("unset OLD_TOKEN", legacy.read_text())

    def test_selective_toolbox_reload_refreshes_existing_pi_dependencies_on_disk(self):
        payload = reload_payload()
        payload["configFiles"] = [upload(".pi/agent/package.json", b'{"dependencies":{"example":"1.0.0"}}')]
        self._run_apply(payload)
        runtime_js = self.home / ".pi/agent/node_modules/runtime.js"
        runtime_js.write_text("stale-node-abi")

        _, runner, stages = self._run_apply(selective_payload([], toolbox=True))
        self.assertEqual(stages, ["building-toolbox", "installing-pi-dependencies", "applying-configuration"])
        self.assertTrue(any("npm" in args for args, _ in runner.calls))
        self.assertEqual(runtime_js.read_text(), "installed")

    def test_selected_switch_failure_restores_toolbox_files_shims_and_manifest(self):
        payload = reload_payload()
        payload["configFiles"] = [upload("viewer", b"old")]
        self._run_apply(payload)

        original = self.store
        self.store = make_toolbox_store(self.store_root, "new-toolbox", extra_tools=("adding", "failing"))
        manifest = self.home / ".config/dino/manifest.json"
        before = manifest.read_bytes()
        selected = selective_payload([upload("viewer", b"new")], toolbox=True)
        selected["nixFiles"][1]["content"] = "bmV3"

        replace = os.replace

        def fail_shim(source, destination, **options):
            if destination == "failing":
                raise OSError("shim write failed")
            return replace(source, destination, **options)

        with patch("os.replace", side_effect=fail_shim), self.assertRaisesRegex(OSError, "shim write failed"):
            self._run_apply(selected)

        self.assertEqual(manifest.read_bytes(), before)
        self.assertEqual((self.home / "viewer").read_bytes(), b"old")
        self.assertEqual((self.workspace / "flake.lock").read_bytes(), b"{}")
        self.assertEqual((self.home / ".local/state/dino/toolbox").resolve(), original)
        self.assertFalse((self.home / ".local/bin/adding").is_symlink())
        self.assertFalse((self.home / ".local/bin/failing").is_symlink())

    def test_files_only_write_failure_restores_earlier_writes_and_manifest(self):
        self._run_apply(selective_payload([upload("first", b"old")]))
        manifest = self.home / ".config/dino/manifest.json"
        before = manifest.read_bytes()
        replace = os.replace

        def fail_new_file(source, destination, **options):
            if destination == "second":
                raise OSError("disk full")
            return replace(source, destination, **options)

        selected = selective_payload([upload("first", b"new"), upload("second")])
        runner = FakeGuestRunner(store=self.store, home=self.home)
        with patch("os.replace", side_effect=fail_new_file), self.assertRaisesRegex(OSError, "disk full"):
            self._run_apply(selected, runner=runner)
        self.assertEqual((self.home / "first").read_bytes(), b"old")
        self.assertFalse((self.home / "second").exists())
        self.assertEqual(manifest.read_bytes(), before)
        self.assertEqual(runner.calls, [])

    def test_toolbox_only_checks_workspace_files_before_build(self):
        self._run_apply(reload_payload())
        lock = self.workspace / "flake.lock"
        lock.write_bytes(b"server")
        selected = selective_payload([], toolbox=True)
        runner = FakeGuestRunner(store=self.store, home=self.home)
        with self.assertRaisesRegex(ValueError, "Server edits.*nix:flake.lock"):
            self._run_apply(selected, runner=runner)
        self.assertEqual(runner.calls, [])
        self.assertEqual(lock.read_bytes(), b"server")

        selected["force"] = True
        result, _, _ = self._run_apply(selected)
        self.assertEqual((self.home / result["backup"] / "nix/flake.lock").read_bytes(), b"server")
        self.assertEqual(lock.read_bytes(), b"{}")

    def test_selected_file_conflicts_on_server_deletion_but_skips_matching_contents_and_mode(self):
        selected = selective_payload([upload("viewer", b"old")])
        self._run_apply(selected)
        path = self.home / "viewer"
        path.unlink()
        selected["configFiles"] = [upload("viewer", b"new", 0o755)]
        with self.assertRaisesRegex(ValueError, "Server edits.*viewer"):
            self._run_apply(selected)
        self.assertFalse(path.exists())
        path.write_bytes(b"new")
        path.chmod(0o755)
        result, runner, _ = self._run_apply(selected)
        self.assertEqual(result["changedFiles"], 0)
        self.assertEqual(runner.calls, [])

    def test_selected_file_cannot_overlap_an_unselected_baseline_after_server_deletion(self):
        self._run_apply(selective_payload([upload("parent")]))
        (self.home / "parent").unlink()
        selected = selective_payload([upload("parent/child")])
        selected["force"] = True
        with self.assertRaisesRegex(ValueError, "overlap"):
            self._run_apply(selected)
        self.assertFalse((self.home / "parent").exists())

        self._run_apply(selective_payload([upload("nested/ordinary")]))
        (self.home / "nested/ordinary").unlink()
        (self.home / "nested").rmdir()
        with self.assertRaisesRegex(ValueError, "overlap"):
            self._run_apply(selective_payload([upload("nested")]))
        self.assertFalse((self.home / "nested").exists())


if __name__ == "__main__":
    unittest.main()
