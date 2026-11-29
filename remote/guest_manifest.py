import hashlib
import json
import re

from common import DinoError
from upload_validation import home_destination, relative_path

MANIFEST = ".config/dino/manifest.json"
GENERATED = {".zshenv", ".config/dino/profile", ".config/systemd/user/rex.service.d/dino.conf"}


def fingerprint(snapshot):
    if snapshot is None:
        return None
    content, mode = snapshot
    return {"sha256": hashlib.sha256(content).hexdigest(), "mode": mode}


def load_manifest(tree):
    snapshot = tree.read(MANIFEST)
    if snapshot is None:
        return {"version": 1, "files": {}, "credentials": [], "environmentKeys": []}
    try:
        manifest = json.loads(snapshot[0])
        if type(manifest["version"]) is not int or manifest["version"] != 1 or not isinstance(manifest["files"], dict) or not isinstance(manifest["credentials"], list):
            raise ValueError("Invalid manifest")
        for key, value in manifest["files"].items():
            area, path = key.split(":", 1)
            relative_path(path)
            if area == "home" and path not in GENERATED:
                home_destination(path)
            elif area != "home" and area != "nix":
                raise ValueError("Invalid manifest area")
            if area == "nix" and not (path.endswith(".nix") or path.split("/")[-1] == "flake.lock"):
                raise ValueError("Invalid manifest Nix path")
            if not isinstance(value, dict) or not re.fullmatch(r"[a-f0-9]{64}", value["sha256"]) or value["mode"] not in {0o644, 0o755}:
                raise ValueError("Invalid manifest checksum")
        for path in manifest["credentials"]:
            home_destination(path, credentials=True)
        bins = manifest.get("toolboxBins", [])
        if not isinstance(bins, list):
            raise ValueError("Invalid manifest toolbox names")
        for name in bins:
            relative_path(name)
            if "/" in name:
                raise ValueError("Invalid manifest toolbox name")
        if len(set(bins)) != len(bins):
            raise ValueError("Invalid manifest toolbox names")
        keys = manifest.get("environmentKeys", [])
        if not isinstance(keys, list) or not all(isinstance(key, str) and re.fullmatch(r"[A-Z][A-Z0-9_]*", key) for key in keys):
            raise ValueError("Invalid manifest environment keys")
        return manifest
    except (DinoError, KeyError, TypeError, ValueError):
        raise ValueError("Invalid Dino apply manifest") from None
