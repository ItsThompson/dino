import unittest

from fixtures import rebuild_request
from common import DinoError
from validation import validate
from test_upload_validation import upload


def selected_reload():
    payload = rebuild_request()
    del payload["authorizedKey"]
    payload.update(operation="reload", configFiles=[], selection={"files": [], "toolbox": True})
    return payload


class ReloadSelectionTests(unittest.TestCase):
    def test_accepts_toolbox_without_home_files(self):
        payload = selected_reload()
        self.assertIs(validate(payload), payload)

    def test_rejects_selections_outside_reload(self):
        for operation in ("rebuild", "preflight", "status", "update"):
            payload = rebuild_request()
            payload.update(operation=operation, selection={"files": [], "toolbox": True})
            with self.subTest(operation=operation), self.assertRaisesRegex(DinoError, "selection"):
                validate(payload)

    def test_rejects_malformed_or_empty_selection(self):
        for selection in (None, [], {}, {"files": "", "toolbox": True},
                          {"files": [], "toolbox": False}, {"files": [], "toolbox": 1},
                          {"files": [], "toolbox": True, "force": True}):
            payload = selected_reload()
            payload["selection"] = selection
            with self.subTest(selection=selection), self.assertRaisesRegex(DinoError, "selection"):
                validate(payload)

    def test_requires_exactly_one_upload_for_each_selected_path(self):
        for selected in ([], [".other"], [".vimrc", ".vimrc"], [".vimrc", ".missing"], [{}]):
            payload = selected_reload()
            payload.update(selection={"files": selected, "toolbox": True}, configFiles=[upload(".vimrc")])
            with self.subTest(selected=selected), self.assertRaisesRegex(DinoError, "match uploaded"):
                validate(payload)

    def test_selected_toolbox_requires_pinned_inputs_and_file_only_rejects_them(self):
        payload = selected_reload()
        payload["nixFiles"].pop()
        with self.assertRaisesRegex(DinoError, "Pinned"):
            validate(payload)
        payload.update(selection={"files": [".vimrc"], "toolbox": False},
                       configFiles=[upload(".vimrc")])
        with self.assertRaisesRegex(DinoError, "toolbox"):
            validate(payload)

    def test_file_only_selection_requires_explicit_empty_toolbox_and_credentials(self):
        payload = selected_reload()
        payload.update(selection={"files": [".vimrc"], "toolbox": False}, nixFiles=[], configFiles=[upload(".vimrc")])
        del payload["nixFiles"]
        with self.assertRaisesRegex(DinoError, "nixFiles"):
            validate(payload)
        payload.update(nixFiles=[], credentials={})
        with self.assertRaisesRegex(DinoError, "credentials"):
            validate(payload)

    def test_selection_rejects_credentials_even_when_forced(self):
        for credentials in ({"environment": {"TOKEN": "secret"}},
                            {"files": [{"destination": ".pi/.env", "content": "e30="}]}):
            payload = selected_reload()
            payload.update(force=True, credentials=credentials)
            with self.subTest(credentials=credentials), self.assertRaisesRegex(DinoError, "credentials"):
                validate(payload)

    def test_selected_file_cannot_adopt_a_declared_credential_path(self):
        payload = selected_reload()
        payload["config"]["credentials"]["files"] = [{"source": {"type": "env", "name": "TOKEN"}, "destination": ".secrets"}]
        payload.update(selection={"files": [".secrets/token"], "toolbox": False}, nixFiles=[],
                       configFiles=[upload(".secrets/token")])
        with self.assertRaisesRegex(DinoError, "credential"):
            validate(payload)
