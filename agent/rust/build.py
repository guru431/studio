"""Сборка ядра из исходников. Локально — один модуль, для комплекта — все платформы."""
import argparse
import os
import platform
import shutil
import subprocess
import sys
import tomllib
import zipfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
VERSION = tomllib.loads((HERE / "Cargo.toml").read_text(encoding="utf-8"))["package"]["version"]
TARGETS = {
    "linux_x86_64": "x86_64-unknown-linux-gnu.2.28",
    "linux_aarch64": "aarch64-unknown-linux-gnu.2.28",
    "darwin_x86_64": "x86_64-apple-darwin",
    "darwin_aarch64": "aarch64-apple-darwin",
}
WINDOWS = "win32_x86_64"
DARWIN_FLAGS = ["-Clink-arg=-undefined", "-Clink-arg=dynamic_lookup",
                "-Clink-arg=-Wl,-install_name,@rpath/studio_core.so"]


def compile_core(output, families, source_prefix=HERE):
    env = dict(os.environ, PYO3_BUILD_EXTENSION_MODULE="1", PYO3_PYTHON=sys.executable)
    # Диагностика Rust иначе сохраняет пути к рабочей копии и кэшу Cargo в строках паники.
    cargo_home = Path(env.get("CARGO_HOME", Path.home() / ".cargo")).resolve()
    # У каталога выпуска меняется имя. Постоянный префикс даёт зависимостям те же флаги между сборками.
    common = [f"--remap-path-prefix={cargo_home}=cargo", f"--remap-path-prefix={source_prefix}=studio"]
    flags = (env["CARGO_ENCODED_RUSTFLAGS"].split("\x1f") if env.get("CARGO_ENCODED_RUSTFLAGS")
             else env.get("RUSTFLAGS", "").split())
    windows = env.get("CARGO_TARGET_X86_64_PC_WINDOWS_GNU_RUSTFLAGS", "").split() if sys.platform == "win32" else []
    native = DARWIN_FLAGS if sys.platform == "darwin" else []
    env["CARGO_ENCODED_RUSTFLAGS"] = "\x1f".join([*(flags or windows), *common, *native])
    options = ["--manifest-path", HERE / "Cargo.toml", "--target-dir", output, "--release", "--locked"]
    if not families:
        subprocess.run(["cargo", "build", "--lib", *options], cwd=HERE, env=env, check=True, timeout=600)
        return
    if "windows" in families:
        if sys.platform != "win32" or platform.machine().lower() not in ("amd64", "x86_64"):
            raise ValueError("Для сборки EXE нужна Windows x64")
        subprocess.run(["cargo", "build", *options], cwd=HERE, env=env, check=True, timeout=600)
    env.update(PYO3_CROSS_PYTHON_VERSION="3.11", MACOSX_DEPLOYMENT_TARGET="13.0")
    for family in ("linux", "darwin"):
        if family not in families:
            continue
        targets = [arg for key, triple in TARGETS.items() if key.startswith(family) for arg in ("--target", triple)]
        extra = DARWIN_FLAGS if family == "darwin" else []
        env["CARGO_ENCODED_RUSTFLAGS"] = "\x1f".join([*flags, *common, *extra])
        subprocess.run(["cargo", "zigbuild", "--lib", *options, *targets], cwd=HERE, env=env, check=True, timeout=900)


def binary(folder, family):
    return folder / "release" / {"win32": "studio_core.dll", "darwin": "libstudio_core.dylib",
                                 "linux": "libstudio_core.so"}[family]


def build(archive, output, families, source_prefix=HERE):
    compile_core(output, families, source_prefix)
    if not archive:
        machine = {"amd64": "x86_64", "arm64": "aarch64"}.get(platform.machine().lower(), platform.machine().lower())
        dest = HERE.parent / "studio_agent/_native" / (sys.platform + "_" + machine)
        dest.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(binary(output, sys.platform), dest / ("studio_core.pyd" if sys.platform == "win32" else "studio_core.so"))
        return
    prefix = "studio-agent/studio_agent/"
    with zipfile.ZipFile(archive, "a", compression=zipfile.ZIP_DEFLATED) as bundle:
        if f'VERSION = "{VERSION}"' not in bundle.read(prefix + "__init__.py").decode().splitlines():
            raise ValueError("Версия ядра расходится с версией моста")
        if any(name.startswith(prefix + "_native/") for name in bundle.namelist()):
            raise ValueError("Архив уже содержит ядро")
        if "windows" in families:
            bundle.write(binary(output, "win32"), prefix + "_native/" + WINDOWS + "/studio_core.pyd")
        for key, target in TARGETS.items():
            family = key.split("_")[0]
            if family in families:
                bundle.write(binary(output / target.split(".")[0], family), prefix + "_native/" + key + "/studio_core.so")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--archive", type=Path)
    parser.add_argument("--target-dir", type=Path, default=HERE / "target")
    parser.add_argument("--source-prefix", type=Path, default=HERE)
    parser.add_argument("--platform", choices=("windows", "linux", "darwin"), action="append")
    args = parser.parse_args()
    build(args.archive, args.target_dir.resolve(),
          (args.platform or ["windows", "linux", "darwin"]) if args.archive else [], args.source_prefix.resolve())
