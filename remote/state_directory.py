import fcntl
import json
import os
import stat
import uuid
from pathlib import Path

from common import DinoError


class StateDirectory:
    def __init__(self, path=Path("/var/lib/dino"), owner_uid=0):
        path = Path(path)
        # Ancestor symlinks could redirect even an O_NOFOLLOW open of the leaf.
        for parent in reversed(path.absolute().parents):
            if parent.is_symlink():
                raise DinoError("Unsafe controller state directory")
        path.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        self.owner_uid = owner_uid
        info = os.fstat(self.fd)
        if info.st_uid != owner_uid or not stat.S_ISDIR(info.st_mode) or info.st_mode & 0o022:
            self.close()
            raise DinoError("Unsafe controller state directory")
        os.fchmod(self.fd, 0o700)

    def close(self):
        if self.fd is not None:
            os.close(self.fd)
            self.fd = None

    def _check(self, fd):
        info = os.fstat(fd)
        if info.st_uid != self.owner_uid or not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_mode & 0o022:
            raise DinoError("Unsafe controller state file")
        os.fchmod(fd, 0o600)

    def lock(self, name):
        fd = os.open(name, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600, dir_fd=self.fd)
        try:
            self._check(fd)
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                os.close(fd)
                return None
            return fd
        except BaseException:
            os.close(fd)
            raise

    def read(self, name):
        try:
            fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=self.fd)
        except FileNotFoundError:
            return None
        with os.fdopen(fd, "r") as stream:
            self._check(stream.fileno())
            content = stream.read(16385)
            if len(content) > 16384:
                raise DinoError("Invalid rebuild state; inspect host before retry")
            try:
                return json.loads(content)
            except (ValueError, UnicodeError):
                raise DinoError("Invalid rebuild state; inspect host before retry") from None

    def write(self, name, value):
        # Validate an existing destination before replacing it, including hard links.
        self.read(name)
        temporary = ".state-" + uuid.uuid4().hex
        fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=self.fd)
        try:
            with os.fdopen(fd, "w") as stream:
                json.dump(value, stream, separators=(",", ":"), allow_nan=False)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, name, src_dir_fd=self.fd, dst_dir_fd=self.fd)
            os.fsync(self.fd)
        finally:
            try:
                os.unlink(temporary, dir_fd=self.fd)
            except FileNotFoundError:
                pass
