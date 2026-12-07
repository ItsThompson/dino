import re
import stat
from pathlib import Path

from common import DinoError

WSL_LIB = "/usr/lib/wsl/lib"
WSL_DRIVERS = "/usr/lib/wsl/drivers"
WSL_LIBRARIES = ("nvidia-smi", "libcuda.so.1", "libnvidia-ml.so.1", "libdxcore.so")
VENDOR_LIBRARIES = ("libnvidia-ml.so.1", "libnvidia-ml_loader.so", "libcuda.so.1.1", "libcuda_loader.so",
                    "libnvdxgdmal.so.1", "libnvidia-ptxjitcompiler.so.1", "nvcubins.bin", "nvidia-smi")


def _directory(path):
    if path.is_symlink() or not path.is_dir():
        raise DinoError("Missing or unsafe WSL driver directory: " + str(path))
    for parent in path.parents:
        if parent.is_symlink():
            raise DinoError("Unsafe WSL driver parent directory")


def _library(path, directory):
    try:
        resolved = path.resolve(strict=True)
        resolved.relative_to(directory.resolve(strict=True))
        if not resolved.is_file():
            raise ValueError()
    except (OSError, ValueError):
        raise DinoError("Missing or unsafe WSL library: " + path.name) from None


def gpu_policy(config):
    if config["gpu"] == "none":
        return {}, {}
    if config["gpu"] != "wsl-nvidia":
        raise DinoError("Unknown GPU capability")
    try:
        kernel = Path("/proc/sys/kernel/osrelease").read_text().lower()
        if "microsoft" not in kernel or "wsl2" not in kernel:
            raise DinoError("WSL NVIDIA capability requires WSL2")
        if not stat.S_ISCHR(Path("/dev/dxg").stat().st_mode) or Path("/dev/dxg").is_symlink():
            raise DinoError("WSL NVIDIA requires the /dev/dxg character device")
        libraries, root = Path(WSL_LIB), Path(WSL_DRIVERS)
        _directory(libraries)
        _directory(root)
        candidates = [path for path in root.iterdir() if path.name.startswith("nv_disp")]
        if any(path.is_symlink() for path in candidates):
            raise DinoError("Missing or unsafe WSL driver directory: symbolic link")
        drivers = [path for path in candidates if path.is_dir()]
        if len(drivers) != 1:
            raise DinoError("Expected exactly one NVIDIA WSL driver directory; check the Windows driver update")
        driver = drivers[0]
        if not re.fullmatch(r"nv_disp[a-z0-9]*\.inf_amd64_[a-f0-9]+", driver.name):
            raise DinoError("Unsafe NVIDIA WSL driver directory")
        _directory(driver)
        for name in WSL_LIBRARIES:
            _library(libraries / name, libraries)
        for name in VENDOR_LIBRARIES:
            _library(driver / name, driver)
    except OSError:
        raise DinoError("WSL NVIDIA interface or driver libraries unavailable") from None
    driver_source = WSL_DRIVERS + "/" + driver.name
    devices = {
        "wsl-dxg": {"type": "unix-char", "source": "/dev/dxg", "path": "/dev/dxg", "gid": "44", "mode": "0660"},
        "wsl-libraries": {"type": "disk", "source": WSL_LIB, "path": WSL_LIB, "readonly": "true"},
        "wsl-driver": {"type": "disk", "source": driver_source, "path": driver_source, "readonly": "true"},
    }
    restrictions = {
        "restricted.devices.unix-char": "allow", "restricted.devices.disk": "allow",
        "restricted.devices.disk.paths": WSL_LIB + "," + driver_source,
    }
    return devices, restrictions
