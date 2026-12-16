import os
import stat
from pathlib import Path, PurePosixPath

from common import RollbackError
from guest_fs import SafeTree
from guest_manifest import normalize_decoded_files
from guest_runtime import discover_pi_package_dirs, install_pi_dependencies

PI_PACKAGE_FILENAMES = frozenset({"package.json", "package-lock.json"})
PI_DEPENDENCY_MODES = frozenset({"full", "existing", "touched"})


def is_pi_package_file(path):
    return path.startswith(".pi/") and PurePosixPath(path).name in PI_PACKAGE_FILENAMES


class PiDependencies:
    name = "pi-dependencies"

    def __init__(self, account, stage, files, *, mode="full"):
        if mode not in PI_DEPENDENCY_MODES:
            raise ValueError("Invalid Pi dependency mode: " + str(mode))
        self.account = account
        self.stage = Path(stage)
        self.tree = SafeTree(account.pw_dir, account.pw_uid, account.pw_gid)
        self.staging = SafeTree(self.stage, account.pw_uid, account.pw_gid)
        self.changed = []
        self.directories = []
        decoded_files = normalize_decoded_files(files, path_key="destination", default_mode=0o644)
        pi_files = [item for item in decoded_files if item.path.startswith(".pi/")]
        if mode == "full":
            for item in pi_files:
                self.staging.write(item.path, item.content, item.mode)
        else:
            self._stage_selective(pi_files, mode=mode)

    def _stage_selective(self, pi_files, *, mode):
        selected_paths = {item.path for item in pi_files}
        touched_dirs = {
            PurePosixPath(item.path).parent.as_posix()
            for item in pi_files
            if is_pi_package_file(item.path)
        }
        if mode == "existing":
            existing_dirs = {
                directory.relative_to(self.account.pw_dir).as_posix()
                for directory in discover_pi_package_dirs(Path(self.account.pw_dir) / ".pi")
            }
            target_dirs = sorted(existing_dirs | touched_dirs)
        else:
            target_dirs = sorted(touched_dirs)
        target_dir_set = set(target_dirs)
        for rel_dir in target_dirs:
            for filename in PI_PACKAGE_FILENAMES:
                rel_file = rel_dir + "/" + filename
                if rel_file not in selected_paths:
                    snapshot = self.tree.read(rel_file)
                    if snapshot is not None:
                        self.staging.write(rel_file, *snapshot)
        for item in pi_files:
            if mode == "existing" or PurePosixPath(item.path).parent.as_posix() in target_dir_set:
                self.staging.write(item.path, item.content, item.mode)

    def prepare(self, toolbox):
        managed = install_pi_dependencies(self.account, self.stage / ".pi", path=Path(toolbox) / "bin")
        self.directories = [str(directory.relative_to(self.stage) / "node_modules") for directory in managed]
        for path in self.directories:
            try:
                self.staging.ensure_dir(path, mode=0o755)
            except ValueError:
                raise ValueError("Non-directory staged Pi runtime") from None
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
        failures = []
        for index, (path, backup) in enumerate(reversed(self.changed)):
            try:
                with self.tree.parent(path) as (fd, name):
                    try:
                        os.rename(name, str(self.stage / ("failed-node-modules-" + str(index))), src_dir_fd=fd)
                    except FileNotFoundError:
                        pass
                    if backup is not None:
                        os.rename(str(backup), name, dst_dir_fd=fd)
            except Exception:
                failures.append(path)
        self.changed = []
        if failures:
            raise RollbackError("pi-dependencies rollback failed: " + ", ".join(failures))
