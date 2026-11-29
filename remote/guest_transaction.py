import json
import secrets

from common import RollbackError
from guest_fs import SafeTree
from guest_manifest import MANIFEST, fingerprint, load_manifest
from upload_validation import decode_content, overlaps


class ApplyTransaction:
    def __init__(self, home, workspace, uid, gid, request, *, generated=None, secret_generated=None):
        if not isinstance(request.get("configFiles"), list) or not isinstance(request.get("credentials"), dict):
            raise ValueError("Explicit configFiles and credentials required")
        if type(request.get("force", False)) is not bool:
            raise ValueError("Invalid force flag")
        self.trees = {"home": SafeTree(home, uid, gid), "nix": SafeTree(workspace, uid, gid)}
        self.force = request.get("force", False)
        self.desired = {}
        for item in request.get("configFiles", []):
            self.desired["home:" + item["destination"]] = (decode_content(item["content"]), item["mode"])
        for item in request.get("nixFiles", []):
            self.desired["nix:" + item["path"]] = (decode_content(item["content"]), 0o644)
        self.desired.update({"home:" + path: value for path, value in (generated or {}).items()})
        self.environment_keys = list(request.get("credentials", {}).get("environment", {}))
        self.secret_paths = [item["destination"] for item in request.get("credentials", {}).get("files", [])]
        self.secrets = {
            "home:" + item["destination"]: (decode_content(item["content"]), 0o600)
            for item in request.get("credentials", {}).get("files", [])
        }
        self.secrets.update({"home:" + path: (content, 0o600) for path, content in (secret_generated or {}).items()})
        self.previous = load_manifest(self.trees["home"])
        self.toolbox_bins = self.previous.get("toolboxBins", [])
        for path in self.previous["credentials"]:
            if any(overlaps("home:" + path, ordinary) for ordinary in self.desired):
                raise ValueError("Cannot replace a managed credential with an ordinary file")
        for key in self.secrets:
            if any(overlaps(key, ordinary) for ordinary in self.previous["files"]):
                raise ValueError("Cannot replace an ordinary managed file with a credential")
        self.targets = dict.fromkeys(self.previous["files"])
        self.targets.update({"home:" + path: None for path in self.previous["credentials"]})
        self.targets.update(self.desired)
        self.targets.update(self.secrets)
        self.before = None
        self.changed = []
        self.manifest_before = None
        self.backup = None

    def tree_path(self, key):
        area, path = key.split(":", 1)
        return self.trees[area], path

    def precheck(self):
        snapshots = {}
        conflicts = []
        for key, desired in self.targets.items():
            tree, path = self.tree_path(key)
            current = tree.read(path)
            snapshots[key] = current
            is_secret = key in self.secrets or key.removeprefix("home:") in self.previous["credentials"]
            if is_secret or current == desired:
                continue
            baseline = self.previous["files"].get(key)
            if current is None and baseline is None:
                continue
            if fingerprint(current) != baseline:
                conflicts.append(key)
        if conflicts and not self.force:
            raise ValueError("Server edits conflict with reload: " + ", ".join(sorted(conflicts)))
        self.before = snapshots
        self.manifest_before = self.trees["home"].read(MANIFEST)
        return conflicts

    def commit(self):
        if self.before is None:
            raise RuntimeError("Apply requires precheck")
        for key, current in self.before.items():
            tree, path = self.tree_path(key)
            if tree.read(path) != current:
                raise ValueError("File changed while staging reload: " + key)
        if self.trees["home"].read(MANIFEST) != self.manifest_before:
            raise ValueError("Manifest changed while staging reload")
        try:
            for key, desired in self.targets.items():
                current = self.before[key]
                if current == desired:
                    continue
                tree, path = self.tree_path(key)
                is_secret = key in self.secrets or path in self.previous["credentials"] and key.startswith("home:")
                if self.force and current is not None and not is_secret:
                    if self.backup is None:
                        self.backup = ".config/dino/backups/" + secrets.token_hex(12)
                    self.trees["home"].write(self.backup + "/" + key.replace(":", "/", 1), current[0], current[1])
                self.changed.append(key)
                if desired is None:
                    tree.delete(path)
                else:
                    tree.write(path, *desired)
            manifest = {
                "version": 1, "files": {key: fingerprint(value) for key, value in self.desired.items()},
                "credentials": self.secret_paths,
                "environmentKeys": sorted(set(self.previous.get("environmentKeys", [])) | set(self.environment_keys)),
                "toolboxBins": self.toolbox_bins,
            }
            self.trees["home"].write(MANIFEST, json.dumps(manifest, sort_keys=True).encode())
        except Exception:
            self.rollback()
            raise
        return {"changedFiles": len(self.changed), "backup": self.backup}

    def rollback(self):
        failures = []
        for key in reversed(self.changed):
            tree, path = self.tree_path(key)
            try:
                original = self.before[key]
                if original is None:
                    tree.delete(path)
                else:
                    tree.write(path, *original)
            except Exception:
                failures.append(key)
        try:
            if self.manifest_before is None:
                self.trees["home"].delete(MANIFEST)
            else:
                self.trees["home"].write(MANIFEST, *self.manifest_before)
        except Exception:
            failures.append("manifest")
        if failures:
            raise RollbackError("Reload rollback incomplete; inspect workspace state")
        self.changed = []
