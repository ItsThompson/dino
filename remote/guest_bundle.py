import importlib.util
import json

from common import DinoError

GUEST_MODULES = (
    "common", "upload_validation", "resolved_config", "validation", "guest_scripts", "guest_fs", "guest_manifest",
    "runtime_assets", "guest_docker", "command_capture", "rebuild_progress",
    "guest_transaction", "guest_runtime", "guest_dependencies", "guest_toolbox", "guest_shims", "guest_apply", "guest",
)


def guest_source():
    sources = {name: importlib.util.find_spec(name).loader.get_source(name) for name in GUEST_MODULES}
    return "sources = " + repr(sources) + '''
import importlib.abc, importlib.util, sys
class Bundle(importlib.abc.MetaPathFinder, importlib.abc.Loader):
    def find_spec(self, fullname, path=None, target=None):
        if fullname in sources:
            return importlib.util.spec_from_loader(fullname, self)
    def create_module(self, spec):
        return None
    def exec_module(self, module):
        module.__file__ = module.__name__ + ".py"
        exec(compile(sources[module.__name__], module.__file__, "exec"), module.__dict__)
sys.meta_path.insert(0, Bundle())
import guest
sys.exit(guest.main())
'''


def apply_guest(incus, name, request):
    result = incus.guest(name, guest_source(), request, guest_progress=True)
    try:
        response = json.loads(result.stdout)
        if not isinstance(response, dict):
            raise ValueError()
        if "error" in response:
            if not isinstance(response["error"], str):
                raise ValueError()
            raise DinoError(response["error"])
        if type(response.get("changedFiles")) is not int or type(response.get("restartRequired")) is not bool:
            raise ValueError()
        return response
    except (TypeError, ValueError):
        raise DinoError("Invalid guest apply response; inspect workspace state") from None
