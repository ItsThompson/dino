import hashlib
import json
import re
import shlex
from dataclasses import dataclass

from common import DinoError
from guest_scripts import PROFILE, PROFILE_SOURCE_LINE, user_path
from upload_validation import decode_content, home_destination, relative_path
from validation import RESERVED_ENV, validate

MANIFEST = ".config/dino/manifest.json"
GENERATED = frozenset({".zshenv", ".config/dino/profile", ".config/systemd/user/rex.service.d/dino.conf"})
RESERVED_ENV_PREFIXES = ("LD_", "DYLD_", "PYTHON", "GIT_", "NIX_", "BASH_FUNC_")
GUEST_OPERATIONS = frozenset({"rebuild", "reload"})


@dataclass
class Manifest:
    files: dict
    credentials: list
    environment_keys: list | None
    toolbox_bins: list

    @classmethod
    def empty(cls):
        return cls(files={}, credentials=[], environment_keys=None, toolbox_bins=[])

    def to_dict(self):
        data = {
            "version": 1,
            "files": dict(self.files),
            "credentials": list(self.credentials),
        }
        if self.environment_keys is not None:
            data["environmentKeys"] = list(self.environment_keys)
        if self.toolbox_bins or self.environment_keys is not None:
            data["toolboxBins"] = list(self.toolbox_bins)
        return data

    def to_bytes(self):
        return json.dumps(self.to_dict(), sort_keys=True).encode()


@dataclass(frozen=True)
class ManifestState:
    raw: tuple | None
    manifest: Manifest


@dataclass(frozen=True)
class DecodedFile:
    path: str
    content: bytes
    mode: int = 0o644


@dataclass(frozen=True)
class DecodedGuestRequest:
    operation: str
    config: dict
    config_files: tuple
    nix_files: tuple
    secret_files: tuple
    environment: dict
    force: bool
    selection_files: tuple | None
    selection_toolbox: bool
    authorized_key: str | None = None


def is_reserved_env_key(key):
    return key in RESERVED_ENV or key.startswith(RESERVED_ENV_PREFIXES)


def fingerprint(snapshot):
    if snapshot is None:
        return None
    content, mode = snapshot
    return {"sha256": hashlib.sha256(content).hexdigest(), "mode": mode}


def parse_manifest(snapshot):
    if snapshot is None:
        return Manifest.empty()
    try:
        manifest = json.loads(snapshot[0])
        if (
            not isinstance(manifest, dict)
            or type(manifest["version"]) is not int
            or manifest["version"] != 1
            or not isinstance(manifest["files"], dict)
            or not isinstance(manifest["credentials"], list)
        ):
            raise ValueError("Invalid manifest")
        for key, value in manifest["files"].items():
            area, path = key.split(":", 1)
            relative_path(path)
            if area == "home" and path not in GENERATED:
                home_destination(path)
            elif area != "home" and area != "nix":
                raise ValueError("Invalid manifest area")
            if area == "nix" and not (path.endswith(".nix") or path.split("/")[-1] == "flake.lock"):
                raise ValueError("Invalid manifest Nix path")
            if not isinstance(value, dict) or not re.fullmatch(r"[a-f0-9]{64}", value["sha256"]) or value["mode"] not in {0o644, 0o755}:
                raise ValueError("Invalid manifest checksum")
        for path in manifest["credentials"]:
            home_destination(path, credentials=True)
        bins = manifest.get("toolboxBins", [])
        if not isinstance(bins, list):
            raise ValueError("Invalid manifest toolbox names")
        for name in bins:
            relative_path(name)
            if "/" in name:
                raise ValueError("Invalid manifest toolbox name")
        if len(set(bins)) != len(bins):
            raise ValueError("Invalid manifest toolbox names")
        environment_keys = None
        if "environmentKeys" in manifest:
            keys = manifest["environmentKeys"]
            if not isinstance(keys, list) or not all(isinstance(key, str) and re.fullmatch(r"[A-Z][A-Z0-9_]*", key) for key in keys):
                raise ValueError("Invalid manifest environment keys")
            environment_keys = list(keys)
        return Manifest(
            files=dict(manifest["files"]),
            credentials=list(manifest["credentials"]),
            environment_keys=environment_keys,
            toolbox_bins=list(bins),
        )
    except (DinoError, KeyError, TypeError, ValueError):
        raise ValueError("Invalid Dino apply manifest") from None


def read_manifest(tree):
    raw = tree.read(MANIFEST)
    return ManifestState(raw=raw, manifest=parse_manifest(raw))


def environment_files(environment):
    exports = "".join("export " + key + "=" + shlex.quote(value) + "\n" for key, value in environment.items())
    systemd = "".join(key + '="' + value.replace("\\", "\\\\").replace('"', '\\"') + '"\n' for key, value in environment.items())
    return exports, systemd


def managed_environment_keys(content):
    tokens = shlex.split(content)
    keys = set()
    for index in range(0, len(tokens), 2):
        if index + 1 >= len(tokens) or tokens[index] not in {"export", "unset"}:
            raise ValueError("Invalid managed environment file")
        key = tokens[index + 1].split("=", 1)[0]
        if not re.fullmatch(r"[A-Z][A-Z0-9_]*", key):
            raise ValueError("Invalid managed environment key")
        keys.add(key)
    return keys


def build_generated_files(home, config, environment, previous_manifest, legacy_env_snapshot):
    if previous_manifest.environment_keys is not None:
        previous_keys = list(previous_manifest.environment_keys)
    elif legacy_env_snapshot is not None:
        try:
            previous_keys = sorted(managed_environment_keys(legacy_env_snapshot[0].decode()))
        except (UnicodeDecodeError, ValueError):
            raise ValueError("Invalid legacy Dino environment file") from None
    else:
        previous_keys = []
    removed = set(previous_keys) - set(environment)
    if any(is_reserved_env_key(key) for key in removed):
        raise ValueError("Invalid managed environment key")
    exports, systemd = environment_files(environment)
    exports = "".join("unset " + key + "\n" for key in sorted(removed)) + exports
    dropin = (
        "[Service]\n"
        "EnvironmentFile=%h/.config/dino/systemd-environment\n"
        'Environment="PATH=' + user_path(str(home)) + '"\n'
    )
    if config["rex"]["tailscale"]:
        dropin += (
            "ExecStart=\n"
            "ExecStart=%h/.local/state/dino/toolbox/bin/rex server run --log-format text --tailscale --tailscale-hostname "
            + config["ssh"]["alias"] + "\n"
        )
    generated = {
        ".zshenv": (PROFILE_SOURCE_LINE.encode(), 0o644),
        ".config/dino/profile": (PROFILE.encode(), 0o644),
        ".config/systemd/user/rex.service.d/dino.conf": (dropin.encode(), 0o644),
    }
    secret_generated = {
        ".config/dino/environment": exports.encode(),
        ".config/dino/systemd-environment": systemd.encode(),
    }
    merged_keys = sorted(set(previous_keys) | set(environment))
    return generated, secret_generated, merged_keys


def normalize_decoded_files(items, *, path_key="destination", default_mode=0o644):
    decoded = []
    for item in items:
        if isinstance(item, DecodedFile):
            decoded.append(item)
        else:
            decoded.append(DecodedFile(item[path_key], decode_content(item["content"]), item.get("mode", default_mode)))
    return tuple(decoded)


def decode_guest_request(request):
    if isinstance(request, DecodedGuestRequest):
        return request
    validate(request, guest=True)
    operation = request["operation"]
    if operation not in GUEST_OPERATIONS:
        raise ValueError("Unsupported guest operation: " + operation)
    credentials = request["credentials"]
    selection = request.get("selection")
    return DecodedGuestRequest(
        operation=operation,
        config=request["config"],
        config_files=normalize_decoded_files(request["configFiles"], path_key="destination", default_mode=0o644),
        nix_files=normalize_decoded_files(request.get("nixFiles", []), path_key="path", default_mode=0o644),
        secret_files=normalize_decoded_files(credentials.get("files", []), path_key="destination", default_mode=0o600),
        environment=dict(credentials.get("environment", {})),
        force=request.get("force", False),
        selection_files=tuple(selection["files"]) if selection is not None else None,
        selection_toolbox=selection["toolbox"] if selection is not None else True,
        authorized_key=request.get("authorizedKey"),
    )
