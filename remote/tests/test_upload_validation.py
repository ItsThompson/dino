import base64
import unittest
from unittest.mock import patch

from fixtures import rebuild_request
from common import DinoError
from validation import validate


def upload(destination, content=b"config", mode=0o644):
    return {"destination": destination, "content": base64.b64encode(content).decode(), "mode": mode}


def credential_upload(destination, content=b"secret"):
    return {"destination": destination, "content": base64.b64encode(content).decode()}


class UploadValidationTests(unittest.TestCase):
    def test_reload_accepts_local_metadata_many_files_and_separate_credentials(self):
        payload = rebuild_request()
        payload["operation"] = "reload"
        del payload["authorizedKey"]
        payload["config"]["files"] = [{"source": "/local/nvim", "destination": ".config/nvim", "exclude": []}]
        payload["configFiles"] = [upload(".pi/agent/extensions/extension" + str(i) + ".ts") for i in range(700)]
        payload["credentials"] = {"files": [credential_upload(".pi/.env", b"secret")], "environment": {}}
        self.assertIs(validate(payload), payload)

    def test_rejects_reserved_ordinary_paths_and_ancestors_of_credentials(self):
        for destination in [".ssh/x", ".zshenv", ".config/dino/x", ".config", ".pi/agent/auth.json", ".pi/.env", ".pi/agent", ".git/x"]:
            payload = rebuild_request()
            payload["configFiles"] = [upload(destination)]
            with self.subTest(destination=destination), self.assertRaises(DinoError):
                validate(payload)

    def test_protects_runtime_and_directory_roots_even_when_pi_upload_is_empty(self):
        for path in [".pi", ".config", ".pi/agent", ".pi/agent/sessions/active.json", ".pi/agent/trust.json", ".pi/agent/models-store.json", ".pi/agent/pi-crash.log", ".pi/agent/.cache/x", ".pi/reflections/note", ".pi/workflow-state/run", ".pi/agent/extensions/runtime/node_modules/token"]:
            for credential in [False, True]:
                payload = rebuild_request()
                if credential:
                    payload["credentials"] = {"files": [credential_upload(path)]}
                else:
                    payload["configFiles"] = [upload(path)]
                with self.subTest(path=path, credential=credential), self.assertRaises(DinoError):
                    validate(payload)

    def test_rejects_duplicates_ancestors_invalid_modes_and_secret_collisions(self):
        for files in [[upload("a"), upload("a")], [upload("a"), upload("a/b")], [upload("a", mode=0o600)]]:
            payload = rebuild_request()
            payload["configFiles"] = files
            with self.subTest(files=files), self.assertRaises(DinoError):
                validate(payload)
        payload = rebuild_request()
        payload["configFiles"] = [upload("secrets/file")]
        payload["credentials"] = {"files": [credential_upload("secrets")]}
        with self.assertRaises(DinoError):
            validate(payload)

    def test_validates_local_mapping_metadata_without_reading_it(self):
        payload = rebuild_request()
        payload["config"]["pi"] = {"source": "/does/not/exist", "exclude": ["cache/**"]}
        payload["config"]["files"] = [{"source": "~/missing", "destination": ".zshrc", "exclude": []}]
        self.assertIs(validate(payload), payload)
        payload["config"]["files"][0]["destination"] = "../bad"
        with self.assertRaises(DinoError):
            validate(payload)

    def test_missing_desired_config_or_credentials_never_means_delete_everything(self):
        for operation in ["reload", "rebuild"]:
            for field in ["configFiles", "credentials"]:
                payload = rebuild_request()
                payload["operation"] = operation
                del payload[field]
                with self.subTest(operation=operation, field=field), self.assertRaisesRegex(DinoError, "Explicit"):
                    validate(payload)

    def test_file_count_individual_size_and_cross_list_aggregate_are_bounded(self):
        payload = rebuild_request()
        payload["configFiles"] = [upload("a")] * 10001
        with self.assertRaisesRegex(DinoError, "file list"):
            validate(payload)
        payload = rebuild_request()
        payload["configFiles"] = [upload("a", b"four")]
        with patch("upload_validation.MAX_FILE_BYTES", 3), self.assertRaisesRegex(DinoError, "content"):
            validate(payload)
        payload = rebuild_request()
        payload["configFiles"] = [upload("a", b"123456")]
        payload["credentials"] = {"files": [credential_upload("secret", b"123456")]}
        with patch("validation.MAX_TOTAL_BYTES", 10), self.assertRaisesRegex(DinoError, "aggregate"):
            validate(payload)

    def test_force_is_boolean_and_reload_requires_pinned_nix(self):
        payload = rebuild_request()
        payload["operation"] = "reload"
        payload["force"] = "true"
        with self.assertRaises(DinoError):
            validate(payload)
        payload["force"] = False
        payload["nixFiles"] = []
        with self.assertRaisesRegex(DinoError, "Pinned"):
            validate(payload)
