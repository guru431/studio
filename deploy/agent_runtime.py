"""Автономные среды для установщиков Windows и Linux. В ZIP обновления не входят."""
import hashlib
import json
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


def wheels(source, work, platform, cache):
    dest = work / platform
    inputs = (source / "constraints.txt").read_bytes() + Path(__file__).read_bytes()
    fingerprint = hashlib.sha256(platform.encode() + inputs).hexdigest()
    folder = cache / "wheels" / fingerprint
    if folder.resolve() != folder:
        raise ValueError("Каталог кэша колёс выходит за пределы проекта")
    marker = folder / "manifest.json"
    try:
        packages = json.loads(marker.read_text(encoding="utf-8")) if not marker.is_symlink() else None
    except (OSError, ValueError):
        packages = None
    dest.mkdir()
    if isinstance(packages, dict) and packages and all(
            name.endswith(".whl") and Path(name).name == name and "/" not in name and "\\" not in name
            and (folder / name).is_file() and not (folder / name).is_symlink()
            and digest(folder / name) == expected for name, expected in packages.items()):
        for name in packages:
            shutil.copyfile(folder / name, dest / name)
        if all(digest(dest / name) == expected for name, expected in packages.items()):
            print(f"==> зависимости из кэша {platform}", flush=True)
            return dest
        for name in packages:
            (dest / name).unlink()
    _download_wheels(source, dest, platform)
    with tempfile.TemporaryDirectory(dir=cache) as work_dir:
        staged = Path(work_dir)
        files = list(dest.glob("*.whl"))
        for file in files:
            shutil.copyfile(file, staged / file.name)
        (staged / marker.name).write_text(json.dumps({file.name: digest(file) for file in files}), encoding="utf-8")
        folder.mkdir(parents=True, exist_ok=True)
        for name in [*(file.name for file in files), marker.name]:
            (staged / name).replace(folder / name)
    return dest


def _download_wheels(source, dest, platform):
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
