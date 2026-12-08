import json
import sys
from pathlib import Path

from common import Runner


def success_envelope(metadata):
    return {"type": "sync", "status": "Success", "status_code": 200, "error_code": 0,
            "error": "", "operation": "", "metadata": metadata}


class OperationsRunner(Runner):
    """Incus CLI boundary with its real empty-metadata output behavior."""
    def __init__(self, root, **options):
        super().__init__(**options)
        self.root = Path(root)

    def run(self, args, **options):
        if args[0] != "incus":
            return super().run(args, **options)
        if args[-1] != "/1.0/operations?recursion=1&project=dino":
            raise AssertionError("Unexpected Incus query")
        path = self.root / "operations.json"
        metadata = json.loads(path.read_text()) if path.exists() else {}
        if "--raw" in args:
            override = self.root / "raw-operations.txt"
            output = override.read_text() if override.exists() else json.dumps(success_envelope(metadata))
        else:
            output = json.dumps(metadata) if metadata else ""
        return super().run([sys.executable, "-c", "import sys; sys.stdout.write(sys.argv[1])", output], **options)
