import contextlib
import fcntl
import os
import secrets
import stat
from pathlib import Path


def _split_relative(relative):
    if not isinstance(relative, str) or "\\" in relative:
        raise ValueError("Unsafe destination")
    parts = relative.split("/")
    if not parts or any(part in {"", ".", "..", ".git"} for part in parts):
        raise ValueError("Unsafe destination")
    return parts


class SafeTree:
    def __init__(self, root, uid, gid):
        self.root = Path(root)
        self.uid = uid
        self.gid = gid

    @contextlib.contextmanager
    def parent(self, relative, *, create=False):
        parts = _split_relative(relative)
        fd = os.open(str(self.root), os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            for part in parts[:-1]:
                if create:
                    try:
                        os.mkdir(part, 0o700, dir_fd=fd)
                        os.chown(part, self.uid, self.gid, dir_fd=fd, follow_symlinks=False)
                    except FileExistsError:
                        pass
                next_fd = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
                os.close(fd)
                fd = next_fd
            yield fd, parts[-1]
        finally:
            os.close(fd)

    def ensure_dir(self, relative, mode=0o755):
        with self.parent(relative, create=True) as (fd, name):
            try:
                os.mkdir(name, mode, dir_fd=fd)
            except FileExistsError:
                info = os.stat(name, dir_fd=fd, follow_symlinks=False)
                if not stat.S_ISDIR(info.st_mode):
                    raise ValueError("Non-directory destination: " + relative) from None
            dir_fd = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
            try:
                os.fchmod(dir_fd, mode)
                os.fchown(dir_fd, self.uid, self.gid)
            finally:
                os.close(dir_fd)
            os.fsync(fd)
        return self.root / relative

    @contextlib.contextmanager
    def lock(self, relative):
        with self.parent(relative, create=True) as (parent, name):
            fd = os.open(name, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600, dir_fd=parent)
            try:
                if not stat.S_ISREG(os.fstat(fd).st_mode):
                    raise ValueError("Nonregular apply lock")
                try:
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError:
                    raise ValueError("Another apply is running; retry after it completes") from None
                os.fchmod(fd, 0o600)
                os.fchown(fd, self.uid, self.gid)
                yield
            finally:
                os.close(fd)

    def read(self, relative):
        try:
            with self.parent(relative) as (fd, name):
                info = os.stat(name, dir_fd=fd, follow_symlinks=False)
                if not stat.S_ISREG(info.st_mode):
                    raise ValueError("Nonregular destination: " + relative)
                source = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
                with os.fdopen(source, "rb") as stream:
                    if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
                        raise ValueError("Nonregular destination: " + relative)
                    return stream.read(), stat.S_IMODE(info.st_mode)
        except FileNotFoundError:
            return None

    def write(self, relative, content, mode=0o600):
        with self.parent(relative, create=True) as (fd, name):
            temporary = ".dino-" + secrets.token_hex(16)
            try:
                try:
                    if not stat.S_ISREG(os.stat(name, dir_fd=fd, follow_symlinks=False).st_mode):
                        raise ValueError("Nonregular destination: " + relative)
                except FileNotFoundError:
                    pass
                output = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, mode, dir_fd=fd)
                with os.fdopen(output, "wb") as stream:
                    stream.write(content)
                    stream.flush()
                    os.fsync(stream.fileno())
                    os.fchmod(stream.fileno(), mode)
                    os.fchown(stream.fileno(), self.uid, self.gid)
                os.replace(temporary, name, src_dir_fd=fd, dst_dir_fd=fd)
                temporary = None
                os.fsync(fd)
            finally:
                if temporary is not None:
                    try:
                        os.unlink(temporary, dir_fd=fd)
                    except FileNotFoundError:
                        pass

    def delete(self, relative, *, prune_empty_parents=True):
        try:
            with self.parent(relative) as (fd, name):
                try:
                    if not stat.S_ISREG(os.stat(name, dir_fd=fd, follow_symlinks=False).st_mode):
                        raise ValueError("Nonregular destination: " + relative)
                    os.unlink(name, dir_fd=fd)
                    os.fsync(fd)
                except FileNotFoundError:
                    pass
        except FileNotFoundError:
            pass
        if prune_empty_parents:
            self.prune_empty_parents(relative)

    def readlink(self, relative):
        try:
            with self.parent(relative) as (fd, name):
                info = os.stat(name, dir_fd=fd, follow_symlinks=False)
                if not stat.S_ISLNK(info.st_mode):
                    raise ValueError("Non-symlink destination: " + relative)
                return os.readlink(name, dir_fd=fd)
        except FileNotFoundError:
            return None

    def write_symlink(self, relative, target):
        with self.parent(relative, create=True) as (fd, name):
            try:
                info = os.stat(name, dir_fd=fd, follow_symlinks=False)
                if not stat.S_ISLNK(info.st_mode):
                    raise ValueError("Non-symlink destination: " + relative)
            except FileNotFoundError:
                pass
            temporary = ".dino-link-" + secrets.token_hex(16)
            try:
                os.symlink(target, temporary, dir_fd=fd)
                os.chown(temporary, self.uid, self.gid, dir_fd=fd, follow_symlinks=False)
                os.replace(temporary, name, src_dir_fd=fd, dst_dir_fd=fd)
                temporary = None
                os.fsync(fd)
            finally:
                if temporary is not None:
                    try:
                        os.unlink(temporary, dir_fd=fd)
                    except FileNotFoundError:
                        pass

    def delete_symlink(self, relative, *, prune_empty_parents=False):
        deleted = False
        try:
            with self.parent(relative) as (fd, name):
                info = os.stat(name, dir_fd=fd, follow_symlinks=False)
                if not stat.S_ISLNK(info.st_mode):
                    raise ValueError("Non-symlink destination: " + relative)
                os.unlink(name, dir_fd=fd)
                os.fsync(fd)
                deleted = True
        except FileNotFoundError:
            return False
        if deleted and prune_empty_parents:
            self.prune_empty_parents(relative)
        return deleted

    def prune_empty_parents(self, relative):
        parts = _split_relative(relative)
        for depth in range(len(parts) - 1, 0, -1):
            parent_rel = "/".join(parts[:depth])
            try:
                with self.parent(parent_rel) as (fd, name):
                    info = os.stat(name, dir_fd=fd, follow_symlinks=False)
                    if not stat.S_ISDIR(info.st_mode):
                        break
                    os.rmdir(name, dir_fd=fd)
                    os.fsync(fd)
            except (FileNotFoundError, OSError):
                break

    def first_non_dir_ancestor(self, relative):
        parts = _split_relative(relative)
        fd = os.open(str(self.root), os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            for index, part in enumerate(parts[:-1]):
                try:
                    info = os.stat(part, dir_fd=fd, follow_symlinks=False)
                except FileNotFoundError:
                    return None
                if not stat.S_ISDIR(info.st_mode):
                    return "/".join(parts[:index + 1]), stat.S_ISREG(info.st_mode)
                next_fd = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
                os.close(fd)
                fd = next_fd
            return None
        finally:
            os.close(fd)

    def dir_only_contains(self, relative, allowed_files):
        try:
            with self.parent(relative) as (fd, name):
                info = os.stat(name, dir_fd=fd, follow_symlinks=False)
                if not stat.S_ISDIR(info.st_mode):
                    return False
                dir_fd = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
                try:
                    return self._dir_fd_only_contains(dir_fd, relative, allowed_files)
                finally:
                    os.close(dir_fd)
        except (FileNotFoundError, OSError):
            return False

    def _dir_fd_only_contains(self, dir_fd, prefix, allowed_files):
        entries = os.listdir(dir_fd)
        if not entries:
            return False
        for name in entries:
            info = os.stat(name, dir_fd=dir_fd, follow_symlinks=False)
            child_rel = prefix + "/" + name
            if stat.S_ISREG(info.st_mode):
                if child_rel not in allowed_files:
                    return False
            elif stat.S_ISDIR(info.st_mode):
                child_fd = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=dir_fd)
                try:
                    if not self._dir_fd_only_contains(child_fd, child_rel, allowed_files):
                        return False
                finally:
                    os.close(child_fd)
            else:
                return False
        return True
