"""Owner-only Markdown/PDF downloads; PDF uses the shared md2pdf CLI, without network images.

The chat archive (`POST /api/chats/{chat_id}/archive` → token, `GET /api/chats/archive/{token}`) is one ZIP: chat.md
(the same `markdown`), `files/` — attachment sources, dialog media and MCP result files (through
`mcp_sections.relay`), the unavailable ones listed in missing.txt. Trash (`deleted`) stays out. A chat where a
protected MCP source was used (`chats.protected_used`) is never exported: Markdown, PDF, selection and archive — 409
`protected` (`chat.unprotected`). The log gets ids and numbers only, never file names or paths."""
import contextlib
import html
from html.parser import HTMLParser
import logging
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time
import signal
from contextvars import ContextVar
from types import SimpleNamespace
from typing import Literal

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import Response, StreamingResponse
import markdown_parser
from pydantic import BaseModel, Field, model_validator

import chat
import chat_shares
import clock
from chat_export_selection import CSS, TAGS, selection_html
import claude_code
import exports
from exports import server_word, word
from studio_native import core, execute, stream
import lock_policy
import state
import takeout

log = logging.getLogger("studio")
router = APIRouter()
RUNNING: set[int] = set()
PDF_SECONDS = 45
PDF_MAX_BYTES = 32 * 1024 * 1024
OFFLINE_BROWSER = Path(__file__).resolve().parent.parent / "deploy" / "chromium-offline.sh"


class ExportIn(BaseModel):
    format: Literal["md", "pdf"]
    title: str = Field(default="Чат", max_length=200)
    selection: str | None = Field(default=None, min_length=1, max_length=1_000_000)
    lang: exports.Lang = "ru"              # слова Studio в файле (exports.word); переписка и имена — как есть

    @model_validator(mode="after")
    def selection_format(self):
        return core.dialog_export_selection(self)


def _parts(snapshot: dict, lang: str) -> list[tuple[str, str]]:
    """The whole conversation as ("md", Markdown) and ("plain", text shown as is) parts: without tokens, project
    metadata or private attachment URLs. Studio's own words in `lang` (exports.word), the conversation as is."""
    return core.export_parts(snapshot, lang, exports.ENGLISH, server_word)


def markdown(snapshot: dict, lang: exports.Lang = "ru") -> str:
    """The whole conversation as the .md file."""
    return core.chat_markdown(_parts(snapshot, lang))


def _render(markdown_text: str) -> str:
    parser = markdown_parser.parser(html=False).enable("table").enable("strikethrough")
    # Images in model Markdown must never read local files or contact an external host.
    parser.renderer.rules["image"] = lambda tokens, idx, options, env: html.escape(tokens[idx].content)
    return core.chat_print_html(parser.render(markdown_text))


def _safe_html(markdown_text: str) -> str:
    return _html_block(_render(markdown_text))


def file_pdf_html(text: str, *, markdown: bool) -> str:
    """Print an editor buffer without chat headings. Only Markdown files interpret markup."""
    return core.print_file(text, CSS, markdown, _render)


def pdf_html(snapshot: dict, lang: exports.Lang = "ru") -> str:
    """The whole conversation for md2pdf: model text as Markdown, a user's message line by line and never as
    Markdown — the same pre-wrap block as in a selected fragment (`chat-export-plain`)."""
    return core.print_chat(_parts(snapshot, lang), CSS, _render)


_html_block = core.html_block


MD2PDF = markdown_parser.parser(html=True, typographer=False).enable("table").enable("strikethrough")
LANDSCAPE = "@page { size: A4 landscape } table { width: 100%; overflow-wrap: anywhere }"
PRINTED_ATTRS = {"href", "title", "alt", "class", "align", "start", "value", "colspan", "rowspan", "style"}
PRINTED_STYLES = {"white-space:pre-wrap;overflow-wrap:anywhere", "text-align:left", "text-align:center",
                  "text-align:right"}


class _Printed(HTMLParser):
    """Only the tags and attributes Studio's two sanitizers write; none of them loads a resource."""

    def handle_starttag(self, tag, attrs):
        core.chat_print_tag(tag, attrs, TAGS, PRINTED_ATTRS, PRINTED_STYLES)

    def handle_data(self, data):
        if self.cdata_elem == "style" and data not in (CSS, LANDSCAPE):
            raise ValueError("pdf")


def _printable(document: str) -> None:
    """Refuse chat.md unless md2pdf's second pass (raw HTML on) keeps it as the one block Studio wrote."""
    if not core.dialog_printable(MD2PDF.parse(document), document):
        raise ValueError("pdf")
    checker = _Printed(convert_charrefs=True)
    checker.feed(document)
    checker.close()


def converter() -> Path:
    configured = os.environ.get("STUDIO_MD2PDF")
    if configured:
        return Path(configured)
    deployed = Path(__file__).resolve().parent.parent / "deploy" / "md2pdf.py"
    return deployed if deployed.is_file() else Path.home() / ".claude" / "bin" / "md2pdf.py"


def clean_tmp() -> None:
    """Only export work directories, before audio.clean_tmp handles the remaining flat files."""
    for path in state.CFG.tmp_dir.glob("chat-export-*"):
        if path.is_dir() and not path.is_symlink():
            shutil.rmtree(path, ignore_errors=True)


# A browser process can outlive md2pdf for a moment and hold its profile lockfile (Windows: WinError 32);
# measured up to ~2 s when an elevated Chromium relaunches itself de-elevated. The work directory is retried
# for a bounded time; what is still locked stays for clean_tmp at the next start and never fails the export.
CLEANUP_PAUSES = (0.1, 0.2, 0.4, 0.8, 1.5)
PAUSE = time.sleep


def _remove(root: Path) -> None:
    core.dialog_pdf_cleanup(root, CLEANUP_PAUSES, shutil.rmtree, PAUSE)


_CANCEL_PDF = ContextVar("cancel_pdf", default=None)


def _run_converter(argv, *, timeout, **options):
    cancel = _CANCEL_PDF.get()
    with subprocess.Popen(argv, start_new_session=os.name == "posix", **options) as process:
        if not core.dialog_pdf_wait(process, timeout, cancel, time.monotonic):
            with contextlib.suppress(ProcessLookupError):
                if os.name == "posix":
                    os.killpg(process.pid, signal.SIGKILL)
                else:
                    process.kill()
            raise subprocess.TimeoutExpired(argv, timeout)
        return subprocess.CompletedProcess(argv, process.returncode)


def render_pdf(text: str, *, selection: bool = False) -> bytes:
    """`text` — the owner's selected HTML fragment (`selection`) or the whole chat already built by `pdf_html`."""
    browser = OFFLINE_BROWSER if sys.platform.startswith("linux") else None
    return core.dialog_render_pdf(text, selection, converter(), state.CFG.tmp_dir, browser, (PDF_SECONDS, PDF_MAX_BYTES))


def _stem(title: str, lang: str) -> str:
    return core.export_stem(title) or word("Чат", lang)


@contextlib.asynccontextmanager
async def pdf_slot(uid: int):
    core.dialog_pdf_reserve(RUNNING, uid, HTTPException)
    try:
        yield
    finally:
        RUNNING.discard(uid)


async def render_pdf_async(text: str, *, selection: bool = False) -> bytes:
    return await execute(core.chat_render_pdf(text, selection))


async def _file(snapshot: dict, body: ExportIn, request: Request, section: str, check):
    return await execute(core.chat_export_file(snapshot, body, request, section, check))


@contextlib.contextmanager
def _export_size():
    """The snapshot's size limit is the share's; an export says so in its own words."""
    try:
        yield
    except HTTPException as exc:
        if detail := core.dialog_export_error(exc.detail):
            raise HTTPException(413, detail) from None
        raise


@router.post("/api/chats/{chat_id}/export")
async def export_chat(chat_id: str, body: ExportIn, request: Request):
    async def check():                  # и после сборки PDF: защищённый источник мог сработать за это время
        chat.unprotected(chat._chat_row(request.state.user.id, chat_id))

    return await execute(core.chat_export_prepare(chat_id, None, body, request, check))


@router.post("/api/code/agents/{aid}/projects/{pid}/chats/{session_id}/export")
async def export_agent_chat(aid: int, pid: str, session_id: str, body: ExportIn, request: Request):
    async def check():
        claude_code.own_agent(request, aid)
        chat_shares.unreadable(await claude_code.ask(request, aid, "history", project=pid, chat=session_id,
                                                     before=None, limit=1))

    return await execute(core.chat_export_prepare(session_id, (aid, pid), body, request, check))


# ---- chat archive: one ZIP with chat.md and the files ---------------------------------------------------------

ARCHIVE_MAX = 512 * 1024 * 1024
#: token lifetime and per-user count — as the history export (takeout); one ZIP at a time with it (takeout.RUNNING)
ARCHIVE_TTL_SEC = takeout.EXPORT_TTL_SEC
#: token → (user_id, chat_id, lang, created)
ARCHIVES: dict[str, tuple[int, str, str, float]] = {}
ARCHIVE_BIG = {"code": "export_size", "message": "чат с файлами больше 512 МиБ — скачайте Markdown или PDF"}
_NO_RANGE = SimpleNamespace(headers={})             # the archive always takes a result file whole


class ArchiveIn(BaseModel):
    lang: exports.Lang = "ru"


def _plan(uid: int, chat_id: str, lang: str) -> tuple[str, bytes, list, list]:
    """(title, chat.md, files on the share [(name, rel_path or None, size, created)], MCP result files
    [(name, sid, stamp, aid, mime)]): 404 for a foreign or trashed chat, 413 above ARCHIVE_MAX of known bytes."""
    return core.chat_archive_prepare(uid, chat_id, lang)


async def _result(uid: int, sid, stamp, aid, mime, room: int, live):
    """An MCP result file spooled to a local temporary file — (file, crc, size) — with the checks of
    `mcp_files.result_file` (server open to the account and on, address and key unchanged); unavailable, gone on
    the server or larger than `room` — None."""
    return await execute(core.chat_archive_result(uid, (sid, stamp, aid, mime), room, live))


def _archive(uid: int, chat_id: str, text: bytes, local: list, results: list, mark: object, digest: str):
    def live() -> bool:        # the session closed or a protected source was used meanwhile — stop (the ZIP stays cut)
        return lock_policy.stream_live(digest, uid, {"chat"}, chat_id=chat_id)

    return stream(core.chat_archive_stream(uid, chat_id, text, local, results, mark, live))


@router.post("/api/chats/{chat_id}/archive")
async def create_archive(chat_id: str, body: ArchiveIn, request: Request):
    return await execute(core.chat_archive_issue(chat_id, body.lang, request.state.user.id))


@router.get("/api/chats/archive/{token}")
async def get_archive(token: str, request: Request):
    return await execute(core.chat_archive_open(token, request))
