"""Build the bridge bundle once and reuse the verified artifacts across Studio deployments."""
import contextlib
import hashlib
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import zipfile
from pathlib import Path


ANTIGRAVITY_ARTIFACT = "studio-agent-agy.exe"
ARTIFACTS = ("studio-agent.zip", "studio-agent-setup.exe", "studio-agent-setup.pkg", "studio-agent-setup.sh",
             ANTIGRAVITY_ARTIFACT)
BUILD_FILES = ("build-agent-windows.py", "agent-setup.iss", "agent_runtime.py",
               "build-agent-macos.py", "build-agent-linux.py", "macos-runtime.json")
SIGNING = ("STUDIO_MACOS_SIGNING_IDENTITY", "STUDIO_MACOS_CAPTURE_PROFILE", "STUDIO_MACOS_INSTALLER_IDENTITY")
BUILD_TIMEOUT = 3800


def git(repo, *args):
    return ["git", "-C", str(repo), "-c", "core.autocrlf=false", *args]


def git_file(repo, revision, path, destination):
    with destination.open("wb") as output:
        subprocess.run(git(repo, "show", f"{revision}:{path}"), stdout=output, check=True, timeout=30)


def cache_key(repo, revision, component_digest):
    paths = ("agent/rust", "deploy/build-agent-bundle.py", "deploy/agent_toolchain.py",
             *(f"deploy/{name}" for name in BUILD_FILES))
    objects = subprocess.check_output(git(repo, "rev-parse", *(f"{revision}:{path}" for path in paths)), timeout=30)
    # git archive применяет export-ignore. Времена ZIP меняются с коммитом, даже когда его содержимое то же.
    archive = subprocess.check_output(git(repo, "archive", "--format=zip", f"{revision}:agent"), timeout=60)
    with zipfile.ZipFile(io.BytesIO(archive)) as source:
        members = sorted((item.filename, item.external_attr, hashlib.sha256(source.read(item)).hexdigest())
                         for item in source.infolist() if not item.is_dir())
    return hashlib.sha256(objects + component_digest.encode("ascii") + json.dumps(members).encode()).hexdigest()


def antigravity_binary(repo, revision):
    path = repo / "agent/antigravity-cli/agy.exe"
    if not path.is_file() or path.resolve() != path:
        raise ValueError("Для сборки Windows нужен локальный agent/antigravity-cli/agy.exe")
    # Тот же закреплённый файл, который проверяет мост из собираемого коммита.
    source = subprocess.check_output(
        git(repo, "show", f"{revision}:agent/studio_agent/antigravity_cli.py"), timeout=30)
    sizes = re.findall(rb'^SIZE = ([1-9][0-9]*)\r?$', source, re.MULTILINE)
    checksums = re.findall(rb'^SHA256 = "([0-9a-f]{64})"\r?$', source, re.MULTILINE)
    if len(sizes) != 1 or len(checksums) != 1:
        raise ValueError("В ревизии моста не закреплены размер и SHA-256 Antigravity CLI")
    expected = checksums[0].decode("ascii")
    if path.stat().st_size != int(sizes[0]) or digest(path) != expected:
        raise ValueError("Локальный agy.exe не совпадает с Antigravity CLI из ревизии моста")
    return path, expected


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def hashes(directory):
    if any(not (directory / name).is_file() or (directory / name).is_symlink() for name in ARTIFACTS):
        return None
    return {name: digest(directory / name) for name in ARTIFACTS}


@contextlib.contextmanager
def lease(path):
    # The OS drops the lock when the caller exits, including on an interrupted build.
    with path.open("a+b") as held:
        if held.tell() == 0:
            held.write(b"\0")
        held.flush()
        held.seek(0)
        limit = time.monotonic() + BUILD_TIMEOUT
        while True:
            try:
                if os.name == "nt":
                    import msvcrt
                    msvcrt.locking(held.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(held.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except (PermissionError, BlockingIOError) as error:
                if time.monotonic() >= limit:
                    raise TimeoutError("Studio bridge bundle cache is busy") from error
                time.sleep(1)
        yield


def build(repo, revision, work, component, expected):
    archive, windows, macos, linux, agy = (work / name for name in ARTIFACTS)
    shutil.copyfile(component, agy)
    if digest(agy) != expected:
        raise ValueError("Контрольная сумма Antigravity CLI изменилась при подготовке сборки")
    with archive.open("wb") as output:
        subprocess.run(git(repo, "archive", "--format=zip", "--prefix=studio-agent/", f"{revision}:agent"),
                       stdout=output, check=True, timeout=60)
    for name in BUILD_FILES:
        git_file(repo, revision, f"deploy/{name}", work / name)
    cache = repo / ".cache" / "studio-agent-runtime"
    target = repo / ".cache" / "studio-agent-rust"
    if target.resolve() != target:
        raise ValueError("Invalid Studio Agent Rust cache path")
    target.mkdir(parents=True, exist_ok=True)
    print("==> сборка ядра Rust для Windows, Linux и macOS", flush=True)
    with tempfile.TemporaryFile() as source:
        subprocess.run(git(repo, "archive", "--format=zip", f"{revision}:agent/rust"), stdout=source,
                       check=True, timeout=60)
        with zipfile.ZipFile(source) as files:
            files.extractall(work / "rust")
    from agent_toolchain import environment
    env = environment(repo)
    subprocess.run([sys.executable, work / "rust/build.py", "--archive", archive, "--target-dir", target,
                    "--source-prefix", repo], env=env, check=True, timeout=BUILD_TIMEOUT)
    print("==> сборка автономного установщика Linux", flush=True)
    subprocess.run([sys.executable, work / "build-agent-linux.py", "--archive", archive, "--output", linux,
                    "--cache", cache], env=env, check=True, timeout=BUILD_TIMEOUT)
    print("==> сборка автономного установщика macOS", flush=True)
    launcher = work / "studio-agent-macos"
    subprocess.run([sys.executable, work / "build-agent-macos.py", "--archive", archive, "--output", macos,
                    "--lock", work / "macos-runtime.json", "--launcher-output", launcher], check=True, timeout=BUILD_TIMEOUT)
    with zipfile.ZipFile(archive, "a") as bundle:
        name = "studio-agent/macos/studio-agent"
        if name in bundle.namelist():
            raise ValueError("Bridge source already contains a compiled launcher")
        bundle.write(launcher, name)
        if os.environ.get("STUDIO_MACOS_SIGNING_IDENTITY"):
            bundle.writestr("studio-agent/macos/signed-package.json",
                            json.dumps({"sha256": digest(macos), "size": macos.stat().st_size}))
    print("==> сборка автономного установщика Windows", flush=True)
    subprocess.run([sys.executable, work / "build-agent-windows.py", "--archive", archive, "--output", windows,
                    "--launcher", target / "release/studio-agent.exe", "--cache", cache, "--antigravity", agy],
                   env=env, check=True, timeout=BUILD_TIMEOUT)
    if archive.stat().st_size > 16 * 1024 * 1024:
        raise ValueError("Архив не помещается в предел обновления моста")


def prepare(repo, revision, work):
    component, expected = antigravity_binary(repo, revision)
    cache = repo / ".cache" / "studio-agent-bundle"
    if cache.resolve() != cache or (cache / "lock").is_symlink():
        raise ValueError("Invalid Studio bridge bundle cache path")
    cache.mkdir(parents=True, exist_ok=True)
    with lease(cache / "lock"):
        # Подписанным выпускам нужна новая проверка сертификата. Они делят кэш Rust с остальными.
        if any(os.environ.get(name) for name in SIGNING):
            build(repo, revision, work, component, expected)
            return
        key = cache_key(repo, revision, expected)
        marker = cache / "manifest.json"
        try:
            record = json.loads(marker.read_text(encoding="utf-8")) if not marker.is_symlink() else None
        except (OSError, ValueError):
            record = None
        if isinstance(record, dict) and record.get("key") == key:
            cached = hashes(cache)
            if cached and cached[ANTIGRAVITY_ARTIFACT] == expected and cached == record.get("sha256"):
                for file in ARTIFACTS:
                    shutil.copyfile(cache / file, work / file)
                if digest(work / ANTIGRAVITY_ARTIFACT) != expected:
                    raise ValueError("Контрольная сумма Antigravity CLI изменилась при копировании из кэша")
                print("==> общий комплект моста из кэша", flush=True)
                return

        build(repo, revision, work, component, expected)
        with tempfile.TemporaryDirectory(dir=cache) as directory:
            staged = Path(directory)
            for file in ARTIFACTS:
                shutil.copyfile(work / file, staged / file)
            (staged / marker.name).write_text(json.dumps({"key": key, "sha256": hashes(staged)}), encoding="utf-8")
            for file in (*ARTIFACTS, marker.name):
                (staged / file).replace(cache / file)


if __name__ == "__main__":
    repo, revision, work = sys.argv[1:]
    prepare(Path(repo).resolve(strict=True), revision, Path(work).resolve(strict=True))
