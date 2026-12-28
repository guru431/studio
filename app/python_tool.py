"""Explicit file-dialog action. Only a preinstalled, rootless Podman image can execute user code."""
import asyncio
import os
import sys
import uuid

import documents
from studio_native import core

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
    if sys.platform != "linux" or os.geteuid() == 0:
        raise ValueError()
    return core.isolated_python_command(image, ident, timeout, RUNNER)


def decode(raw):
    return core.python_result(core.json_decode(raw), documents.clean_name)


async def run(files, opts):
    error = documents.DocumentError("Проверьте подтверждение, лимиты и настройку изолированного Python")
    if opts.get("confirmed") is not True or not files:
        raise error
    try:
        code, inputs = core.python_inputs(files, documents.clean_name)
    except ValueError:
        raise error from None
    timeout = opts.get("timeout", 60)
    ident = "studio-file-" + uuid.uuid4().hex
    try:
        argv = command(os.getenv("STUDIO_PYTHON_IMAGE", ""), ident, timeout)
        payload = core.json_bytes({"code": code.decode("utf-8-sig"), "files": inputs})
        proc = await asyncio.create_subprocess_exec(*argv, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
                                                     stderr=asyncio.subprocess.DEVNULL,
                                                     env=core.isolated_python_env(os.environ))
        try:
            async with asyncio.timeout(timeout+15):
                proc.stdin.write(payload)
                await proc.stdin.drain()
                proc.stdin.close()
                raw = core.BoundedBody(24 << 20)
                while chunk := await proc.stdout.read(65536):
                    if not raw.append(chunk):
                        raise ValueError()
                if await proc.wait():
                    raise ValueError()
                return decode(raw.take())
        finally:
            if proc.returncode is None:
                proc.kill()
                # Drain the bounded pipe even if the child exceeded the response limit.
                while await proc.stdout.read(65536):
                    pass
                await proc.wait()
    except (ValueError, OSError, TypeError, RecursionError):
        raise error from None
