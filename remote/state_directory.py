import errno
import fcntl
import json
import os
import re
import stat
import time
import uuid
from pathlib import Path

from common import DinoError

RESULT_FILE_PATTERN = re.compile(r"result-[a-f0-9]{32}\.json")
UNSAFE_OPEN_ERRNOS = frozenset({errno.ELOOP, errno.EISDIR, errno.ENXIO})
UNSAFE_DIR_ERRNOS = frozenset({errno.ELOOP, errno.ENOTDIR, errno.EEXIST})


def _open_file_error(error, default_message):
    if error.errno in UNSAFE_OPEN_ERRNOS:
        return DinoError("Unsafe controller state file")
    return DinoError(default_message)


class StateDirectory:
    def __init__(self, path=Path("/var/lib/dino"), owner_uid=0):
        self.fd = None
        self.owner_uid = owner_uid
        path = Path(path)
        try:
            # Ancestor symlinks could redirect even an O_NOFOLLOW open of the leaf.
            for parent in reversed(path.absolute().parents):
                if parent.is_symlink():
                    raise DinoError("Unsafe controller state directory")
            path.mkdir(mode=0o700, parents=True, exist_ok=True)
            self.fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            info = os.fstat(self.fd)
            if info.st_uid != owner_uid or not stat.S_ISDIR(info.st_mode) or info.st_mode & 0o022:
                raise DinoError("Unsafe controller state directory")
            os.fchmod(self.fd, 0o700)
        except DinoError:
            self.close()
            raise
        except OSError as error:
            self.close()
            if error.errno in UNSAFE_DIR_ERRNOS:
                raise DinoError("Unsafe controller state directory") from None
            raise DinoError("Cannot access controller state directory") from None

    def close(self):
        if self.fd is not None:
            os.close(self.fd)
            self.fd = None

    def _check(self, fd):
        try:
            info = os.fstat(fd)
            if info.st_uid != self.owner_uid or not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_mode & 0o022:
                raise DinoError("Unsafe controller state file")
            os.fchmod(fd, 0o600)
        except OSError:
            raise DinoError("Unsafe controller state file") from None

    def _validate_existing(self, name):
        try:
            fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=self.fd)
        except FileNotFoundError:
            return
        except OSError as error:
            raise _open_file_error(error, "Cannot access controller state file") from None
        try:
            self._check(fd)
        finally:
            os.close(fd)

    def lock(self, name, *, timeout=0.0, retry_interval=0.01):
        fd = None
        for attempt in range(5):
            try:
                fd = os.open(name, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600, dir_fd=self.fd)
                break
            except OSError as error:
                # Concurrent O_CREAT | O_NOFOLLOW on first lock creation can transiently return ENOENT on BSD/APFS.
                if error.errno == errno.ENOENT and attempt < 4:
                    continue
                raise _open_file_error(error, "Cannot lock controller state file") from None
        try:
            self._check(fd)
            deadline = time.monotonic() + timeout if timeout > 0 else None
            while True:
                try:
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    return fd
                except BlockingIOError:
                    if deadline is None:
                        os.close(fd)
                        return None
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        os.close(fd)
                        return None
                    time.sleep(min(retry_interval, remaining))
                except OSError:
                    raise DinoError("Cannot lock controller state file") from None
        except BaseException:
            os.close(fd)
            raise

    def read(self, name):
        try:
            fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=self.fd)
        except FileNotFoundError:
            return None
        except OSError as error:
            raise _open_file_error(error, "Cannot read controller state file") from None
        with os.fdopen(fd, "r", encoding="utf-8") as stream:
            self._check(stream.fileno())
            try:
                content = stream.read(16385)
            except UnicodeError:
                raise DinoError("Invalid rebuild state; inspect host before retry") from None
            except OSError:
                raise DinoError("Cannot read controller state file") from None
            if len(content) > 16384:
                raise DinoError("Invalid rebuild state; inspect host before retry")
            try:
                return json.loads(content)
            except (ValueError, UnicodeError):
                raise DinoError("Invalid rebuild state; inspect host before retry") from None

    def write(self, name, value):
        # Validate an existing destination before replacing it, including hard links.
        self._validate_existing(name)
        try:
            payload = json.dumps(value, separators=(",", ":"), allow_nan=False)
        except (ValueError, TypeError):
            raise DinoError("Invalid rebuild state; inspect host before retry") from None
        temporary = ".state-" + uuid.uuid4().hex
        try:
            fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=self.fd)
        except OSError:
            raise DinoError("Cannot persist controller state") from None
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as stream:
                stream.write(payload)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, name, src_dir_fd=self.fd, dst_dir_fd=self.fd)
            os.fsync(self.fd)
        except OSError:
            raise DinoError("Cannot persist controller state") from None
        finally:
            try:
                os.unlink(temporary, dir_fd=self.fd)
            except OSError:
                pass

    def prune_results(self, *, keep=20, preserve=None):
        try:
            names = os.listdir(self.fd)
        except OSError:
            return
        candidates = []
        for name in names:
            if name == preserve or not RESULT_FILE_PATTERN.fullmatch(name):
                continue
            try:
                info = os.lstat(name, dir_fd=self.fd)
            except OSError:
                continue
            if stat.S_ISREG(info.st_mode) and info.st_uid == self.owner_uid:
                candidates.append((info.st_mtime_ns, name))
        candidates.sort(reverse=True)
        allowed = max(0, keep - (1 if preserve else 0))
        for _, name in candidates[allowed:]:
            try:
                os.unlink(name, dir_fd=self.fd)
            except OSError:
                pass
