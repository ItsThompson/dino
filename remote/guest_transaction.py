import secrets
from dataclasses import dataclass

from common import RollbackError
from guest_fs import SafeTree
from guest_manifest import (
    MANIFEST, DecodedGuestRequest, Manifest, fingerprint, normalize_decoded_files, read_manifest,
)
from upload_validation import overlaps


def ancestors(keys):
    for key in keys:
        while "/" in key:
            key = key.rsplit("/", 1)[0]
            yield key


@dataclass(frozen=True)
class _TransactionInput:
    selective: bool
    force: bool
    replace_nix_tree: bool
    config_files: tuple
    nix_files: tuple
    secret_files: tuple
    environment_keys: tuple


def _coerce_transaction_input(request):
    if isinstance(request, DecodedGuestRequest):
        selective = request.selection_files is not None
        return _TransactionInput(
            selective=selective,
            force=request.force,
            replace_nix_tree=not selective or request.selection_toolbox,
            config_files=request.config_files,
            nix_files=request.nix_files,
            secret_files=request.secret_files,
            environment_keys=tuple(request.environment),
        )
    if not isinstance(request.get("configFiles"), list) or not isinstance(request.get("credentials"), dict):
        raise ValueError("Explicit configFiles and credentials required")
    if type(request.get("force", False)) is not bool:
        raise ValueError("Invalid force flag")
    selective = "selection" in request
    credentials = request["credentials"]
    return _TransactionInput(
        selective=selective,
        force=request.get("force", False),
        replace_nix_tree=not selective or bool(request.get("selection", {}).get("toolbox", False)),
        config_files=normalize_decoded_files(request["configFiles"], path_key="destination", default_mode=0o644),
        nix_files=normalize_decoded_files(request.get("nixFiles", []), path_key="path", default_mode=0o644),
        secret_files=normalize_decoded_files(credentials.get("files", []), path_key="destination", default_mode=0o600),
        environment_keys=tuple(credentials.get("environment", {})),
    )


class ApplyTransaction:
    def __init__(
        self, home, workspace, uid, gid, request, *,
        generated=None, secret_generated=None, previous_state=None, environment_keys=None,
    ):
        self.trees = {"home": SafeTree(home, uid, gid), "nix": SafeTree(workspace, uid, gid)}
        parsed = _coerce_transaction_input(request)
        self.selective = parsed.selective
        self.force = parsed.force
        self.replace_nix_tree = parsed.replace_nix_tree
        self.request_environment_keys = list(parsed.environment_keys)
        self.environment_keys = list(environment_keys) if environment_keys is not None else None

        self.desired = {"home:" + item.path: (item.content, item.mode) for item in parsed.config_files}
        self.desired.update({"nix:" + item.path: (item.content, 0o644) for item in parsed.nix_files})
        self.desired.update({"home:" + path: value for path, value in (generated or {}).items()})
        self.secret_paths = [item.path for item in parsed.secret_files]
        self.secrets = {"home:" + item.path: (item.content, 0o600) for item in parsed.secret_files}
        self.secrets.update({"home:" + path: (content, 0o600) for path, content in (secret_generated or {}).items()})

        state = read_manifest(self.trees["home"]) if previous_state is None else previous_state
        self.manifest_before = state.raw
        self.previous = state.manifest

        for path in self.previous.credentials:
            if any(overlaps("home:" + path, ordinary) for ordinary in self.desired):
                raise ValueError("Cannot replace a managed credential with an ordinary file")
        for key in self.secrets:
            if any(overlaps(key, ordinary) for ordinary in self.previous.files):
                raise ValueError("Cannot replace an ordinary managed file with a credential")

        previous_secrets = dict.fromkeys("home:" + path for path in self.previous.credentials)
        self.secret_targets = self.secrets.keys() | previous_secrets.keys()
        if self.selective:
            removed_nix = (
                {key for key in self.previous.files if key.startswith("nix:") and key not in self.desired}
                if self.replace_nix_tree else set()
            )
            unselected = self.previous.files.keys() - self.desired.keys() - removed_nix
            if not unselected.isdisjoint(ancestors(self.desired)) or not self.desired.keys().isdisjoint(ancestors(unselected)):
                raise ValueError("Selected path overlaps an unselected managed file")
            self.targets = dict.fromkeys(removed_nix)
        else:
            self.targets = dict.fromkeys(self.previous.files)
            self.targets.update(previous_secrets)
        self.targets.update(self.desired)
        self.targets.update(self.secrets)
        self._deletions = {key for key, value in self.targets.items() if value is None}
        self.before = None
        self.changed = []
        self.backup = None
        self.backup_files = []

    def tree_path(self, key):
        area, path = key.split(":", 1)
        return self.trees[area], path

    def _read_target(self, key):
        area, path = key.split(":", 1)
        tree = self.trees[area]
        try:
            return tree.read(path)
        except NotADirectoryError:
            blocking = tree.first_non_dir_ancestor(path)
            if blocking is not None:
                ancestor_rel, is_regular = blocking
                if is_regular and (area + ":" + ancestor_rel) in self._deletions:
                    return None
            raise
        except ValueError:
            if self.targets[key] is not None:
                prefix = area + ":" + path + "/"
                deleted_children = {candidate.split(":", 1)[1] for candidate in self._deletions if candidate.startswith(prefix)}
                if deleted_children and tree.dir_only_contains(path, deleted_children):
                    return None
            raise

    def precheck(self):
        snapshots = {}
        conflicts = []
        for key, desired in self.targets.items():
            current = self._read_target(key)
            snapshots[key] = current
            if key in self.secret_targets or current == desired:
                continue
            baseline = self.previous.files.get(key)
            if current is None and baseline is None:
                continue
            if fingerprint(current) != baseline:
                conflicts.append(key)
        if conflicts and not self.force:
            raise ValueError("Server edits conflict with reload: " + ", ".join(sorted(conflicts)))
        self.before = snapshots
        return conflicts

    def next_manifest(self, *, toolbox_bins=None):
        files = {key: fingerprint(value) for key, value in self.desired.items()}
        bins = list(self.previous.toolbox_bins) if toolbox_bins is None else list(toolbox_bins)
        if self.selective:
            merged_files = dict(self.previous.files)
            if self.replace_nix_tree:
                merged_files = {key: value for key, value in merged_files.items() if not key.startswith("nix:")}
            merged_files.update(files)
            return Manifest(
                files=merged_files,
                credentials=list(self.previous.credentials),
                environment_keys=list(self.previous.environment_keys) if self.previous.environment_keys is not None else None,
                toolbox_bins=bins,
            )
        env_keys = (
            list(self.environment_keys)
            if self.environment_keys is not None
            else sorted(set(self.previous.environment_keys or []) | set(self.request_environment_keys))
        )
        return Manifest(
            files=files,
            credentials=list(self.secret_paths),
            environment_keys=env_keys,
            toolbox_bins=bins,
        )

    def _ordered_targets(self):
        deletions = sorted(
            (key for key, value in self.targets.items() if value is None),
            key=lambda key: (-key.count("/"), key),
        )
        writes = sorted(
            (key for key, value in self.targets.items() if value is not None),
            key=lambda key: (key.count("/"), key),
        )
        return deletions + writes

    def commit(self, *, toolbox_bins=None):
        if self.before is None:
            raise RuntimeError("Apply requires precheck")
        for key, current in self.before.items():
            if self._read_target(key) != current:
                raise ValueError("File changed while staging reload: " + key)
        if self.trees["home"].read(MANIFEST) != self.manifest_before:
            raise ValueError("Manifest changed while staging reload")
        try:
            for key in self._ordered_targets():
                desired = self.targets[key]
                current = self.before[key]
                if current == desired:
                    continue
                tree, path = self.tree_path(key)
                if self.force and current is not None and key not in self.secret_targets:
                    if self.backup is None:
                        self.backup = ".config/dino/backups/" + secrets.token_hex(12)
                    backup_rel = self.backup + "/" + key.replace(":", "/", 1)
                    self.trees["home"].write(backup_rel, current[0], current[1])
                    self.backup_files.append(backup_rel)
                self.changed.append(key)
                if desired is None:
                    tree.delete(path, prune_empty_parents=True)
                else:
                    tree.write(path, *desired)
            self.trees["home"].write(MANIFEST, self.next_manifest(toolbox_bins=toolbox_bins).to_bytes())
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
                    tree.delete(path, prune_empty_parents=True)
                else:
                    tree.write(path, *original)
            except Exception:
                failures.append(key)
        try:
            if self.manifest_before is None:
                self.trees["home"].delete(MANIFEST, prune_empty_parents=True)
            else:
                self.trees["home"].write(MANIFEST, *self.manifest_before)
        except Exception:
            failures.append("manifest")
        if failures:
            raise RollbackError("Reload rollback incomplete (" + ", ".join(failures) + "); inspect workspace state")
        for backup_rel in reversed(self.backup_files):
            try:
                self.trees["home"].delete(backup_rel, prune_empty_parents=True)
            except Exception:
                pass
        self.backup_files = []
        self.backup = None
        self.changed = []
