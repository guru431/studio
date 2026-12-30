"""Convert Office documents to PDF in the network-isolated media worker."""
import asyncio
import os
from pathlib import Path
import shutil
import signal
import sys
import tempfile

import media_spool
from studio_native import core


EXTENSIONS = (".docx", ".doc", ".odt", ".rtf", ".xlsx", ".xls", ".ods", ".pptx", ".ppt", ".odp")
BOOKS = (".epub", ".fb2", ".mobi", ".azw3", ".pdf")
READ_AS = {".doc": ".docx", ".odt": ".docx", ".rtf": ".docx", ".xls": ".xlsx", ".ods": ".xlsx",
           ".ppt": ".pptx", ".odp": ".pptx", ".mobi": ".epub", ".azw3": ".epub", ".djvu": ".txt"}
OCR_LANGS = {".pdfa-ru": "rus", ".pdfa-en": "eng", ".pdfa-both": "rus+eng"}
# Keep existing PDF request indices stable for the preview client.
PAIRS = core.office_pairs(EXTENSIONS, BOOKS, OCR_LANGS)
LIMIT = 16 << 20
TIMEOUT = 35
RESTART = 81  # LibreOffice's normal restart after initializing a fresh profile.
SIZE_BYTES = 4
REQUEST_BYTES = 8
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
    header = core.office_request(suffix, target, len(data), PAIRS, LIMIT)
    if root is None or header is None:
        raise PreviewError()
    try:
        async with asyncio.timeout(TIMEOUT + 5):
            reader, writer = await asyncio.open_unix_connection(str(root / SOCKET))
            try:
                writer.write(header)
                writer.write(data)
                await writer.drain()
                size = core.office_size(await reader.readexactly(SIZE_BYTES), LIMIT)
                if size is None:
                    raise PreviewError()
                return await reader.readexactly(size)
            finally:
                writer.close()
    except (OSError, EOFError, NotImplementedError):
        raise PreviewError() from None


async def render(data, suffix, binary, target=".pdf"):
    with tempfile.TemporaryDirectory(prefix="office-") as temp:
        directory = Path(temp)
        sandbox = str(Path(__file__).with_name("media_sandbox.py"))
        target, empty_djvu, steps, env = await asyncio.to_thread(
            core.office_preview_plan, directory, data, suffix, target, str(binary),
            (sys.executable, sandbox, LIMIT, RESTART), (BOOKS, OCR_LANGS, PROFILE, os.defpath))
        while command := steps.current():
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
            if not steps.complete(returncode):
                raise PreviewError()
        return await asyncio.to_thread(core.office_preview_result, directory, target, media_spool.open_regular,
                                       LIMIT, PreviewError, empty_djvu)


async def start(root):
    # oosplash expects a writable /tmp or /var/tmp. The server binary can put its socket in the job directory.
    converter = core.office_find_converter(root, SOCKET, shutil.which, os.access, os.X_OK)
    if converter is None:
        return None
    binary, path = converter
    slots = asyncio.Semaphore(1)

    async def serve(reader, writer):
        try:
            async with asyncio.timeout(TIMEOUT):
                if slots.locked():
                    raise PreviewError()
                async with slots:
                    header = core.office_header(await reader.readexactly(REQUEST_BYTES), len(PAIRS), LIMIT)
                    if header is None:
                        raise PreviewError()
                    index, size = header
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
                writer.write(len(pdf).to_bytes(SIZE_BYTES, "big"))
                writer.write(pdf)
                await writer.drain()
        except (PreviewError, OSError, EOFError):
            writer.write(bytes(SIZE_BYTES))
        finally:
            writer.close()

    server = await asyncio.start_unix_server(serve, path)
    path.chmod(0o600)
    return server
