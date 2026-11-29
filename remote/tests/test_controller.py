import unittest
from unittest.mock import patch

from fixtures import request

import controller
from common import DinoError


class ControllerTests(unittest.TestCase):
    def test_status_before_bootstrap_reports_absent_workspace(self):
        with patch("shutil.which", return_value=None), patch(
            "pathlib.Path.read_text", return_value="MemTotal: 8388608 kB\nMemAvailable: 7340032 kB\n"
        ):
            result = controller.dispatch(request())
        self.assertIsNone(result["workspace"])
        self.assertGreater(result["host"]["memoryTotalBytes"], 0)
        self.assertGreater(result["host"]["diskTotalBytes"], 0)

    def test_rejects_destructive_names_before_any_command(self):
        for name in ["../other", "foreign:workspace", "-force", "default", "a/b", "x\n"]:
            payload = request("rebuild")
            payload["config"]["instance"] = name
            with self.subTest(name=name), self.assertRaises(DinoError):
                controller.dispatch(payload)

    def test_rejects_credential_traversal_and_reserved_paths(self):
        for destination in ["../root/key", "/etc/passwd", ".ssh/authorized_keys", ".profile", ".config/dino/environment"]:
            payload = request("rebuild")
            payload["credentials"] = {"environment": {}, "files": [
                {"destination": destination, "content": "c2VjcmV0"}
            ]}
            with self.subTest(destination=destination), self.assertRaises(DinoError):
                controller.dispatch(payload)

    def test_rejects_environment_injection_and_invalid_limits(self):
        payload = request("rebuild")
        payload["credentials"] = {"environment": {"BASH_ENV": "/bad"}, "files": []}
        with self.assertRaises(DinoError):
            controller.dispatch(payload)
        payload = request("rebuild")
        payload["config"]["limits"]["diskGiB"] = 80
        with self.assertRaises(DinoError):
            controller.dispatch(payload)


if __name__ == "__main__":
    unittest.main()
