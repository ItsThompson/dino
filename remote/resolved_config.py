import re

from upload_validation import home_destination, local_source, require, validate_mapping_metadata

CONFIG_KEYS = {"version", "target", "gpu", "rex", "host", "instance", "user", "image", "limits", "ssh", "pi", "files", "credentials"}


def exact_fields(value, keys, label):
    require(isinstance(value, dict) and set(value) == set(keys), "Unknown or missing " + label + " fields")


def credential_source(source):
    require(isinstance(source, dict), "Invalid credential source")
    kind = source.get("type")
    fields = {"env": "name", "file": "path", "github": "hostname"}
    require(isinstance(kind, str) and kind in fields, "Invalid credential source type")
    field = fields[kind]
    exact_fields(source, {"type", field}, "credential source")
    value = source[field]
    local_source(value)
    if kind == "env":
        require(bool(re.fullmatch(r"[A-Z][A-Z0-9_]*", value)), "Invalid credential environment source")
    if kind == "github":
        require(bool(re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9.-]*", value)), "Invalid GitHub hostname")


def validate_config(config):
    require(isinstance(config, dict) and type(config.get("version")) is int and config["version"] == 2, "Invalid config version")
    require(not set(config) - CONFIG_KEYS, "Unknown config fields")
    exact_fields(config, CONFIG_KEYS, "config")
    target = config["target"]
    require(isinstance(target, str) and bool(re.fullmatch(r"[a-z][a-z0-9-]{0,62}", target)), "Invalid target")
    require(target not in {"default", "all", "none", "targets", "constructor", "prototype"}, "Reserved target name")
    require(isinstance(config["gpu"], str) and config["gpu"] in {"none", "wsl-nvidia"}, "Invalid GPU capability")
    name = config["instance"]
    require(isinstance(name, str) and bool(re.fullmatch(r"[a-z][a-z0-9-]{0,61}[a-z0-9]|[a-z]", name)), "Invalid instance name")
    require(name not in {"default", "dino"}, "Reserved instance name")
    user = config["user"]
    require(isinstance(user, str) and bool(re.fullmatch(r"[a-z_][a-z0-9_-]{0,30}", user)), "Invalid workspace user")
    require(user not in {"root", "ubuntu", "nobody", "daemon", "incus", "www-data"}, "Reserved workspace user")
    require(config["image"] == "images:ubuntu/24.04", "Unexpected image")
    require(isinstance(config["host"], str) and bool(re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9@._:-]*", config["host"])), "Invalid host")
    limits = config["limits"]
    exact_fields(limits, {"cpus", "memoryGiB", "diskGiB", "poolGiB"}, "resource limit")
    for key in limits:
        require(type(limits[key]) is int and 0 < limits[key] <= 4096, "Invalid resource limit")
    require(limits["poolGiB"] >= limits["diskGiB"] + 10, "Pool requires 10 GiB of headroom")
    ssh = config["ssh"]
    exact_fields(ssh, {"alias", "publicKey", "identityFile"}, "SSH")
    require(isinstance(ssh["alias"], str) and bool(re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*", ssh["alias"])), "Invalid SSH alias")
    rex = config["rex"]
    exact_fields(rex, {"tailscale"}, "Rex")
    require(type(rex["tailscale"]) is bool, "Invalid Rex Tailscale flag")
    if rex["tailscale"]:
        require(bool(re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", ssh["alias"])), "Rex Tailscale requires a lowercase DNS label of at most 63 characters")
    administrative_hostname = config["host"].rsplit("@", 1)[-1]
    require(ssh["alias"].lower() != administrative_hostname.lower(), "Workspace SSH alias collides with administrative host")
    local_source(ssh["publicKey"])
    local_source(ssh["identityFile"])
    validate_mapping_metadata(config)
    exact_fields(config["pi"], {"source", "exclude"}, "Pi")
    for mapping in config["files"]:
        exact_fields(mapping, {"source", "destination", "exclude"}, "file mapping")
    credentials = config["credentials"]
    exact_fields(credentials, {"environment", "files"}, "credential references")
    require(isinstance(credentials["environment"], dict), "Invalid credential environment references")
    for key, source in credentials["environment"].items():
        require(isinstance(key, str) and bool(re.fullmatch(r"[A-Z][A-Z0-9_]*", key)), "Invalid credential environment destination")
        credential_source(source)
    require(isinstance(credentials["files"], list), "Invalid credential file references")
    for item in credentials["files"]:
        exact_fields(item, {"source", "destination"}, "credential file reference")
        credential_source(item["source"])
        home_destination(item["destination"], credentials=True)
