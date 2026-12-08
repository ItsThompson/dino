import re
import shlex
from pathlib import Path

from common import DinoError
from host_boot import atomic_install, managed_content

OS_RELEASE = Path("/etc/os-release")
SOURCE_FILE = Path("/etc/apt/sources.list.d/zabbly-incus-lts-6.0.sources")
SOURCES_DIRECTORY = Path("/etc/apt/sources.list.d")
SOURCES_LIST = Path("/etc/apt/sources.list")
KEY_FILE = Path("/etc/apt/keyrings/zabbly.asc")
KEY_URL = "https://pkgs.zabbly.com/key.asc"
KEY_FINGERPRINT = "4EFC590696CB15B87C73A3AD82CC8797C838DCFD"
REPOSITORY = "https://pkgs.zabbly.com/incus/lts-6.0"
HOST_PACKAGES = ("btrfs-progs", "uidmap", "dnsmasq-base", "nftables", "kmod", "apparmor")
UBUNTU_SUITES = {"24.04": "noble", "26.04": "resolute"}
GPG_COMMAND = ["gpg", "--no-options", "--batch", "--homedir", "/proc",
               "--no-keyring", "--no-auto-check-trustdb", "--trust-model", "always",
               "--with-colons", "--show-keys"]


def incus_release(version):
    match = re.fullmatch(r"(?:\d+:)?(\d+)\.(\d+)(?:\.(\d+))?(?:[-+][A-Za-z0-9.+-]+)?", version)
    return tuple(int(part or 0) for part in match.groups()) if match else None


def supports_incus_version(version):
    release = incus_release(version)
    if release is None:
        return False
    major, minor, patch = release
    return major > 6 or (major == 6 and (minor >= 19 or (minor == 0 and patch >= 7)))


def require_safe_lts_upgrade(version):
    release = incus_release(version)
    if release and release[0] == 6 and 1 <= release[1] <= 18:
        raise DinoError("Incus " + version + " requires a manual supported forward upgrade; refusing an automatic downgrade to LTS 6.0")


def _source(suite):
    return ("Enabled: yes\nTypes: deb\nURIs: " + REPOSITORY
            + "\nSuites: " + suite + "\nComponents: main\nArchitectures: amd64\nSigned-By: " + str(KEY_FILE) + "\n")


def _validate_key(runner, content):
    result = runner.run(GPG_COMMAND, input_text=content, check=False)
    records = [line.split(":") for line in result.stdout.splitlines()]
    primary_keys = [row for row in records if row[0] == "pub"]
    fingerprints = [row[9] for row in records if row[0] == "fpr" and len(row) > 9]
    if result.code or len(primary_keys) != 1 or not fingerprints or fingerprints[0] != KEY_FINGERPRINT:
        raise DinoError("Incus signing key does not match the approved Zabbly fingerprint")


def validate_package_source(runner):
    try:
        fields = dict(line.split("=", 1) for line in OS_RELEASE.read_text().splitlines()
                      if "=" in line and not line.startswith("#"))
        values = {key: shlex.split(value)[0] for key, value in fields.items() if value}
    except (OSError, ValueError, IndexError):
        raise DinoError("Cannot validate Ubuntu package support from /etc/os-release") from None
    suite = UBUNTU_SUITES.get(values.get("VERSION_ID"))
    if values.get("ID") != "ubuntu" or suite is None or values.get("VERSION_CODENAME") != suite:
        raise DinoError("Automatic Incus installation supports only Ubuntu 24.04 (noble) or 26.04 (resolute)")
    if runner.run(["dpkg", "--print-architecture"]).stdout.strip() != "amd64":
        raise DinoError("The approved Incus source supports only Ubuntu amd64 hosts")
    source = managed_content(SOURCE_FILE)
    if source is not None and source != _source(suite):
        raise DinoError("Refusing changed or foreign Incus apt source: " + str(SOURCE_FILE))
    candidates = [SOURCES_LIST, *SOURCES_DIRECTORY.glob("*.list"), *SOURCES_DIRECTORY.glob("*.sources")]
    for path in candidates:
        if path == SOURCE_FILE:
            continue
        content = managed_content(path)
        if content and ("zabbly" in content.lower() or "incus" in content.lower()):
            raise DinoError("Unrecognized Incus apt source; review it manually: " + str(path))
    key = managed_content(KEY_FILE)
    if key is not None:
        _validate_key(runner, key)
    return suite


def _installed(runner, package):
    result = runner.run(["dpkg-query", "-W", "--showformat=${db:Status-Abbrev}", package], check=False)
    return result.code == 0 and result.stdout.strip() == "ii"


def _approved_version(runner, suite):
    result = runner.run(["apt-cache", "madison", "incus"])
    for line in result.stdout.splitlines():
        columns = [part.strip() for part in line.split("|")]
        if len(columns) != 3:
            continue
        package, version, origin = columns
        location = origin.split()
        if (package != "incus" or len(location) < 2
                or location[0].rstrip("/") != REPOSITORY or location[1] != suite + "/main"):
            continue
        if supports_incus_version(version):
            return version
    raise DinoError("Approved Zabbly lts-6.0 repository has no Incus >= 6.0.7 LTS package with the nested AppArmor fix")


def prepare_packages(runner, *, incus_supported):
    suite = validate_package_source(runner)
    packages_ready = all(_installed(runner, package) for package in HOST_PACKAGES)
    if packages_ready and incus_supported:
        return
    runner.run(["apt-get", "update"])
    runner.run(["apt-get", "install", "-y", "--no-install-recommends",
                "ca-certificates", "curl", "gnupg", *HOST_PACKAGES])
    if incus_supported:
        return
    key = managed_content(KEY_FILE)
    if key is None:
        key = runner.run(["curl", "--fail", "--silent", "--show-error", "--proto", "=https", KEY_URL]).stdout
        _validate_key(runner, key)
        atomic_install(KEY_FILE, key)
    atomic_install(SOURCE_FILE, _source(suite))
    # A scoped refresh must retain Ubuntu's lists for Incus dependencies.
    runner.run(["apt-get", "-o", "Dir::Etc::sourcelist=" + str(SOURCE_FILE),
                "-o", "Dir::Etc::sourceparts=-", "-o", "APT::Get::List-Cleanup=0", "update"])
    version = _approved_version(runner, suite)
    runner.run(["apt-get", "install", "-y", "--no-install-recommends",
                "incus=" + version, "incus-client=" + version])
