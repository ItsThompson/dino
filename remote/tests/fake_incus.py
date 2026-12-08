import json
from urllib.parse import urlsplit

from common import MARKER, OWNER, Result


class FakeRunner:
    def __init__(self):
        self.calls = []
        self.resources = {
            "/1.0/projects": [], "/1.0/storage-pools": [],
            "/1.0/networks": [], "/1.0/profiles": [], "/1.0/instances": [],
        }
        self.state = {"pid": 123, "status": "Running", "memory": {"usage": 100}, "disk": {"root": {"usage": 200}},
                      "network": {"eth0": {"addresses": [{"family": "inet", "scope": "global", "address": "10.1.2.3"}]}}}

    def stage(self, stage):
        pass

    def run(self, args, *, input_text=None, **kwargs):
        self.calls.append((list(args), input_text))
        if args == ["incus", "--version"]:
            return Result(0, "6.0.7\n")
        if args == ["findmnt", "-n", "-o", "FSTYPE,OPTIONS", "--mountpoint", "/var/lib/incus/storage-pools/dino"]:
            return Result(0, "btrfs rw,relatime,user_subvol_rm_allowed\n")
        if args[0] == "findmnt":
            return Result(0, "ext4\n")
        if args == ["cat", "/proc/123/attr/current"]:
            return Result(0, "incus-dino_workspace_</var/lib/incus>//&:incus-dino_workspace_<var-lib-incus>:unconfined (enforce)\n")
        if args == ["cat", "/proc/123/uid_map"]:
            return Result(0, "0 1000000 65536\n")
        if "query" in args:
            method = args[args.index("--request") + 1] if "--request" in args else "GET"
            path = urlsplit(args[-1]).path
            if path == "/1.0":
                return Result(0, json.dumps({"environment": {"server_version": "6.0.7"}}))
            if path.endswith("/state"):
                return Result(0, json.dumps(self.state))
            if method == "GET":
                if path in self.resources:
                    return Result(0, json.dumps(self.resources[path]))
                parent, name = path.rsplit("/", 1)
                resource = next(item for item in self.resources[parent] if item["name"] == name)
                return Result(0, json.dumps(resource))
            if method == "POST":
                resource = json.loads(args[args.index("--data") + 1])
                resource.setdefault("description", "")
                resource.setdefault("used_by", [])
                if path == "/1.0/projects":
                    resource["config"].setdefault("features.storage.buckets", "true")
                if path == "/1.0/storage-pools":
                    resource["config"]["source"] = "/var/lib/incus/disks/dino.img"
                self.resources[path].append(resource)
            elif method == "PUT":
                parent, name = path.rsplit("/", 1)
                resource = next(item for item in self.resources[parent] if item["name"] == name)
                resource.update(json.loads(args[args.index("--data") + 1]))
            return Result(0)
        if "image" in args and "list" in args:
            images = []
            for architecture, alias in [("x86_64", "amd64"), ("aarch64", "arm64")]:
                for kind in ["container", "virtual-machine"]:
                    images.append({
                        "type": kind, "architecture": architecture,
                        "fingerprint": ("b" if kind == "container" else "c") * 64,
                        "properties": {"architecture": alias},
                        "aliases": [{"name": "ubuntu/24.04/" + alias}],
                    })
            return Result(0, json.dumps(images))
        if "image" in args and "info" in args:
            raise AssertionError("image info does not expose JSON on Incus 6")
        if "exec" in args:
            script = args[-1]
            if "dino-lock-update-" in script:
                return Result(0, '{"lock":"eyJ2ZXJzaW9uIjo3fQ=="}')
            if "ssh_host_ed25519_key.pub" in script:
                return Result(0, "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIFakeHostKey")
            if "sys.exit(guest.main())" in script:
                return Result(0, '{"changedFiles":0,"backup":null,"restartRequired":true,"message":"Applied; reopen shells and sessions"}')
            return Result(0, "[]")
        if "delete" in args:
            self.resources["/1.0/instances"] = []
        if "init" in args:
            name = args[args.index("init") + 2]
            self.resources["/1.0/instances"].append({
                "name": name, "type": "container", "config": {MARKER: OWNER}, "profiles": ["dino"], "devices": {},
            })
        return Result(0)

    def json(self, args):
        return json.loads(self.run(args).stdout)
