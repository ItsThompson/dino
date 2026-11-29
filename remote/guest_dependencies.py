import os
import stat
from pathlib import Path

from guest_fs import SafeTree
from guest_runtime import install_pi_dependencies
from upload_validation import decode_content


class PiDependencies:
    def __init__(self, account, stage, files):
        self.account = account
        self.stage = Path(stage)
        self.tree = SafeTree(account.pw_dir, account.pw_uid, account.pw_gid)
        self.staging = SafeTree(self.stage, account.pw_uid, account.pw_gid)
        self.changed = []
        self.directories = []
        for item in files:
            if item["destination"].startswith(".pi/"):
                self.staging.write(item["destination"], decode_content(item["content"]), item["mode"])

    def prepare(self, toolbox):
        managed = install_pi_dependencies(self.account, root=self.stage / ".pi", path=Path(toolbox) / "bin")
        self.directories = [str(directory.relative_to(self.stage) / "node_modules") for directory in managed]
        for path in self.directories:
            with self.staging.parent(path) as (fd, name):
                try:
                    os.mkdir(name, 0o755, dir_fd=fd)
                    os.chown(name, self.account.pw_uid, self.account.pw_gid, dir_fd=fd, follow_symlinks=False)
                except FileExistsError:
                    if not stat.S_ISDIR(os.stat(name, dir_fd=fd, follow_symlinks=False).st_mode):
                        raise ValueError("Non-directory staged Pi runtime")
            try:
                with self.tree.parent(path) as (fd, name):
                    try:
                        info = os.stat(name, dir_fd=fd, follow_symlinks=False)
                        if not stat.S_ISDIR(info.st_mode):
                            raise ValueError("Non-directory Pi runtime destination")
                    except FileNotFoundError:
                        pass
            except FileNotFoundError:
                pass

    def switch(self):
        for index, path in enumerate(self.directories):
            staged = self.stage / path
            if not staged.is_dir():
                continue
            backup = self.stage / ("node-modules-backup-" + str(index))
            with self.tree.parent(path, create=True) as (fd, name):
                existed = False
                try:
                    info = os.stat(name, dir_fd=fd, follow_symlinks=False)
                    if not stat.S_ISDIR(info.st_mode):
                        raise ValueError("Non-directory Pi runtime destination")
                    os.rename(name, str(backup), src_dir_fd=fd)
                    existed = True
                except FileNotFoundError:
                    pass
                self.changed.append((path, backup if existed else None))
                os.rename(str(staged), name, dst_dir_fd=fd)

    def rollback(self):
        for index, (path, backup) in enumerate(reversed(self.changed)):
            with self.tree.parent(path) as (fd, name):
                try:
                    os.rename(name, str(self.stage / ("failed-node-modules-" + str(index))), src_dir_fd=fd)
                except FileNotFoundError:
                    pass
                if backup is not None:
                    os.rename(str(backup), name, dst_dir_fd=fd)
        self.changed = []
