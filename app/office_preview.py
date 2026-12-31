"""Convert Office documents to PDF in the network-isolated media worker."""
import asyncio
import os
from pathlib import Path
import shutil
import sys
import tempfile

import media_spool
from studio_native import core, execute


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
            return await execute(core.office_send_worker(str(root / SOCKET), header, data))
    except (OSError, EOFError, NotImplementedError):
        raise PreviewError() from None


async def render(data, suffix, binary, target=".pdf"):
    with tempfile.TemporaryDirectory(prefix="office-") as temp:
        sandbox = str(Path(__file__).with_name("media_sandbox.py"))
        return await execute(core.office_render_job(temp, Path(temp), data, suffix, target, str(binary), sandbox))


async def _serve(binary, slots, reader, writer):
    await execute(core.office_serve_client(binary, slots, reader, writer))


async def start(root):
    # oosplash expects a writable /tmp or /var/tmp. The server binary can put its socket in the job directory.
    return await execute(core.worker_open_listener(root, False, _serve))
