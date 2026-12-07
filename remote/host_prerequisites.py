import json
import os
import re
from pathlib import Path

from common import DinoError
from host_packages import require_safe_lts_upgrade, supports_incus_version

PID1 = Path("/proc/1/comm")
CGROUP_CONTROLLERS = Path("/sys/fs/cgroup/cgroup.controllers")
FILESYSTEMS = Path("/proc/filesystems")
APPARMOR_ENABLED = Path("/sys/module/apparmor/parameters/enabled")
APPARMOR_PROFILES = Path("/sys/kernel/security/apparmor/profiles")
KERNEL_RELEASE = Path("/proc/sys/kernel/osrelease")
INCUS_DIRECTORY = Path("/var/lib/incus")
WINDOWS_SPACE_SCRIPT = r"""
$ErrorActionPreference = 'Stop'
try {
    $name = [Console]::In.ReadToEnd() | ConvertFrom-Json
    $distros = @(Get-ChildItem -LiteralPath 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Lxss' |
        Get-ItemProperty | Where-Object { $_.DistributionName -ceq $name })
    if ($distros.Count -ne 1) { throw 'Cannot identify the WSL backing disk' }
    $base = [Environment]::ExpandEnvironmentVariables($distros[0].BasePath)
    $filename = $distros[0].VhdFileName
    if (-not $filename) { $filename = 'ext4.vhdx' }
    $disk = Get-Item -LiteralPath (Join-Path $base $filename)
    $volumes = @(Get-Volume -FilePath $disk.FullName)
    if ($volumes.Count -ne 1 -or $null -eq $volumes[0].SizeRemaining) {
        throw 'Cannot identify physical free space'
    }
    [Console]::WriteLine([UInt64]$volumes[0].SizeRemaining)
} catch { [Console]::Error.WriteLine($_.Exception.Message); exit 1 }
"""
WINDOWS_SPACE_COMMAND = [
    "/mnt/c/Windows/System32/WindowsPowerShell/v1.0/powershell.exe",
    "-NoLogo", "-NoProfile", "-NonInteractive", "-Command", WINDOWS_SPACE_SCRIPT,
]


def windows_free_bytes(runner):
    try:
        path = runner.run(["wslpath", "-w", "/"]).stdout.strip()
        match = re.fullmatch(r"\\\\(?:wsl\.localhost|wsl\$)\\([^\\/]+)\\?", path, re.IGNORECASE)
        if not match:
            raise DinoError("Cannot identify the current WSL distribution")
        output = runner.run(WINDOWS_SPACE_COMMAND, input_text=json.dumps(match.group(1))).stdout.strip()
        if not re.fullmatch(r"[0-9]+", output):
            raise DinoError("Invalid physical free-space response")
        return int(output)
    except DinoError as error:
        raise DinoError("Windows physical free space is unavailable: " + str(error)) from error


def _read(path, diagnostic):
    try:
        return path.read_text().strip()
    except OSError:
        raise DinoError(diagnostic) from None


def _check_kernel(runner):
    if os.geteuid() != 0:
        raise DinoError("Host preparation requires root through noninteractive administration")
    if _read(PID1, "systemd is unavailable") != "systemd":
        raise DinoError("Host PID 1 must be systemd")
    controllers = _read(CGROUP_CONTROLLERS, "cgroup v2 is required").split()
    if not {"cpu", "memory", "pids"}.issubset(controllers):
        raise DinoError("cgroup v2 CPU, memory, and pids controllers are required")
    filesystems = _read(FILESYSTEMS, "Cannot inspect kernel filesystems").split()
    if "btrfs" not in filesystems:
        available = runner.run(["modprobe", "--dry-run", "btrfs"], check=False)
        if available.code:
            raise DinoError("Btrfs is unavailable; install matching kernel modules")
    if _read(APPARMOR_ENABLED, "AppArmor kernel support is unavailable") != "Y":
        raise DinoError("AppArmor kernel enforcement is disabled; enable it and restart the host manually")
    backing = INCUS_DIRECTORY
    while not backing.exists() and backing != backing.parent:
        backing = backing.parent
    filesystem = runner.run(["findmnt", "-n", "-o", "FSTYPE", "--target", str(backing)]).stdout.strip()
    if filesystem not in {"ext4", "btrfs", "xfs", "zfs"}:
        raise DinoError("Incus requires Linux filesystem backing, not " + (filesystem or "an unknown filesystem"))
    release = _read(KERNEL_RELEASE, "Cannot identify the host kernel").lower()
    return "microsoft" in release or "wsl" in release


def _check_enforcement(runner):
    result = runner.run(["aa-status", "--enabled"], check=False)
    profiles = _read(APPARMOR_PROFILES, "AppArmor enforcement profiles are unavailable")
    if result.code or not any(line.endswith(" (enforce)") for line in profiles.splitlines()):
        raise DinoError("AppArmor must load profiles in enforce mode before provisioning")


def _incus_version(runner):
    try:
        result = runner.run(["incus", "--version"], check=False)
    except DinoError:
        return "", False
    version = result.stdout.strip() if not result.code else ""
    require_safe_lts_upgrade(version)
    try:
        server = runner.run(["incus", "--force-local", "query", "/1.0"], check=False)
        data = json.loads(server.stdout)
        server_version = data["environment"]["server_version"]
        if server.code or not isinstance(server_version, str):
            return "", False
    except (DinoError, ValueError, TypeError, KeyError):
        return version, False
    require_safe_lts_upgrade(server_version)
    if not supports_incus_version(version):
        return version, False
    return server_version, supports_incus_version(server_version)


def prepare_host(runner, config):
    from host_boot import configure_boot, prepare_boot, prepare_incus_service, require_incus_unit_state, validate_boot_files, validate_boot_runtime
    from host_packages import prepare_packages, validate_package_source

    wsl = _check_kernel(runner)
    validate_package_source(runner)
    if wsl:
        validate_boot_files()
        validate_boot_runtime(runner)
    _, supported = _incus_version(runner)
    require_incus_unit_state(runner, allow_missing=True)
    if wsl:
        configure_boot(runner)
    prepare_packages(runner, incus_supported=supported)
    if "btrfs" not in _read(FILESYSTEMS, "Cannot inspect kernel filesystems").split():
        runner.run(["modprobe", "btrfs"])
    if wsl:
        prepare_boot(runner)
    else:
        if runner.run(["systemctl", "is-enabled", "apparmor.service"], check=False).stdout.strip() != "enabled":
            runner.run(["systemctl", "enable", "apparmor.service"])
        if runner.run(["systemctl", "is-active", "apparmor.service"], check=False).code:
            runner.run(["systemctl", "start", "apparmor.service"])
        prepare_incus_service(runner)
    version, supported = _incus_version(runner)
    if not supported and re.fullmatch(r"\d+\.\d+(?:\.\d+)?", version):
        client = runner.run(["incus", "--version"]).stdout.strip()
        if supports_incus_version(client):
            runner.run(["systemctl", "restart", "incus.service"])
    return check_host(runner, config)


def check_host(runner, config, *, allow_package_upgrade=False):
    wsl = _check_kernel(runner)
    _check_enforcement(runner)
    version, supported = _incus_version(runner)
    if not supported:
        if not allow_package_upgrade:
            raise DinoError("Incus >= 6.0.7 within LTS 6.0, or >= 6.19, is required; use an explicit bootstrap or confirmed rebuild with the approved Zabbly lts-6.0 source")
        from host_packages import validate_package_source
        validate_package_source(runner)
    if wsl:
        from host_boot import check_boot
        check_boot(runner)
    return {"ready": True, "wsl": wsl, "incusVersion": version,
            "packageUpgradeRequired": not supported}
