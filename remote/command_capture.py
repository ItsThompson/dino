import os
import subprocess
import sys
import threading

from rebuild_progress import parse_guest_stage

# The guardian retains the lifecycle lock even when a command closes inherited fds.
GUARD_SOURCE = '''
import os, signal, subprocess, sys
lock_fd = int(sys.argv[1])
child = None
stopped = False
def stop(signum, frame):
    global stopped
    stopped = True
    if child is not None:
        try:
            os.killpg(child.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
signal.signal(signal.SIGTERM, stop)
child = subprocess.Popen(sys.argv[2:], pass_fds=(lock_fd,), start_new_session=True)
if stopped:
    stop(signal.SIGTERM, None)
sys.exit(child.wait())
'''


def capture(args, *, input_text, environment, timeout, lock_fd, progress):
    read_fd, write_fd = os.pipe()
    errors = []

    def consume():
        pending = b""
        oversized = False
        try:
            with os.fdopen(read_fd, "rb") as stream:
                while True:
                    chunk = stream.read1(4096)
                    if not chunk:
                        return
                    for part in chunk.splitlines(keepends=True):
                        if not oversized:
                            pending += part
                            if len(pending) > 4096:
                                pending = b""
                                oversized = True
                        if part.endswith(b"\n"):
                            if not oversized:
                                stage = parse_guest_stage(pending)
                                if stage:
                                    progress(stage)
                            pending = b""
                            oversized = False
        except Exception as error:
            errors.append(error)
            process.terminate()

    command = args if lock_fd is None else [sys.executable, "-c", GUARD_SOURCE, str(lock_fd), *args]
    try:
        process = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=write_fd,
                                   text=True, env=environment, pass_fds=(() if lock_fd is None else (lock_fd,)))
    except BaseException:
        os.close(read_fd)
        raise
    finally:
        os.close(write_fd)
    reader = threading.Thread(target=consume, daemon=True)
    reader.start()
    try:
        stdout, _ = process.communicate(input=input_text, timeout=timeout)
    except BaseException:
        process.terminate()
        try:
            process.communicate(timeout=5)
        except subprocess.TimeoutExpired:
            process.kill()
            process.communicate()
        raise
    finally:
        reader.join(timeout=5)
    if reader.is_alive():
        raise OSError("Command output did not close")
    if errors:
        raise OSError("Progress capture failed")
    return subprocess.CompletedProcess(args, process.returncode, stdout)
