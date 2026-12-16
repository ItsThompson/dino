import os
from pathlib import Path

from common import RollbackError
from guest_fs import SafeTree
from upload_validation import relative_path


class ToolShims:
    name = "shims"

    def __init__(self, account, store, previous):
        self.home = Path(account.pw_dir)
        self.tree = SafeTree(self.home, account.pw_uid, account.pw_gid)
        self.names = sorted(path.name for path in (Path(store) / "bin").iterdir() if path.is_file() and os.access(path, os.X_OK))
        self.targets = {name: str(self.home / ".local/state/dino/toolbox/bin" / name) for name in self.names}
        self.targets.update({name: None for name in previous if name not in self.targets})
        self.before = {}
        self.changed = []
        for name in self.targets:
            relative_path(".local/bin/" + name)
            current = self.read(name)
            allowed = {str(self.home / ".nix-profile/bin" / name), str(self.home / ".local/state/dino/toolbox/bin" / name)}
            if current is not None and current not in allowed:
                raise ValueError("Foreign toolbox shim: " + name)
            self.before[name] = current

    def read(self, name):
        try:
            return self.tree.readlink(".local/bin/" + name)
        except ValueError:
            raise ValueError("Foreign toolbox shim: " + name) from None

    def replace(self, name, target):
        relative = ".local/bin/" + name
        if target is None:
            self.tree.delete_symlink(relative)
            return
        self.tree.write_symlink(relative, target)

    def switch(self):
        for name, previous in self.before.items():
            if self.read(name) != previous:
                raise ValueError("Toolbox shim changed while staging: " + name)
        for name, target in self.targets.items():
            if self.before[name] == target:
                continue
            self.changed.append(name)
            self.replace(name, target)

    def rollback(self):
        failures = []
        for name in reversed(self.changed):
            try:
                current = self.read(name)
                if current not in {self.before[name], self.targets[name]}:
                    raise ValueError("Toolbox shim changed during rollback: " + name)
                self.replace(name, self.before[name])
            except Exception:
                failures.append(name)
        self.changed = []
        if failures:
            raise RollbackError("shims rollback failed: " + ", ".join(failures))
