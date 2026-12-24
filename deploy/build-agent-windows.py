"""Автономная установка Studio Agent для текущего пользователя Windows."""
import argparse
import ctypes
import os
import re
import shutil
import struct
import subprocess
import tarfile
import tempfile
import zipfile
from ctypes import wintypes
from pathlib import Path

from agent_runtime import runtime, wheels

HERE = Path(__file__).resolve().parent
EXE = "Studio Agent.exe"


def wide(text):
    return (text + "\0").encode("utf-16le")


def block(name, value=b"", children=(), text=True):
    def align(data):
        return data + bytes(-len(data) % 4)

    data = align(bytes(6) + wide(name)) + value
    for child in children:
        data = align(data) + child
    return struct.pack("<HHH", len(data), len(value) // (2 if text else 1), text) + data[6:]


def version_info(version):
    major, minor, patch = map(int, version.split("."))
    ms, ls = major << 16 | minor, patch << 16
    fixed = struct.pack("<13I", 0xFEEF04BD, 0x10000, ms, ls, ms, ls, 63, 0, 0x40004, 1, 0, 0, 0)
    strings = {"FileDescription": "Studio Agent", "ProductName": "Studio Agent",
               "OriginalFilename": EXE, "FileVersion": version, "ProductVersion": version}
    table = block("040904B0", children=[block(key, wide(value)) for key, value in strings.items()])
    translation = block("Translation", struct.pack("<HH", 0x409, 1200), text=False)
    return block("VS_VERSION_INFO", fixed, [block("StringFileInfo", children=[table]),
                                          block("VarFileInfo", children=[translation])], text=False)


def resources(exe, version, icon):
    api = ctypes.WinDLL("kernel32", use_last_error=True)
    begin, put, end = api.BeginUpdateResourceW, api.UpdateResourceW, api.EndUpdateResourceW
    begin.argtypes = [wintypes.LPCWSTR, wintypes.BOOL]
    begin.restype = wintypes.HANDLE
    put.argtypes = [wintypes.HANDLE, ctypes.c_void_p, ctypes.c_void_p, wintypes.WORD, ctypes.c_char_p, wintypes.DWORD]
    end.argtypes = [wintypes.HANDLE, wintypes.BOOL]
    handle = begin(str(exe), False)
    if not handle:
        raise ctypes.WinError(ctypes.get_last_error())

    def write(kind, index, data):
        if not put(handle, kind, index, 0x409, data, len(data)):
            raise ctypes.WinError(ctypes.get_last_error())

    success = False
    try:
        group = icon[:6]
        for i in range(struct.unpack_from("<H", icon, 4)[0]):
            offset = 6 + 16 * i
            size, start = struct.unpack_from("<II", icon, offset + 8)
            write(3, i + 1, icon[start:start + size])
            group += icon[offset:offset + 12] + struct.pack("<H", i + 1)
        write(14, 1, group)
        write(16, 1, version_info(version))
        success = True
    finally:
        if not end(handle, not success):
            raise ctypes.WinError(ctypes.get_last_error())

    checksum = wintypes.DWORD()
    if ctypes.windll.imagehlp.MapFileAndCheckSumW(str(exe), ctypes.byref(wintypes.DWORD()), ctypes.byref(checksum)):
        raise ValueError("Не удалось вычислить контрольную сумму PE")
    with exe.open("r+b") as output:
        output.seek(0x3c)
        output.seek(struct.unpack("<I", output.read(4))[0] + 88)
        output.write(struct.pack("<I", checksum.value))


def payload(archive, launcher, work, cache, antigravity):
    source = work / "desktop"
    source.mkdir()
    with zipfile.ZipFile(archive) as bundle:
        for entry in bundle.namelist():
            name = entry.removeprefix("studio-agent/")
            if name in ("studio_agent.pyw", "requirements.txt", "constraints.txt", "README.md",
                        "studio_agent/studio-agent.ico", "studio_agent/_native/win32_x86_64/studio_core.pyd") or (
                    re.fullmatch(r"studio_agent/\w+\.py", name) and name != "studio_agent/reference.py"):
                target = source / name
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(bundle.read(entry))
    version = re.search(r'^VERSION = "(\d+\.\d+\.\d+)"', (source / "studio_agent/__init__.py").read_text(
        encoding="utf-8"), re.MULTILINE)[1]
    exe = source / EXE
    shutil.copyfile(launcher, exe)
    (source / "antigravity-cli").mkdir()
    shutil.copyfile(antigravity, source / "antigravity-cli/agy.exe")
    resources(exe, version, (source / "studio_agent/studio-agent.ico").read_bytes())
    # Интерпретатор имеет собственную стандартную библиотеку и не зависит от Python сборщика.
    python = source / ".venv/Scripts"
    with tarfile.open(runtime(cache, "win_amd64"), "r:gz") as tar:
        tar.extractall(work, filter="data")
    python.parent.mkdir()
    (work / "python").rename(python)
    packages = wheels(source, work, "win_amd64", cache)
    sdk, = packages.glob("claude_agent_sdk-*-py3-none-any.whl")
    env = dict(os.environ, PIP_CONFIG_FILE=os.devnull, PIP_NO_INDEX="1")
    subprocess.run([python / "python.exe", "-I", "-B", "-m", "pip", "--isolated", "install", "--no-compile",
                    "--no-index", "--only-binary=:all:", "--find-links", packages, "--no-warn-script-location",
                    sdk, "-r", "requirements.txt", "-c", "constraints.txt"], cwd=source, env=env, check=True, timeout=300)
    subprocess.run([python / "python.exe", "-E", "-s", "-B", "-c",
                    "import tkinter, ssl, studio_agent.app, claude_agent_sdk; from studio_agent.native import core; "
                    "from pathlib import Path; from studio_agent import antigravity_cli; "
                    "assert antigravity_cli.find(Path.cwd()) is not None, 'Antigravity CLI checksum mismatch'; "
                    f"assert core.VERSION == '{version}'; tkinter.Tcl()"], cwd=source, check=True, timeout=45)
    subprocess.run([exe, "--probe"], cwd=source, check=True, timeout=10)
    with zipfile.ZipFile(archive, "a", compression=zipfile.ZIP_DEFLATED) as bundle:
        if "studio-agent/" + EXE in bundle.namelist():
            raise ValueError("Архив уже содержит запускатель")
        bundle.write(exe, "studio-agent/" + EXE)
    return source, version


def installer(source, version, output, smoke=None):
    compiler = os.environ.get("STUDIO_ISCC") or shutil.which("ISCC.exe")
    if not compiler:
        compiler = next((str(path) for path in (
            Path(os.environ["ProgramFiles"]) / "Inno Setup 7/ISCC.exe",
            Path(os.environ["ProgramFiles(x86)"]) / "Inno Setup 6/ISCC.exe",
        ) if path.is_file()), None)
    if not compiler:
        raise FileNotFoundError("Нужен Inno Setup 6.7.4 или новее. Задайте STUDIO_ISCC.")
    suffix = ""
    extra = []
    if smoke:
        root, token = smoke
        suffix = ".Test." + token
        extra = ["/DSmokeRoot=" + str(root), "/DSmokeId=" + token]
    subprocess.run([compiler, "/Q", "/O" + str(output.parent), "/F" + output.stem, "/DVersion=" + version,
                    "/DSourceRoot=" + str(source), "/DAppSuffix=" + suffix, *extra, HERE / "agent-setup.iss"],
                   check=True, timeout=600)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("archive", "launcher", "output", "cache", "antigravity"):
        parser.add_argument("--" + name, type=Path, required=True)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(dir=args.output.parent) as tmp:
        folder, release = payload(args.archive, args.launcher, Path(tmp), args.cache, args.antigravity)
        installer(folder, release, args.output)
