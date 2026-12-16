import os
import signal
import subprocess
import sys
import threading

from rebuild_progress import parse_guest_stage


class ProgressCaptureFailure(Exception):
    pass


# The guardian retains the lifecycle lock even when a command closes inherited fds.
GUARD_SOURCE = '''
import os, signal, subprocess, sys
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
lock_fd = int(sys.argv[1])
if stopped:
    sys.exit(128 + signal.SIGTERM)
child = subprocess.Popen(sys.argv[2:], pass_fds=(lock_fd,), start_new_session=True)
if stopped:
    stop(signal.SIGTERM, None)
sys.exit(child.wait())
'''


def _signal_process(process, sig, *, group):
    if group:
        try:
            os.killpg(process.pid, sig)
            return
        except ProcessLookupError:
            return
        except OSError:
            pass
    try:
        process.send_signal(sig)
    except ProcessLookupError:
        pass


def _terminate_and_reap(process, *, guarded):
    _signal_process(process, signal.SIGTERM, group=not guarded)
    try:
        process.communicate(timeout=5)
    except subprocess.TimeoutExpired:
        _signal_process(process, signal.SIGKILL, group=True)
        process.communicate()


def capture(args, *, input_text, environment, timeout, lock_fd, progress):
    read_fd, write_fd = os.pipe()
    errors = []
    guarded = lock_fd is not None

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
            _signal_process(process, signal.SIGTERM, group=not guarded)

    command = [sys.executable, "-c", GUARD_SOURCE, str(lock_fd), *args] if guarded else args
    try:
        process = subprocess.Popen(
            command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=write_fd,
            text=True, env=environment, pass_fds=((lock_fd,) if guarded else ()),
            start_new_session=True,
        )
    except BaseException:
        os.close(read_fd)
        raise
    finally:
        os.close(write_fd)

    reader = threading.Thread(target=consume, daemon=True)
    reader_started = False
    try:
        reader.start()
        reader_started = True
        stdout, _ = process.communicate(input=input_text, timeout=timeout)
    except subprocess.TimeoutExpired:
        _terminate_and_reap(process, guarded=guarded)
        if errors:
            raise ProgressCaptureFailure("Progress capture failed") from errors[0]
        raise
    except BaseException:
        _terminate_and_reap(process, guarded=guarded)
        raise
    finally:
        if reader_started:
            reader.join(timeout=5)
        else:
            os.close(read_fd)
    if reader.is_alive():
        raise ProgressCaptureFailure("Command output did not close")
    if errors:
        raise ProgressCaptureFailure("Progress capture failed") from errors[0]
    return subprocess.CompletedProcess(args, process.returncode, stdout)
