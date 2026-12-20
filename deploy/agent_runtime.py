"""Автономные среды для установщиков Windows и Linux. В ZIP обновления не входят."""
import hashlib
import shutil
import subprocess
import sys
import tempfile
import urllib.request
from pathlib import Path

RELEASE = "20261110"
VERSION = "3.13.18"
RUNTIMES = {
    "win_amd64": ("x86_64-pc-windows-msvc", "2e0fed09d48989f64c9305da9ff2d37a41c0d13ab2aa6283405b2b620dfbf805"),
    "linux_x86_64": ("x86_64-unknown-linux-gnu", "f2d2199eb25880e07863b391cf7124e7ffa1338b0d65600dfcec117c4223a7fb"),
    "linux_aarch64": ("aarch64-unknown-linux-gnu", "55c00325f7c1fddf325dfc621aabdfbbac4dc54adda224af88ec411dc12db239"),
}


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def runtime(cache, platform):
    triple, expected = RUNTIMES[platform]
    name = f"cpython-{VERSION}+{RELEASE}-{triple}-install_only_stripped.tar.gz"
    cache.mkdir(parents=True, exist_ok=True)
    target = cache / name
    if target.is_file() and not target.is_symlink() and digest(target) == expected:
        return target
    url = f"https://github.com/astral-sh/python-build-standalone/releases/download/{RELEASE}/{name}"
    with tempfile.TemporaryDirectory(dir=cache) as tmp:
        pending = Path(tmp) / name
        with urllib.request.urlopen(url, timeout=120) as source, pending.open("xb") as out:
            shutil.copyfileobj(source, out)
        if digest(pending) != expected:
            raise ValueError("Неверная SHA-256 среды " + platform)
        pending.replace(target)
    return target


def wheels(source, work, platform):
    """Загружаем замыкание закреплённых версий под целевую ОС, без пакетов сборщика."""
    from pip._vendor.packaging.markers import default_environment
    from pip._vendor.packaging.requirements import Requirement

    os_name, arch = platform.split("_", 1)
    target = {"win": "win32", "linux": "linux", "macosx": "darwin"}[os_name]
    environment = dict(default_environment(), sys_platform=target, platform_machine=arch,
                       platform_system={"win": "Windows", "linux": "Linux", "macosx": "Darwin"}[os_name],
                       python_version="3.13", python_full_version=VERSION)
    specs = []
    for line in (source / "constraints.txt").read_text(encoding="utf-8").splitlines():
        if not line or line.startswith("#"):
            continue
        req = Requirement(line)
        if req.marker and not req.marker.evaluate(environment):
            continue
        if (req.name == "pywin32" and os_name != "win" or req.name.startswith("pyobjc") and os_name != "macosx"
                or req.name == "pystray" and os_name == "linux"):
            continue
        req.marker = None
        specs.append(str(req))
    platforms = [platform]
    if os_name == "linux":
        platforms = [f"manylinux_2_{minor}_{arch}" for minor in range(28, 16, -1)] + [f"manylinux2014_{arch}"]
    if os_name == "macosx":
        platforms = [f"macosx_13_0_{arch}"]
    dest = work / platform
    dest.mkdir()
    sdk = next(spec for spec in specs if spec.startswith("claude-agent-sdk=="))
    specs.remove(sdk)
    pip = [sys.executable, "-m", "pip", "--disable-pip-version-check"]
    subprocess.run([*pip, "wheel", "--no-deps", "--no-binary=claude-agent-sdk", "--wheel-dir", dest, sdk],
                   check=True, timeout=300)
    if len(list(dest.glob("claude_agent_sdk-*-py3-none-any.whl"))) != 1:
        raise ValueError("Требуется переносимое колесо Claude Agent SDK")
    subprocess.run([*pip, "download", "--no-deps", "--only-binary=:all:", "--implementation", "cp",
                    "--python-version", "3.13", "--abi", "cp313",
                    *(arg for item in platforms for arg in ("--platform", item)),
                    "--dest", dest, *specs], check=True, timeout=600)
    return dest
