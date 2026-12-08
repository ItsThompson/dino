import json
import tempfile
import unittest
from pathlib import Path

from fixtures import request
from common import Incus
from durable_jobs import RecoveryError, require_idle_operations
from operations_runner import OperationsRunner, success_envelope


class RebuildOperationsTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.runner = OperationsRunner(self.root)

    def test_idle_raw_metadata_is_accepted_despite_nonraw_cli_suppression(self):
        result = self.runner.run(["incus", "--force-local", "query", "/1.0/operations?recursion=1&project=dino"])
        self.assertEqual(result.stdout, "")
        self.assertEqual(result.code, 0)
        self.assertIsNone(Incus(self.runner).api("/1.0/operations?recursion=1"))
        require_idle_operations(self.runner)

    def test_raw_query_rejects_blank_malformed_error_and_incomplete_envelopes(self):
        invalid = ["", " ", "not-json-secret", "{}", "[]", json.dumps({"metadata": {}})]
        for field, values in {
            "type": ["async", "error", None], "status": ["Failure", None],
            "status_code": [400, "200", True], "error_code": [1, "0", False],
            "error": ["secret-error", None], "operation": ["/1.0/operations/active", None],
            "metadata": [None, [], "secret", {"running": "secret"}, {"running": [{}]}],
        }.items():
            for value in values:
                invalid.append(json.dumps({**success_envelope({}), field: value}))
        for output in invalid:
            with self.subTest(output=output):
                (self.root / "raw-operations.txt").write_text(output)
                with self.assertRaises(RecoveryError) as failure:
                    require_idle_operations(self.runner)
                self.assertIn("pending Incus operations", str(failure.exception))
                self.assertNotIn("secret", str(failure.exception))


if __name__ == "__main__":
    unittest.main()
