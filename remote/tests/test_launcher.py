import json
import subprocess
import sys
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


class LauncherTests(unittest.TestCase):
    def invoke(self, modules, request):
        return subprocess.run(
            [sys.executable, "-c", (ROOT / "launcher.py").read_text()],
            input=json.dumps({"modules": modules, "request": request}),
            capture_output=True, text=True, check=False,
        )

    def test_rejects_arbitrary_module_paths(self):
        result = self.invoke({"../escape.py": "raise Exception('unsafe')"}, {})
        self.assertEqual(result.returncode, 0)
        self.assertEqual(json.loads(result.stdout), {"ok": False, "error": "Invalid module bundle"})
        self.assertNotIn("unsafe", result.stdout)

    def test_bundled_modules_return_one_failure_envelope_without_secret(self):
        modules = {file.name: file.read_text() for file in ROOT.glob("*.py") if file.name != "launcher.py"}
        result = self.invoke(modules, {"operation": "unknown", "credentials": {"secret": "do-not-print"}})
        self.assertEqual(result.returncode, 0)
        self.assertEqual(json.loads(result.stdout), {"ok": False, "error": "Unknown operation"})
        self.assertNotIn("do-not-print", result.stdout + result.stderr)
        self.assertEqual(len(result.stdout.splitlines()), 1)

    def test_success_envelope_is_single_line_and_progress_goes_to_stderr(self):
        modules = {file.name: file.read_text() for file in ROOT.glob("*.py") if file.name != "launcher.py"}
        modules["controller.py"] = "def dispatch(request):\n    print('progress')\n    return {'ready': True}\n"
        result = self.invoke(modules, {})
        self.assertEqual(result.returncode, 0)
        self.assertEqual(json.loads(result.stdout), {"ok": True, "result": {"ready": True}})
        self.assertEqual(result.stderr.strip(), "progress")
        self.assertEqual(len(result.stdout.splitlines()), 1)


if __name__ == "__main__":
    unittest.main()
