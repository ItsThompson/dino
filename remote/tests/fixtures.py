import base64
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


def request(operation="status"):
    return {
        "operation": operation,
        "config": {
            "version": 2, "target": "vps", "gpu": "none", "rex": {"tailscale": False}, "host": "example.org", "instance": "workspace",
            "user": "dev", "image": "images:ubuntu/24.04",
            "limits": {"cpus": 4, "memoryGiB": 6, "diskGiB": 50, "poolGiB": 60},
            "ssh": {"alias": "dino-workspace", "publicKey": "~/.ssh/id_ed25519.pub", "identityFile": "~/.ssh/id_ed25519"},
            "pi": {"source": "~/.pi/agent", "exclude": []}, "files": [],
            "credentials": {"environment": {}, "files": []},
        },
    }


def rebuild_request():
    payload = request("rebuild")
    payload["configFiles"] = []
    payload["credentials"] = {"environment": {}, "files": []}
    wire = b"\x00\x00\x00\x0bssh-ed25519\x00\x00\x00\x20" + b"x" * 32
    payload["authorizedKey"] = "ssh-ed25519 " + base64.b64encode(wire).decode()
    payload["nixFiles"] = [
        {"path": name, "content": base64.b64encode(content).decode()}
        for name, content in [("flake.nix", b"{}"), ("flake.lock", b"{}")]
    ]
    return payload
