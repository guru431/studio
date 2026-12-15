"""Convert Office documents to PDF in the network-isolated media worker."""
import asyncio
import os
from pathlib import Path
import shutil
import signal
import struct
import sys
import tempfile

import media_spool


EXTENSIONS = (".docx", ".doc", ".odt", ".rtf", ".xlsx", ".xls", ".ods", ".pptx", ".ppt", ".odp")
BOOKS = (".epub", ".fb2", ".mobi", ".azw3", ".pdf")
# Keep existing PDF request indices stable for the preview client.
PAIRS = ([(ext, ".pdf") for ext in EXTENSIONS] +
         [(src, dst) for group in (EXTENSIONS[:4], EXTENSIONS[4:7] + (".csv",), EXTENSIONS[7:], BOOKS)
          for src in group for dst in group if src != dst] +
         [(".djvu", ".pdf"), (".7z", ".tar"), (".txt", ".pdf"), (".csv", ".pdf")])
LIMIT = 16 << 20
TIMEOUT = 35
RESTART = 81  # LibreOffice's normal restart after initializing a fresh profile.
SIZE = struct.Struct("!I")
REQUEST = struct.Struct("!II")
SOCKET = "office-preview.sock"
PROFILE = """<?xml version="1.0" encoding="UTF-8"?>
<oor:items xmlns:oor="http://openoffice.org/2001/registry">
  <item oor:path="/org.openoffice.Office.Common/Security/Scripting">
    <prop oor:name="DisableMacrosExecution" oor:op="fuse"><value>true</value></prop>
    <prop oor:name="DisableActiveContent" oor:op="fuse"><value>true</value></prop>
    <prop oor:name="MacroSecurityLevel" oor:op="fuse"><value>3</value></prop>
    <prop oor:name="BlockUntrustedRefererLinks" oor:op="fuse"><value>true</value></prop>
  </item>
  <item oor:path="/org.openoffice.Office.Writer/Content/Update">
    <prop oor:name="Link" oor:op="fuse"><value>2</value></prop>
  </item>
  <item oor:path="/org.openoffice.Office.Calc/Content/Update">
    <prop oor:name="Link" oor:op="fuse"><value>1</value></prop>
  </item>
</oor:items>
"""


class PreviewError(Exception):
    pass


async def convert(data: bytes, suffix: str, target=".pdf") -> bytes:
    root = media_spool.root()
    if root is None or (suffix, target) not in PAIRS or not 0 < len(data) <= LIMIT:
        raise PreviewError()
    try:
        async with asyncio.timeout(TIMEOUT + 5):
            reader, writer = await asyncio.open_unix_connection(str(root / SOCKET))
            try:
                writer.write(REQUEST.pack(PAIRS.index((suffix, target)), len(data)))
                writer.write(data)
                await writer.drain()
                size, = SIZE.unpack(await reader.readexactly(SIZE.size))
                if not 0 < size <= LIMIT:
                    raise PreviewError()
                return await reader.readexactly(size)
            finally:
                writer.close()
    except (OSError, EOFError, NotImplementedError):
        raise PreviewError() from None


def _stage(directory, data, suffix):
    input_path = directory / ("source" + suffix)
    profile = directory / "profile"
    (profile / "user").mkdir(parents=True)
    (profile / "user" / "registrymodifications.xcu").write_text(PROFILE, encoding="utf-8")
    input_path.write_bytes(data)
    return input_path, profile


def _read_pdf(directory):
    with (directory / "source.pdf").open("rb") as output:
        pdf = output.read(LIMIT + 1)
    if len(pdf) > LIMIT or not pdf.startswith(b"%PDF-"):
        raise PreviewError()
    return pdf


async def render(data, suffix, binary, target=".pdf"):
    with tempfile.TemporaryDirectory(prefix="office-") as temp:
        directory = Path(temp)
        input_path, profile = await asyncio.to_thread(_stage, directory, data, suffix)
        sandbox = str(Path(__file__).with_name("media_sandbox.py"))
        prefix = (sys.executable, sandbox, temp, "--document", "/usr/bin/prlimit", f"--fsize={LIMIT}", "--")
        dest = "source" + target
        if suffix in BOOKS:
            commands = [("/usr/bin/ebook-convert", input_path.name, dest)]
        elif suffix == ".7z":
            commands = [("/usr/bin/bsdtar", "-cf", dest, "--format=pax", "@" + input_path.name)]
        elif suffix == ".djvu":
            commands = [("/usr/bin/ddjvu", "-format=tiff", "-quality=80", input_path.name, "scan.tif"),
                        ("/usr/bin/tesseract", "scan.tif", "source", "-l", "rus+eng", "pdf")]
        else:
            commands = [(binary, "-env:UserInstallation=" + profile.as_uri(), "--headless", "--norestore",
                         "--convert-to", target[1:], "--outdir", temp, str(input_path))]
        env = {"PATH": os.defpath, "HOME": temp, "TMPDIR": temp, "OSL_SOCKET_PATH": temp, "LANG": "C.UTF-8",
               "QT_QPA_PLATFORM": "offscreen", "CALIBRE_TEMP_DIR": temp}
        restarted = False
        while commands:
            command = prefix + commands[0]
            process = await asyncio.create_subprocess_exec(
                *command, env=env, cwd=temp, stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL, start_new_session=True)
            try:
                returncode = await process.wait()
            finally:
                if process.returncode is None:
                    try:
                        os.killpg(process.pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
                    await process.wait()
            if returncode == RESTART and not restarted:
                restarted = True
                continue
            if returncode != 0:
                raise PreviewError()
            commands.pop(0)
        if target != ".pdf":
            file = directory / dest
            if file.is_symlink() or not file.is_file() or not 0 < file.stat().st_size <= LIMIT:
                raise PreviewError()
            return await asyncio.to_thread(file.read_bytes)
        return await asyncio.to_thread(_read_pdf, directory)


async def start(root):
    launcher = shutil.which("soffice")
    if not launcher:
        return None
    # oosplash expects a writable /tmp or /var/tmp. The server binary can put its socket in the job directory.
    binary = Path(launcher).resolve().with_name("soffice.bin")
    if not os.access(binary, os.X_OK):
        return None
    path = root / SOCKET
    path.unlink(missing_ok=True)
    slots = asyncio.Semaphore(1)

    async def serve(reader, writer):
        try:
            async with asyncio.timeout(TIMEOUT):
                if slots.locked():
                    raise PreviewError()
                async with slots:
                    index, size = REQUEST.unpack(await reader.readexactly(REQUEST.size))
                    if index >= len(PAIRS) or not 0 < size <= LIMIT:
                        raise PreviewError()
                    data = await reader.readexactly(size)
                    suffix, target = PAIRS[index]
                    work = asyncio.create_task(render(data, suffix, binary, target))
                    disconnected = asyncio.create_task(reader.read(1))
                    try:
                        await asyncio.wait((work, disconnected), return_when=asyncio.FIRST_COMPLETED)
                        if disconnected.done():
                            return
                        pdf = work.result()
                    finally:
                        work.cancel()
                        disconnected.cancel()
                        await asyncio.gather(work, disconnected, return_exceptions=True)
                writer.write(SIZE.pack(len(pdf)))
                writer.write(pdf)
                await writer.drain()
        except (PreviewError, OSError, EOFError):
            writer.write(SIZE.pack(0))
        finally:
            writer.close()

    server = await asyncio.start_unix_server(serve, path)
    path.chmod(0o600)
    return server
