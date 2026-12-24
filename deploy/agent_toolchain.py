"""Локальная переносимая среда сборки комплекта на Windows."""
import hashlib
import json
import os
import runpy
import shutil
import subprocess
import tempfile
import zipfile
from pathlib import Path


RUST = "1.100.1-x86_64-pc-windows-gnu"
TARGETS = ("x86_64-unknown-linux-gnu", "aarch64-unknown-linux-gnu", "x86_64-apple-darwin", "aarch64-apple-darwin")
LLVM = "llvm-mingw-20261215-ucrt-x86_64"
ZIG = "zig-x86_64-windows-0.14.1"
ZIG_MIRROR = "https://pkg.hexops.org/zig/" + ZIG + ".zip"
DOWNLOADS = {
    "rustup-init.exe": ("https://static.rust-lang.org/rustup/archive/1.29.4/x86_64-pc-windows-gnu/rustup-init.exe",
                        "3363f8d4543cb7fc4fccd01acfd3cab48d17d6c2243e4fd8e8cc82db71ad5def"),
    ZIG + ".zip": ("https://ziglang.org/download/0.14.1/" + ZIG + ".zip",
                   "554f5378228923ffd558eac35e21af020c73789d87afeabf4bfd16f2e6feed2c"),
    "zigbuild.zip": ("https://github.com/rust-cross/cargo-zigbuild/releases/download/v0.25.0/"
                     "cargo-zigbuild-x86_64-pc-windows-msvc.zip",
                     "14fbe2081cef92567c09922cbcd7f6c16a72fa65677c1848f88333bf81b0575c"),
    LLVM + ".zip": ("https://github.com/mstorsjo/llvm-mingw/releases/download/20261215/" + LLVM + ".zip",
                    "3a8a99a53ba23f48e8f9c41214e3170a97aeb1b0b7d9dd2eb4e2c514669a2797"),
    "innosetup.exe": ("https://github.com/jrsoftware/issrc/releases/download/is-6_7_4/innosetup-6.7.4.exe",
                      "a549929319f9120716677c685535ca4671e4b937b5fdc87e2585f32d8eb30e8c"),
}


def _digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def _verified(path, checksum):
    return path.is_file() and not path.is_symlink() and _digest(path) == checksum


def download(cache, name):
    url, checksum = DOWNLOADS[name]
    target = cache / name
    if not _verified(target, checksum):
        with tempfile.TemporaryDirectory(dir=cache) as work:
            pending = Path(work) / name
            command = ["curl.exe", "--fail", "--silent", "--show-error", "--location", "--proto", "=https",
                       "--proto-redir", "=https", "--output", pending]
            if name == ZIG + ".zip":
                # Community mirror is faster on the release workstation. Both sources use the official SHA-256.
                try:
                    subprocess.run([*command, "--max-time", "480", ZIG_MIRROR], check=True, timeout=500)
                except (subprocess.CalledProcessError, subprocess.TimeoutExpired):
                    subprocess.run([*command, "--max-time", "720", url], check=True, timeout=740)
            else:
                subprocess.run([*command, "--max-time", "480", url], check=True, timeout=500)
            if not _verified(pending, checksum):
                raise ValueError(f"Контрольная сумма инструмента сборки не совпала: {name}")
            pending.replace(target)
    return target


def _installed(directory, checksum, required):
    marker = directory / "studio-tool.json"
    try:
        installed = json.loads(marker.read_text(encoding="utf-8")) if not marker.is_symlink() else None
    except (OSError, ValueError):
        installed = None
    return (isinstance(installed, dict) and installed.get("archive") == checksum
            and all(_verified(directory / file, installed.get(file)) for file in required))


def unpack(cache, name, directory, required, members=None):
    if directory.resolve() != directory:
        raise ValueError(f"Недопустимый путь инструмента сборки: {directory.name}")
    marker = directory / "studio-tool.json"
    checksum = DOWNLOADS[name][1]
    if _installed(directory, checksum, required):
        return
    with tempfile.TemporaryDirectory(dir=cache) as work:
        extracted = Path(work) / "tool"
        with zipfile.ZipFile(download(cache, name)) as source:
            source.extractall(extracted, [entry for entry in source.namelist() if members(entry)] if members else None)
        values = {file: _digest(extracted / file) for file in required}
        (extracted / marker.name).write_text(json.dumps({"archive": checksum, **values}), encoding="utf-8")
        previous = Path(work) / "previous"
        if directory.exists():
            directory.rename(previous)
        try:
            extracted.rename(directory)
        except OSError:
            if _installed(directory, checksum, required):
                return
            if previous.exists():
                previous.rename(directory)
            raise


def environment(repo):
    env = dict(os.environ)
    cache = repo / ".cache" / "studio-agent-toolchain"
    if cache.resolve() != cache:
        raise ValueError("Каталог инструментов сборки выходит за пределы проекта")
    cache.mkdir(parents=True, exist_ok=True)
    env["PIP_CACHE_DIR"] = str(cache / "pip")
    compiler = env.get("STUDIO_ISCC") or shutil.which("ISCC.exe")
    if os.name != "nt" or (compiler and all(shutil.which(name) for name in ("cargo", "zig", "cargo-zigbuild"))):
        return env

    zig, zigbuild, llvm, inno = (cache / name for name in ("zig", "zigbuild", "llvm", "inno-6.7.4"))
    env.update(CARGO_HOME=str(cache / "cargo"), RUSTUP_HOME=str(cache / "rust"), RUSTUP_TOOLCHAIN=RUST,
               CARGO_ZIGBUILD_CACHE_DIR=str(cache / "zigbuild-cache"), ZIG_GLOBAL_CACHE_DIR=str(cache / "zig-cache"),
               ZIG_LOCAL_CACHE_DIR=str(cache / "zig-local"), PYO3_MINGW_DLLTOOL="llvm-dlltool.exe",
               CARGO_TARGET_X86_64_PC_WINDOWS_GNU_RUSTFLAGS="-C dlltool=llvm-dlltool.exe")
    rustup = cache / "cargo/bin/rustup.exe"
    if not rustup.is_file():
        subprocess.run([download(cache, "rustup-init.exe"), "-y", "--no-modify-path", "--default-toolchain", "none"],
                       env={**env, "RUSTUP_INIT_SKIP_PATH_CHECK": "yes"}, check=True, timeout=120)
    rust = cache / "rust/toolchains" / RUST
    if not (rust / "bin/rustc.exe").is_file() or any(
            not (rust / "lib/rustlib" / target / "lib").is_dir() for target in TARGETS):
        subprocess.run([rustup, "toolchain", "install", RUST, "--profile", "minimal", "--no-self-update",
                        *(arg for target in TARGETS for arg in ("--target", target))],
                       env=env, check=True, timeout=900)
    unpack(cache, ZIG + ".zip", zig, (ZIG + "/zig.exe",))
    unpack(cache, "zigbuild.zip", zigbuild, ("cargo-zigbuild.exe",))
    llvm_bin = llvm / LLVM / "bin"
    # Остальные GCC-совместимые утилиты архива не должны перехватывать линковку Rust.
    prefix = LLVM + "/bin/"
    unpack(cache, LLVM + ".zip", llvm, (prefix + "llvm-dlltool.exe", prefix + "libLLVM-23.dll"),
           lambda name: name.startswith(prefix) and name.endswith((".dll", "/llvm-dlltool.exe")))
    compiler = inno / "ISCC.exe"
    if not compiler.is_file():
        subprocess.run([download(cache, "innosetup.exe"), "/PORTABLE=1", "/VERYSILENT", "/SUPPRESSMSGBOXES",
                        "/NORESTART", "/SP-", "/MERGETASKS=!fileassoc,!desktopicon", f"/DIR={inno}"],
                       env=env, check=True, timeout=180, creationflags=subprocess.CREATE_NO_WINDOW)
    if not compiler.is_file():
        raise FileNotFoundError("Не установлен ISCC.exe")
    env["STUDIO_ISCC"] = str(compiler)
    env["PATH"] = os.pathsep.join(map(str, (rustup.parent, zig / ZIG, zigbuild, llvm_bin, env.get("PATH", ""))))
    return env


if __name__ == "__main__":
    repo = Path(__file__).resolve().parents[1]
    cache = repo / ".cache" / "studio-agent-bundle"
    if cache.resolve() != cache or (cache / "lock").is_symlink():
        raise ValueError("Недопустимый путь кэша комплекта")
    cache.mkdir(parents=True, exist_ok=True)
    lease = runpy.run_path(str(Path(__file__).with_name("build-agent-bundle.py")))["lease"]
    with lease(cache / "lock"):
        environment(repo)
