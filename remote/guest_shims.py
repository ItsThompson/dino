import os
import secrets
import stat
from pathlib import Path

from guest_fs import SafeTree
from upload_validation import relative_path


class ToolShims:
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
            with self.tree.parent(".local/bin/" + name) as (fd, leaf):
                try:
                    info = os.stat(leaf, dir_fd=fd, follow_symlinks=False)
                    if not stat.S_ISLNK(info.st_mode):
                        raise ValueError("Foreign toolbox shim: " + name)
                    return os.readlink(leaf, dir_fd=fd)
                except FileNotFoundError:
                    return None
        except FileNotFoundError:
            return None

    def replace(self, name, target):
        with self.tree.parent(".local/bin/" + name, create=True) as (fd, leaf):
            if target is None:
                try:
                    os.unlink(leaf, dir_fd=fd)
                except FileNotFoundError:
                    pass
                return
            temporary = ".dino-shim-" + secrets.token_hex(12)
            try:
                os.symlink(target, temporary, dir_fd=fd)
                os.chown(temporary, self.tree.uid, self.tree.gid, dir_fd=fd, follow_symlinks=False)
                os.replace(temporary, leaf, src_dir_fd=fd, dst_dir_fd=fd)
            finally:
                try:
                    os.unlink(temporary, dir_fd=fd)
                except FileNotFoundError:
                    pass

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
        for name in reversed(self.changed):
            current = self.read(name)
            if current not in {self.before[name], self.targets[name]}:
                raise ValueError("Toolbox shim changed during rollback: " + name)
            self.replace(name, self.before[name])
        self.changed = []
