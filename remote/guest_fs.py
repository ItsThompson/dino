import contextlib
import fcntl
import os
import secrets
import stat
from pathlib import Path


class SafeTree:
    def __init__(self, root, uid, gid):
        self.root = Path(root)
        self.uid = uid
        self.gid = gid

    @contextlib.contextmanager
    def parent(self, relative, *, create=False):
        parts = relative.split("/")
        if not parts or any(part in {"", ".", "..", ".git"} for part in parts) or "\\" in relative:
            raise ValueError("Unsafe destination")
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

    def delete(self, relative):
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


def safe_write(base, relative, content, uid, gid, mode=0o600):
    SafeTree(base, uid, gid).write(relative, content, mode)
