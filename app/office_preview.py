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
READ_AS = {".doc": ".docx", ".odt": ".docx", ".rtf": ".docx", ".xls": ".xlsx", ".ods": ".xlsx",
           ".ppt": ".pptx", ".odp": ".pptx", ".mobi": ".epub", ".azw3": ".epub", ".djvu": ".txt"}
OCR_LANGS = {".pdfa-ru": "rus", ".pdfa-en": "eng", ".pdfa-both": "rus+eng"}
# Keep existing PDF request indices stable for the preview client.
PAIRS = ([(ext, ".pdf") for ext in EXTENSIONS] +
         [(src, dst) for group in (EXTENSIONS[:4], EXTENSIONS[4:7] + (".csv",), EXTENSIONS[7:], BOOKS)
          for src in group for dst in group if src != dst] +
         [(".djvu", ".pdf"), (".7z", ".tar"), (".txt", ".pdf"), (".csv", ".pdf")] +
         [(src, dst) for src in BOOKS[:-1] for dst in (".docx", ".rtf", ".txt")] +
         [(src, dst) for src in (".docx", ".odt", ".rtf", ".txt", ".md", ".html") for dst in BOOKS[:-1]] +
         [(src, ".html") for src in EXTENSIONS] + [(".djvu", ".txt")] + [(".pdf", key) for key in OCR_LANGS] +
         [(".djvu", ".images.pdf")])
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


def _read_result(directory, suffix):
    with media_spool.open_regular(directory / ("source" + suffix)) as output:
        data = output.read(LIMIT + 1)
    if not 0 < len(data) <= LIMIT or (suffix == ".pdf" and not data.startswith(b"%PDF-")):
        raise PreviewError()
    return data


async def render(data, suffix, binary, target=".pdf"):
    with tempfile.TemporaryDirectory(prefix="office-") as temp:
        directory = Path(temp)
        input_path, profile = await asyncio.to_thread(_stage, directory, data, suffix)
        sandbox = str(Path(__file__).with_name("media_sandbox.py"))
        prefix = (sys.executable, sandbox, temp, "--document", "/usr/bin/prlimit", f"--fsize={LIMIT}", "--")
        dest = "source" + target
        if suffix == ".pdf" and target in OCR_LANGS:
            input_path = input_path.rename(directory / "input.pdf")
            commands = [("/usr/bin/ocrmypdf", "--jobs", "1", "--skip-text", "--rotate-pages", "--deskew",
                         "--output-type", "pdfa-2", "-l", OCR_LANGS[target], input_path.name, "source.pdf")]
            target = ".pdf"
        elif suffix in BOOKS or target in BOOKS[:-1]:
            if suffix == ".md":
                input_path = input_path.rename(directory / "source.txt")
            commands = [("/usr/bin/ebook-convert", input_path.name, dest)]
        elif suffix == ".7z":
            commands = [("/usr/bin/bsdtar", "-cf", dest, "--format=pax", "@" + input_path.name)]
        elif suffix == ".djvu" and target == ".txt":
            commands = [("/usr/bin/djvutxt", input_path.name, dest)]
        elif suffix == ".djvu" and target == ".images.pdf":
            commands = [("/usr/bin/ddjvu", "-format=pdf", input_path.name, dest)]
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
        if suffix == ".djvu" and target == ".txt" and (directory / dest).stat().st_size == 0:
            return b"\f"
        return await asyncio.to_thread(_read_result, directory, target)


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
