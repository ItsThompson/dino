import unittest

from fixtures import rebuild_request

from common import DinoError
from validation import validate


class ValidationTests(unittest.TestCase):
    def test_accepts_only_selected_v2_config_and_closed_gpu_capability(self):
        payload = rebuild_request()
        payload["config"].update(version=2, target="gaming-pc", gpu="wsl-nvidia")
        self.assertIs(validate(payload), payload)
        for value in ["cuda", {"type": "wsl-nvidia", "source": "/mnt/c"}, None]:
            payload["config"]["gpu"] = value
            with self.subTest(gpu=value), self.assertRaisesRegex(DinoError, "GPU"):
                validate(payload)

    def test_resolved_config_requires_explicit_exact_rex_settings(self):
        payload = rebuild_request()
        del payload["config"]["rex"]
        with self.assertRaisesRegex(DinoError, "missing config fields"):
            validate(payload)
        for rex in [{}, None, [], {"tailscale": 0}, {"tailscale": 1}, {"tailscale": "false"}, {"tailscale": None}, {"tailscale": True, "authKey": "not-accepted"}]:
            payload["config"]["rex"] = rex
            with self.subTest(rex=rex), self.assertRaisesRegex(DinoError, "Rex"):
                validate(payload)

    def test_rejects_unknown_selected_configuration_fields(self):
        payload = rebuild_request()
        payload["config"].update(version=2, target="vps", gpu="none", targets={})
        with self.assertRaisesRegex(DinoError, "Unknown config"):
            validate(payload)

    def test_workspace_alias_cannot_shadow_the_administrative_hostname(self):
        for destination in ["dino-workspace", "ROOT@DINO-WORKSPACE"]:
            payload = rebuild_request()
            payload["config"]["host"] = destination
            with self.subTest(host=destination), self.assertRaisesRegex(DinoError, "alias collides"):
                validate(payload)

    def test_rejects_reserved_targets_and_secret_file_modes(self):
        for name in ["default", "all", "none", "targets", "constructor", "prototype"]:
            payload = rebuild_request()
            payload["config"]["target"] = name
            with self.subTest(target=name), self.assertRaisesRegex(DinoError, "Reserved target"):
                validate(payload)
        payload = rebuild_request()
        payload["credentials"]["files"] = [{"destination": ".pi/agent/auth.json", "content": "e30=", "mode": 420}]
        with self.assertRaisesRegex(DinoError, "uploaded file fields"):
            validate(payload)

    def test_rejects_unknown_fields_at_every_protocol_boundary(self):
        for boundary in ["request", "config", "ssh", "pi", "limits", "credential-references", "credential-payload"]:
            payload = rebuild_request()
            locations = {"request": payload, "config": payload["config"], "ssh": payload["config"]["ssh"],
                         "pi": payload["config"]["pi"], "limits": payload["config"]["limits"],
                         "credential-references": payload["config"]["credentials"], "credential-payload": payload["credentials"]}
            locations[boundary]["unexpected"] = True
            with self.subTest(boundary=boundary), self.assertRaises(DinoError):
                validate(payload)

    def test_remote_rejects_internal_guest_enrichment(self):
        payload = rebuild_request()
        payload["installScript"] = "touch /unexpected"
        with self.assertRaisesRegex(DinoError, "Unknown request"):
            validate(payload)
        self.assertIs(validate(payload, guest=True), payload)

    def test_accepts_recursive_nix_modules_safe_user_and_local_pi(self):
        payload = rebuild_request()
        payload["config"]["user"] = "builder"
        payload["config"]["pi"]["source"] = "~/local/config"
        payload["nixFiles"].append({"path": "modules/rex.nix", "content": "e30="})
        self.assertIs(validate(payload), payload)

    def test_rejects_workspace_traversal_or_duplicate_files(self):
        for path in ["/etc/evil.nix", "../evil.nix", "modules/../evil.nix", "modules\\evil.nix", ".git/evil.nix", "main.py", "flake.nix"]:
            payload = rebuild_request()
            payload["nixFiles"].append({"path": path, "content": "e30="})
            with self.subTest(path=path), self.assertRaises(DinoError):
                validate(payload)

    def test_rejects_malformed_key_or_base64_before_deletion(self):
        payload = rebuild_request()
        payload["authorizedKey"] = "ssh-ed25519 YQ=="
        with self.assertRaisesRegex(DinoError, "key data"):
            validate(payload)
        payload = rebuild_request()
        payload["nixFiles"][0]["content"] = "not base64"
        with self.assertRaisesRegex(DinoError, "base64"):
            validate(payload)

    def test_rejects_legacy_pi_repository_and_root_user(self):
        payload = rebuild_request()
        payload["config"]["pi"] = {"repository": "https://github.com/example/pi.git", "branch": "main"}
        with self.assertRaisesRegex(DinoError, "local source"):
            validate(payload)
        payload = rebuild_request()
        payload["config"]["user"] = "root"
        with self.assertRaisesRegex(DinoError, "Reserved workspace user"):
            validate(payload)


if __name__ == "__main__":
    unittest.main()
