import os
import stat
import tempfile
from pathlib import Path

from common import DinoError

OWNER_UID = 0
SYSTEMD_DIRECTORY = Path("/etc/systemd/system")
INCUS_ACTIVATORS = ("incus.socket", "incus-startup.service")
SECURITYFS_UNIT = """[Unit]
Description=Mount the kernel security filesystem on WSL
DefaultDependencies=no
Before=sysinit.target apparmor.service
ConditionPathIsMountPoint=!/sys/kernel/security

[Service]
Type=oneshot
ExecStart=/usr/bin/mount -t securityfs -o nosuid,nodev,noexec securityfs /sys/kernel/security
RemainAfterExit=yes

[Install]
WantedBy=sysinit.target
"""
APPARMOR_DROPIN = """[Unit]
Requires=dino-securityfs.service
After=dino-securityfs.service
"""
INCUS_DROPIN = """[Unit]
Requires=apparmor.service
After=apparmor.service

[Service]
ExecStartPre=/usr/sbin/aa-status --enabled
"""


def managed_content(path):
    for candidate in [path, *path.parents]:
        try:
            info = candidate.lstat()
        except FileNotFoundError:
            continue
        if (stat.S_ISLNK(info.st_mode) or info.st_uid not in {0, OWNER_UID}
                or info.st_mode & 0o022):
            raise DinoError("Unsafe ownership or permissions: " + str(candidate))
        if candidate == path:
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                raise DinoError("Unsafe managed file: " + str(path))
        elif not stat.S_ISDIR(info.st_mode):
            raise DinoError("Unsafe managed directory: " + str(candidate))
    try:
        return path.read_text()
    except FileNotFoundError:
        return None
    except (OSError, UnicodeError):
        raise DinoError("Cannot read managed file: " + str(path)) from None


def atomic_install(path, content):
    existing = managed_content(path)
    if existing == content:
        return False
    if existing is not None:
        raise DinoError("Refusing changed managed file: " + str(path))
    path.parent.mkdir(mode=0o755, parents=True, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(prefix=".dino-", dir=path.parent)
    try:
        with os.fdopen(descriptor, "w") as output:
            output.write(content)
            output.flush()
            os.fchmod(output.fileno(), 0o644)
            os.fsync(output.fileno())
        # A hard link publishes a complete file without replacing a concurrent writer.
        os.link(temporary, path)
        directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
    except OSError as error:
        raise DinoError("Cannot safely install managed file: " + str(path)) from error
    finally:
        os.unlink(temporary)
    return True


def _files():
    return {
        SYSTEMD_DIRECTORY / "dino-securityfs.service": SECURITYFS_UNIT,
        SYSTEMD_DIRECTORY / "apparmor.service.d/securityfs.conf": APPARMOR_DROPIN,
        SYSTEMD_DIRECTORY / "incus.service.d/apparmor.conf": INCUS_DROPIN,
    }


def validate_boot_files(*, required=False):
    for path, content in _files().items():
        existing = managed_content(path)
        if existing is not None and existing != content:
            raise DinoError("Unsafe WSL boot configuration: " + str(path))
        if required and existing is None:
            raise DinoError("Missing WSL boot configuration; run explicit host preparation: " + str(path))
    for service, allowed in [("apparmor", "securityfs.conf"), ("incus", "apparmor.conf")]:
        directory = SYSTEMD_DIRECTORY / (service + ".service.d")
        if directory.exists() and any(path.name != allowed for path in directory.glob("*.conf")):
            raise DinoError("Unrecognized WSL boot configuration: " + str(directory))
    mount_unit = SYSTEMD_DIRECTORY / "sys-kernel-security.mount"
    if mount_unit.exists() or mount_unit.is_symlink():
        raise DinoError("Unsafe WSL boot configuration: remove the conflicting securityfs .mount unit manually")


def _property(runner, service, name):
    return runner.run(["systemctl", "show", service, "--property=" + name, "--value"]).stdout.strip()


def validate_boot_runtime(runner):
    fragment = runner.run(["systemctl", "show", "dino-securityfs.service", "--property=FragmentPath", "--value"], check=False)
    if fragment.stdout.strip() not in {"", str(SYSTEMD_DIRECTORY / "dino-securityfs.service")}:
        raise DinoError("Unsafe effective securityfs service")
    mount = runner.run(["findmnt", "-n", "-o", "FSTYPE", "--mountpoint", "/sys/kernel/security"], check=False)
    if mount.code == 0 and mount.stdout.strip() != "securityfs":
        raise DinoError("Unsafe filesystem mounted at /sys/kernel/security")
    for service, allowed in [
        ("dino-securityfs.service", ""),
        ("apparmor.service", str(SYSTEMD_DIRECTORY / "apparmor.service.d/securityfs.conf")),
        ("incus.service", str(SYSTEMD_DIRECTORY / "incus.service.d/apparmor.conf")),
    ]:
        result = runner.run(["systemctl", "show", service, "--property=DropInPaths", "--value"], check=False)
        if result.stdout.strip() not in {"", allowed}:
            raise DinoError("Unsafe effective WSL boot drop-ins: " + service)


def _has_securityfs(runner):
    result = runner.run(["findmnt", "-n", "-o", "FSTYPE", "--mountpoint", "/sys/kernel/security"], check=False)
    return result.code == 0 and result.stdout.strip() == "securityfs"


def check_boot(runner):
    validate_boot_files(required=True)
    if not _has_securityfs(runner):
        raise DinoError("WSL securityfs must be mounted at /sys/kernel/security")
    for service, dependency, dropin in [
        ("apparmor.service", "dino-securityfs.service", "securityfs.conf"),
        ("incus.service", "apparmor.service", "apparmor.conf"),
    ]:
        for relation in ("Requires", "After"):
            if dependency not in _property(runner, service, relation).split():
                raise DinoError("WSL boot dependency is not effective: " + service + " " + relation)
        expected = str(SYSTEMD_DIRECTORY / (service + ".d") / dropin)
        if _property(runner, service, "DropInPaths").split() != [expected]:
            raise DinoError("Unsafe effective WSL boot drop-ins: " + service)
    if _property(runner, "dino-securityfs.service", "FragmentPath") != str(SYSTEMD_DIRECTORY / "dino-securityfs.service"):
        raise DinoError("Unsafe effective securityfs service")
    if _property(runner, "dino-securityfs.service", "DropInPaths"):
        raise DinoError("Unsafe effective securityfs service drop-ins")
    command = _property(runner, "incus.service", "ExecStartPre")
    if "/usr/sbin/aa-status --enabled" not in command:
        raise DinoError("Incus AppArmor startup guard is not effective")
    for service in ("dino-securityfs.service", "apparmor.service", "incus.service"):
        if _property(runner, service, "NeedDaemonReload") != "no":
            raise DinoError("WSL boot configuration requires systemd daemon-reload: " + service)
        if service != "incus.service" and runner.run(["systemctl", "is-enabled", service], check=False).stdout.strip() != "enabled":
            raise DinoError("WSL boot service is not enabled: " + service)
        if service != "dino-securityfs.service" and runner.run(["systemctl", "is-active", service], check=False).code:
            raise DinoError("WSL boot service is not active: " + service)
    check_incus_activation(runner)


def configure_boot(runner):
    validate_boot_files()
    changed = False
    for path, content in _files().items():
        changed = atomic_install(path, content) or changed
    stale = not changed and any(_property(runner, service, "NeedDaemonReload") == "yes"
                                for service in ("dino-securityfs.service", "apparmor.service", "incus.service"))
    if changed or stale:
        runner.run(["systemctl", "daemon-reload"])


def require_incus_unit_state(runner, *, allow_missing=False):
    result = runner.run(["systemctl", "is-enabled", "incus.service"], check=False)
    state = result.stdout.strip()
    if allow_missing and result.code and state in {"", "not-found"}:
        return
    if result.code or state not in {"enabled", "indirect"}:
        raise DinoError("Incus daemon unit cannot recover after reboot: " + (state or "unknown state"))


def check_incus_activation(runner):
    require_incus_unit_state(runner)
    for unit in INCUS_ACTIVATORS:
        if runner.run(["systemctl", "is-enabled", unit], check=False).stdout.strip() != "enabled":
            raise DinoError("Incus boot activation unit is not enabled: " + unit)
    if runner.run(["systemctl", "is-active", "incus.socket"], check=False).code:
        raise DinoError("Incus activation socket is not active: incus.socket")


def prepare_incus_service(runner):
    require_incus_unit_state(runner)
    # Incus declares Also= units instead of an enableable daemon target.
    for unit in INCUS_ACTIVATORS:
        if runner.run(["systemctl", "is-enabled", unit], check=False).stdout.strip() != "enabled":
            runner.run(["systemctl", "enable", unit])
    for unit in ("incus.socket", "incus.service"):
        if runner.run(["systemctl", "is-active", unit], check=False).code:
            runner.run(["systemctl", "start", unit])
    check_incus_activation(runner)


def prepare_boot(runner):
    for service in ("dino-securityfs.service", "apparmor.service"):
        if runner.run(["systemctl", "is-enabled", service], check=False).stdout.strip() != "enabled":
            runner.run(["systemctl", "enable", service])
        if service == "dino-securityfs.service":
            if not _has_securityfs(runner):
                runner.run(["systemctl", "start", service])
        elif runner.run(["systemctl", "is-active", service], check=False).code:
            runner.run(["systemctl", "start", service])
    prepare_incus_service(runner)
    check_boot(runner)
