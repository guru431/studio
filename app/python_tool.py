"""Explicit file-dialog action. Only a preinstalled, rootless Podman image can execute user code."""
import asyncio
import base64
import json
import os
import re
import sys
import uuid

import documents

# The container receives input through stdin. No host paths or environment are passed to it.
RUNNER = r"""
import base64, json, os, pathlib, subprocess, sys
p = pathlib.Path
job = json.load(sys.stdin)
p("input").mkdir()
p("output").mkdir()
for name, data in job["files"]:
    (p("input") / name).write_bytes(base64.b64decode(data))
p("main.py").write_text(job["code"], encoding="utf-8")
with open("stdout", "wb") as out, open("stderr", "wb") as err:
    result = subprocess.run([sys.executable, "-I", "-B", "main.py"], stdin=subprocess.DEVNULL, stdout=out, stderr=err)
def log(name):
    with open(name, "rb") as f:
        return f.read(65536).decode("utf-8", "replace")
files = []
size = 0
for path in p("output").iterdir():
    if path.is_file() and not path.is_symlink():
        size += path.stat().st_size
        if size > 16 << 20 or len(files) >= 50:
            sys.exit(2)
        files.append([path.name, base64.b64encode(path.read_bytes()).decode()])
print(json.dumps([result.returncode, log("stdout"), log("stderr"), files]))
"""


def command(image, ident, timeout):
    if (sys.platform != "linux" or os.geteuid() == 0 or not re.fullmatch(r"sha256:[0-9a-f]{64}", image)
            or type(timeout) is not int or not 10 <= timeout <= 600):
        raise ValueError()
    return ["/usr/bin/podman", "run", "--rm", "-i", "--name", ident, "--pull=never", "--network=none",
            "--read-only", "--cap-drop=ALL", "--security-opt=no-new-privileges", "--user=65534:65534",
            "--memory=384m", "--memory-swap=384m", "--cpus=1", "--pids-limit=24", "--timeout", str(timeout),
            "--ulimit=fsize=33554432:33554432", "--tmpfs=/work:rw,noexec,nosuid,nodev,size=64m,mode=1777",
            "--workdir=/work", "--entrypoint=python3", image, "-I", "-B", "-c", RUNNER]


def decode(raw):
    status, stdout, stderr, outputs = json.loads(raw)
    if type(status) is not int or not isinstance(stdout, str) or not isinstance(stderr, str) or len(outputs) > 50:
        raise ValueError()
    result = []
    for name, value in outputs:
        if not name or name != documents.clean_name(name) or "/" in name or "\\" in name:
            raise ValueError()
        result.append((name, base64.b64decode(value, validate=True)))
    return result, f"exit {status}\nstdout\n{stdout[:65536]}\nstderr\n{stderr[:65536]}"


async def run(files, opts):
    error = documents.DocumentError("Проверьте подтверждение, лимиты и настройку изолированного Python")
    if opts.get("confirmed") is not True or not files:
        raise error
    name, code = files[-1]
    if name != "main.py" or not 1 <= len(code) <= 256 << 10:
        raise error
    inputs = []
    for name, raw in files[:-1]:
        if not name or name in (".", "..") or "/" in name or "\\" in name or name != documents.clean_name(name):
            raise error
        inputs.append([name, base64.b64encode(raw).decode()])
    if len({n for n, _ in inputs}) != len(inputs):
        raise error
    timeout = opts.get("timeout", 60)
    ident = "studio-file-" + uuid.uuid4().hex
    try:
        argv = command(os.getenv("STUDIO_PYTHON_IMAGE", ""), ident, timeout)
        payload = json.dumps({"code": code.decode("utf-8-sig"), "files": inputs}).encode()
        proc = await asyncio.create_subprocess_exec(*argv, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
                                                     stderr=asyncio.subprocess.DEVNULL,
                                                     env={k: os.environ[k] for k in ("PATH", "HOME", "XDG_RUNTIME_DIR")
                                                          if k in os.environ})
        try:
            async with asyncio.timeout(timeout+15):
                proc.stdin.write(payload)
                await proc.stdin.drain()
                proc.stdin.close()
                raw = bytearray()
                while chunk := await proc.stdout.read(65536):
                    raw.extend(chunk)
                    if len(raw) > 24 << 20:
                        raise ValueError()
                if await proc.wait():
                    raise ValueError()
                return decode(raw)
        finally:
            if proc.returncode is None:
                proc.kill()
                # Drain the bounded pipe even if the child exceeded the response limit.
                while await proc.stdout.read(65536):
                    pass
                await proc.wait()
    except (ValueError, OSError, TypeError, RecursionError):
        raise error from None
