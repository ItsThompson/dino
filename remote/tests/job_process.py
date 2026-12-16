"""Real subprocess boundary for durable-job acceptance tests."""
import base64
import json
from functools import partial
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from common import DinoError
from durable_jobs import DurableJobs
from fixtures import rebuild_request, request
from operations_runner import OperationsRunner


def operation(payload, runner):
    root = Path(sys.argv[1])
    name = payload["operation"]
    if name == "status":
        return {"host": {"memoryTotalBytes": 1}, "workspace": {"name": payload["config"]["instance"], "status": "Running", "ready": True}}
    if name == "doctor":
        return {"workspace": {"name": payload["config"]["instance"]}, "checks": []}
    if name == "repos":
        return {"repositories": ["/home/dev/code/app"]}
    if name != "rebuild":
        return {"ready": True}
    (root / "worker.pid").write_text(str(os.getpid()))
    with (root / "executions").open("a") as stream:
        stream.write("start\n")
    for stage in ("installing-nix", "building-toolbox", "installing-pi-dependencies"):
        runner.stage(stage)
    runner.stage("building-toolbox")
    script = (
        "import os, time\n"
        "from pathlib import Path\n"
        "root = Path(" + repr(str(root)) + ")\n"
        "(root / 'child.pid').write_text(str(os.getpid()))\n"
        "deadline = time.monotonic() + 10\n"
        "while (root / 'hold').exists() and time.monotonic() < deadline:\n"
        "    time.sleep(0.01)\n"
        "(root / 'done').touch()\n"
        "print('private-output')\n"
    )
    if sys.argv[3] == "close-lock":
        script = "import os\nos.closerange(3, 1024)\n" + script
    runner.run([sys.executable, "-c", script], input_text="secret-input")
    if sys.argv[3] == "failure":
        raise DinoError("secret-credential")
    execution = len((root / "executions").read_text().splitlines())
    key = base64.b64encode(("key-" + str(execution)).encode()).decode()
    return {"ipv4": "10.1.2." + str(execution + 2), "hostKey": "ssh-ed25519 " + key}


payload = rebuild_request() if sys.argv[2] == "rebuild" else request(sys.argv[2])
if len(sys.argv) > 4:
    payload["config"]["target"] = sys.argv[4]
if payload["operation"] == "rebuild":
    payload["credentials"]["environment"] = {"TOKEN": "secret-input"}
try:
    jobs = DurableJobs(Path(sys.argv[1]) / "state", owner_uid=os.getuid(), poll_interval=0.02, heartbeat_interval=0.1, runner_factory=partial(OperationsRunner, Path(sys.argv[1])))
    result = jobs.execute(payload, operation)
    print(json.dumps({"ok": True, "result": result}), flush=True)
except DinoError as error:
    print(json.dumps({"ok": False, "error": str(error)}), flush=True)
