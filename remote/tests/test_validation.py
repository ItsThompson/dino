import unittest

from fixtures import rebuild_request

from common import DinoError
from validation import validate


class ValidationTests(unittest.TestCase):
    def test_accepts_recursive_nix_modules_safe_user_and_branch(self):
        payload = rebuild_request()
        payload["config"]["user"] = "builder"
        payload["config"]["pi"]["branch"] = "feature/config"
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

    def test_rejects_root_and_unsafe_git_branches(self):
        for branch in ["-c", "../main", "a..b", "a/.b", "a.lock", "a//b", "a b"]:
            payload = rebuild_request()
            payload["config"]["pi"]["branch"] = branch
            with self.subTest(branch=branch), self.assertRaises(DinoError):
                validate(payload)
        payload["config"]["pi"]["branch"] = "main"
        payload["config"]["user"] = "root"
        with self.assertRaisesRegex(DinoError, "Reserved workspace user"):
            validate(payload)


if __name__ == "__main__":
    unittest.main()
