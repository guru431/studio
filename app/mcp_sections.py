"""Run MCP tools directly from the corresponding Studio sections.

Section tools closed to the account by access groups (access.py) are neither listed nor run. Service calls Studio
makes itself (`artifact_upload`, `job_status`, `job_result`) only need access to the server: tool rules never block
uploading a source or collecting the result of a permitted tool.
"""

import asyncio
from contextlib import AsyncExitStack, asynccontextmanager
import re
from types import SimpleNamespace
import uuid
from urllib.parse import unquote

from cryptography.fernet import InvalidToken
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import Response, StreamingResponse
import httpx
from pydantic import BaseModel, Field, ValidationError

import access
import auth
import cleaner_route
import clock
from connections import CONTEXT_FIELDS
import forms
import images
import mcp_client as mcp
import mcp_sources
import protected_policy
import media
import operations
import security
import speech
import speeches
import state
from studio_native import core, execute, stream
import upstream
from chat_sampling import SamplingParams

router = APIRouter(prefix="/api/mcp-tools")
TOOLS, FILE_FIELDS, VIDEO_TOOLS, PHOTO_EDIT_TOOLS, PHOTO_SOURCE_TOOLS = core.mcp_section_definitions()
UPLOAD_MAX = 12 << 20
ARTIFACT_UPLOAD_CHUNK = 1 << 20
ARTIFACT_PREPARE_UPLOAD = "artifact_prepare_upload"
PARAMS_MAX = 128 << 10
MODEL_CHOICES_MAX = 256
MODEL_ID_MAX = 128
RESULT_MAX = 4 << 20  # MCP-сервисы дублируют structuredContent в текстовом блоке.
DOWNLOAD_MAX = 512 << 20
DISCOVERY_TIMEOUT = 8
CHAT_PATHS = ("/v1/chat/completions", "/v1/messages")
CHAT_IMAGE_URL_MAX = 12 << 20
CHAT_IMAGE_TOTAL_MAX = 28 << 20
CHAT_MAX_OUTPUT = 32768
CHAT_MAX_MESSAGES = 100
TICKET_AGE = 3 * 60 * 60
ARTIFACT_ID = re.compile(r"art_[0-9a-f]{32}")
ACTIVE = {"queued", "running", "waiting_gpu"}
GALLERY_ACTIVE = ACTIVE | {"saving"}
INLINE_MIME, TICKET_MIME = core.mcp_result_mimes(media.EXT, media.DOCX)
SRT_MAX = 2 << 20                # файл .srt итога «Расшифровки», который Studio читает сама для вида расшифровки
SRT_MIME = "application/x-subrip"
# A queued Studio part has no upstream job ID yet. Only the watcher uses this sentinel.
SPEECH_QUEUE = "studio:speech-queue"
SPEECH_PARTS_MAX = 256
TRANSCRIBE_PART_MAX = 45 * 60  # 32 kbit/s fits the inline file budget even without chunked upload.


def section_tools(section: str) -> set[str]:
    return core.mcp_section_names(section, TOOLS, mcp.refused)


def clean_text(value, limit=60_000):
    return core.mcp_clean_text(value, limit)


def supported(section, tools, *, uid=None, sid=None, item=None):
    """Section tools of one server; with `sid` — only those the account may call (`access.tool_allowed`). With the
    server row `item` and the admin flag "web only through Cleaner" (`cleaner_route.web_only`) — no web tools (the
    "internet" mark with the admin policy, `mcp_sources.effective`): sections have no path through Cleaner."""
    options = TOOLS[section], FILE_FIELDS.get(section, {}), PHOTO_EDIT_TOOLS
    checks = cleaner_route.web_only, mcp_sources.policy, access.tool_allowed, mcp_sources.effective
    yield from core.mcp_catalog_offers(section, tools, (uid, sid, item), options, TRANSCRIBE_PART_MAX, checks)


def model_catalog(payload):
    """Models from the OpenAI-style listing returned by an MCP catalog tool, by valid ID."""
    return core.model_catalog(payload, MODEL_ID_MAX, MODEL_CHOICES_MAX)


def model_selection(sid, section):
    return core.mcp_model_selection(state.DB, sid, section)


def restrict_tools(tools, chosen):
    return core.restrict_tools(tools, chosen, MODEL_ID_MAX, MODEL_CHOICES_MAX)


def selected_model_argument(tool, args):
    try:
        core.select_model(tool, args)
    except ValueError as exc:
        raise mcp.refused(str(exc), "invalid", 422) from None


async def service_declarations(session):
    async with asyncio.timeout(DISCOVERY_TIMEOUT):
        await session.initialize()
        return (await call(session, "services_list", {}, timeout=DISCOVERY_TIMEOUT)).get("structuredContent")


async def section_models(section, session, tools, listed, uid):
    """Some MCP servers expose model choices in services_list instead of the tool schema."""
    await execute(core.mcp_complete_models(section, session, tools, listed, uid))


def require_chat_policy():
    if cleaner_route.forced():
        raise mcp.refused("Ответы через MCP недоступны при обязательном Cleaner", "cleaner_forced")


async def chat_models(session, uid, *, managing=False, load_services=None):
    """Return the eligible models and their llm_ask tool from the same catalog."""
    return await execute(core.mcp_list_chat_models(session, uid, managing, load_services))


async def _chat_offer(session, uid, managing):
    async with asyncio.timeout(DISCOVERY_TIMEOUT):
        found = await mcp_sources.catalog(session, DISCOVERY_TIMEOUT)
        offer = core.mcp_chat_offer(uid, session.sid, found.tools, managing, (access.tool_allowed, mcp.row, supported))
        if offer is None:
            return None
        await session.initialize()
        result = await call(session, "models_list", {}, timeout=DISCOVERY_TIMEOUT)
    return found, offer, result


async def chat_model_window(uid, sid, model):
    return await execute(core.mcp_lookup_window(uid, sid, model))


def chat_sampling(tool):
    """Per-chat overrides are sent only for numeric fields declared by this llm_ask tool."""
    return core.chat_sampling(tool, list(SamplingParams.model_fields))


def chat_message_limit(tool):
    """Respect narrower provider schemas, including during automatic history compaction."""
    return core.chat_message_limit(tool, CHAT_MAX_MESSAGES)


def chat_text_layout(tool):
    """Limits for a user string and for an equivalent array of text parts, as advertised by llm_ask."""
    return core.chat_text_layout(tool, CHAT_MAX_MESSAGES)


def fit_chat_text(messages, layout):
    """Preserve text and roles; use multipart only when a user string exceeds its declared field limit."""
    fitted = core.fit_chat_text(messages, layout)
    if fitted is None:
        raise mcp.refused("Текст сообщения превышает предел схемы модели MCP", "too_large", 413)
    return fitted


chat_controls = core.chat_controls


async def chat_source(uid, sid):
    """Resolve chat controls from the current, access-filtered tool schema."""
    return await execute(core.mcp_lookup_source(uid, sid))


# The llm_ask content schema must explicitly accept OpenAI text and image parts.
chat_attachments = core.chat_attachments


async def check_chat_model(uid, sid, model, *, attachments=False):
    return await execute(core.mcp_require_model(uid, sid, model, attachments))


async def _finish_job(session, job):
    return await execute(core.mcp_wait_job(session, job))


async def _cancel_chat(session, job, target):
    # Only the accepted job on the original connector may be cancelled.
    try:
        async with asyncio.timeout(DISCOVERY_TIMEOUT):
            lookup = job.cancel_catalog(session, target)
            if lookup is not None and (cancel := job.cancel(session, (await lookup).tools)) is not None:
                await cancel
    except (HTTPException, TimeoutError):
        pass


async def ask_chat(uid, sid, model, messages, *, target, tool, options, continuing=False, accepted=None):
    require_chat_policy()
    item = mcp.row(uid, sid)
    query = core.mcp_chat_request(sid, item, target, model, messages, tool, (options, continuing))
    return await execute(core.mcp_run_chat(mcp.Session(item, uid=uid), uid, sid, item, target, query, accepted))


@router.get("/{section}")
async def catalog(section: str, request: Request, internal_only: bool = False):
    section_tools(section)
    uid = request.state.user.id
    rows = core.mcp_catalog_sources(mcp.servers(uid, enabled_only=True), internal_only, cleaner_route)

    return await execute(core.mcp_catalog_sections(uid, rows, section))


@router.get("/servers/{sid}/models")
async def model_settings(sid: int, request: Request, shared: bool = False):
    item = core.mcp_model_settings_row(request, sid, shared, auth.require_admin, mcp.row)
    uid = request.state.user.id
    session = mcp.Session(item, uid=uid, disabled_ok=True)
    return await execute(core.mcp_survey_models(session, uid, sid))


class ModelSelectionIn(BaseModel):
    models: list[str] | None = Field(max_length=MODEL_CHOICES_MAX)


@router.put("/servers/{sid}/models/{section}", status_code=204)
async def update_model_settings(sid: int, section: str, body: ModelSelectionIn, request: Request, shared: bool = False):
    section_tools(section)
    core.mcp_model_settings_row(request, sid, shared, auth.require_admin, mcp.row)
    if not core.mcp_choose_models(state.DB, sid, section, body.models, MODEL_ID_MAX):
        raise mcp.refused("Неверный ID модели", "invalid", 422)


class FileIn(BaseModel):
    data: str | None = None
    media_id: str | None = Field(default=None, pattern=forms.MEDIA_ID_RE.pattern, max_length=32)
    mime_type: str = Field(default="", max_length=100)
    name: str = Field(default="", max_length=255)


class RunIn(BaseModel):
    tool: str = Field(max_length=128)
    arguments: dict = Field(default_factory=dict, max_length=128)
    files: dict[str, FileIn] = Field(default_factory=dict, max_length=2)
    voice_id: str | None = Field(default=None, pattern=forms.MEDIA_ID_RE.pattern, max_length=32)
    record: bool = False
    photo_job_id: str | None = Field(default=None, pattern=forms.MEDIA_ID_RE.pattern, max_length=32)
    origin: speeches.Origin | None = None


class MediaSource(BaseModel):
    server_id: int = Field(gt=0)
    tool: str = Field(max_length=128)
    arguments: dict = Field(default_factory=dict, max_length=32)
    voice_id: str | None = Field(default=None, pattern=forms.MEDIA_ID_RE.pattern)


def media_source_header(request):
    return core.mcp_media_header(request.headers.get("x-studio-mcp"), PARAMS_MAX, unquote,
                                 MediaSource.model_validate_json, ValidationError, mcp.refused)


def media_source_item(uid, section, source, *, tool=None, args=None):
    checks = section_tools, access.tool_allowed, mcp_sources.stamp, mcp.has_url
    return core.mcp_media_target(uid, section, source, mcp, checks, (tool, args, selected_model_argument))


def pin_media_source(uid, section, selection: MediaSource):
    source = selection.model_dump(exclude_none=True)
    item = media_source_item(uid, section, source)
    pinned = core.mcp_pin_source(source, item, mcp_sources.stamp, PARAMS_MAX)
    if pinned is None:
        raise mcp.refused("Неверные параметры инструмента MCP", "invalid", 422)
    return pinned


def public_media_source(raw):
    if not raw:
        return None
    return core.media_source(raw, protected_policy.source(raw))


def require_media_share(row):
    if protected_policy.source(row["mcp_source"]):
        raise mcp.refused("Защищённый источник MCP", "protected")


def require_repeat_target(uid, table, record_id, target, *media_ids):
    """Повтор защищённого источника допустим, только если результат сохранит защиту."""
    if not core.mcp_repeat_target(uid, table, record_id, target, media_ids, protected_policy, mcp.row):
        raise mcp.refused("Защищённый источник MCP", "protected")


def ticket(session: mcp.Session, section: str, kind: str, *payload) -> str:
    return core.mcp_create_ticket(session, section, kind, payload, (security.encrypt, security.digest), clock.NOW)


def redeem(request, section, encoded, kind):
    codecs = security.decrypt, security.digest, InvalidToken
    return core.mcp_redeem_ticket(request, section, encoded, kind, (clock.NOW, TICKET_AGE), codecs, mcp)


async def call(session, name, args, *, timeout=mcp.TIMEOUT, section_tool=False, allow=None):
    def check_section_tool():
        core.mcp_section_invocation(session, name, args, section_tool, allow, access.tool_allowed, mcp)

    result = await session.rpc("tools/call", {"name": name, "arguments": args}, max_bytes=RESULT_MAX, timeout=timeout,
                               on_call=check_section_tool if section_tool or allow is not None else None)
    if error := core.mcp_tool_error(name, result):
        raise mcp.refused(*error)
    return result


def blocks(result):
    content = result.get("content")
    return (item for item in content if isinstance(item, dict)) if isinstance(content, list) else ()


def first_text(result, limit=60_000):
    return core.mcp_first_text(result, limit)


def result_text(data, *, limit=60_000):
    return core.mcp_result_text(data, limit)


def artifacts(data):
    """Файлы итога `(id, mime, имя)` с путём скачивания по контракту; прочие записи `artifacts` пропускаются."""
    yield from core.mcp_artifacts(data)


def present(session, section, result):
    text, files, downloads = core.present_files(result, section == "jobs", INLINE_MIME, TICKET_MIME)
    return core.mcp_present_files(text, files, downloads, section,
                                  lambda aid, mime, plain: ticket(session, section, "file", aid, mime, plain))


async def _srt_file(session, data) -> str:
    """Текст первого файла .srt итога (не больше SRT_MAX); нет, недоступен или больше — пусто."""
    return await execute(core.mcp_read_subtitle(session, data))


async def _get_subtitle(session, route, headers):
    async with upstream.stream(SimpleNamespace(id=session.sid), "GET", endpoint(session, route),
                               keyless=True, headers=headers, timeout=mcp.TIMEOUT) as response:
        if response.status_code == 200:
            return await execute(core.read_limited(response.aiter_bytes(), SRT_MAX))


async def turns(session, result, text) -> list[dict]:
    """Расшифровка MCP по собеседникам для вида «Расшифровки»: сегменты итога с `speaker` (метки — «Собеседник N» по
    первому появлению), SRT или строки с метками в тексте, файл .srt итога. Не по собеседникам — пусто."""
    data = result.get("structuredContent")
    found = core.mcp_transcript_turns(data, text)
    return found if found is not None else core.mcp_srt_turns(await _srt_file(session, data))


async def shown(session, section, result):
    """Итог инструмента для страницы (`present`); у «Расшифровки» — ещё реплики по собеседникам (`turns`)."""
    out = present(session, section, result)
    if section == "transcribe" and (found := await turns(session, result, out["text"])):
        out["turns"] = found
    return out


@asynccontextmanager
async def media_tool(uid, section, source):
    item = media_source_item(uid, section, source)
    session = mcp.Session(item, uid=uid)
    try:
        yield await execute(core.mcp_resolve_media(session, section, source, item, uid))
    finally:
        await session.close()


asr_model_options = core.asr_options


def media_arguments(section, tool, values, supplied):
    try:
        return core.media_arguments(section, tool, values, supplied, (LIMIT_MAX, ENUM_MAX, ENUM_TEXT))
    except ValueError as exc:
        raise mcp.refused(str(exc), "invalid", 422) from None


async def run_media(uid, section, source, session, tool, listed, data, mime, name, values=None):
    args = media_arguments(section, tool, source["arguments"] | (values or {}), {"artifact_id"})
    media_source_item(uid, section, source, args=args)
    await session.ensure()
    args["artifact_id"] = (await upload_artifact(session, data, mime, name if accepts_name(listed) else None,
                                                transfer=artifact_transfer(listed)))["id"]
    return await media_result(uid, section, source, session, tool, listed, args)


async def media_result(uid, section, source, session, tool, listed, args):
    return await execute(core.mcp_media_operation(uid, section, source, session, tool, listed, args))


async def _timed_job(session, job):
    async with asyncio.timeout(speech.ASR_TIMEOUT_SEC):
        return await _finish_job(session, job)


async def transcript_segments(session, result):
    return await execute(core.mcp_read_segments(session, result, RESULT_MAX))


def transcript_files(session, result):
    """Keep provider-generated protocols and subtitles beside the Studio transcript."""
    return stream(core.mcp_store_transcript(session, result, TICKET_MIME, SRT_MIME))


async def speech_audio(session, result):
    return await execute(core.mcp_download_audio(session, result))


def artifact_transfer(tools):
    return core.mcp_entry(tools, "name", ARTIFACT_PREPARE_UPLOAD, False)


async def upload_artifact(session, data, mime, name=None, *, transfer=None, allow_transfer=None, allow_upload=None):
    """Файл на сервер MCP (`artifact_upload`) → `{id, path}`; `path` — путь файла на сервере, если сервер его
    сообщил (иначе пусто), `name` — имя файла для сервера (файлы чата)."""
    checks = transfer, allow_transfer, allow_upload
    return await execute(core.mcp_send_artifact(session, data, mime, name, checks))


def uploaded_artifact(reply):
    if item := core.uploaded_artifact(reply):
        return item
    raise mcp.refused("MCP не вернул идентификатор файла")


def accepts_name(tools, tool_name="artifact_upload") -> bool:
    """Схема `artifact_upload` сервера принимает `name` — как у файлов чата (`mcp_files.sync`): имя файла уходит только
    такому серверу. По нему сервер называет итоги («Совещание — протокол.docx»), а не по номеру загрузки."""
    return core.mcp_accepts_name(tools, tool_name)


async def prepare_upload(session, kind, file, *, named=False, original_size=False):
    return await execute(core.mcp_prepare_media(session, kind, file, named, original_size))


async def upload(session, kind, file, *, named=False, original_size=False, transfer=None):
    data, mime, name = await prepare_upload(session, kind, file, named=named, original_size=original_size)
    return (await upload_artifact(session, data, mime, name, transfer=transfer))["id"]


async def prepare_photo_mask(uid, file, image, item):
    return await execute(core.mcp_prepare_mask(uid, file, image, item))


async def voice_arguments(session, section, tool, voice_id, files, args, *, transfer=None):
    return await execute(core.mcp_reference_voice(session, section, tool, voice_id, files, args, transfer))


LIMIT_MAX = 10**6
ENUM_MAX = 64
ENUM_TEXT = 80


def field_limits(prop) -> dict | None:
    """Пределы поля схемы по тем же правилам, что `limits(key)` страницы (mcp-sections.js): {min, max, enum} или None —
    поле с бессмысленными пределами (не числа, min > max, больше LIMIT_MAX, enum длиннее ENUM_MAX или со значением
    длиннее ENUM_TEXT) не проверяет ни страница, ни сервер: решает сам инструмент."""
    return core.field_limits(prop, LIMIT_MAX, ENUM_MAX, ENUM_TEXT)


def check_bounds(tool: dict, args: dict) -> None:
    """Refuse values outside the limits the tool schema declares (`minimum`/`maximum`, `enum`) — the same limits the
    page form enforces (`field_limits`); a field with nonsense limits is left to the tool. Also the field types the page
    renders as extra fields (mcp-sections.js `extraFields`): `boolean` — only true/false, `integer` — a whole number,
    `string` with `maxLength` — a string that fits."""
    try:
        core.check_bounds(tool, args, (LIMIT_MAX, ENUM_MAX, ENUM_TEXT))
    except ValueError as exc:
        raise mcp.refused(str(exc), "invalid", 422) from None


@router.post("/{section}/servers/{sid}/run")
async def run(section: str, sid: int, request: Request):
    if section == "chat":
        raise mcp.refused("Для модели MCP откройте диалог", "not_found", 404)
    try:
        body = RunIn.model_validate_json(await forms.read_body(request, UPLOAD_MAX * 4 // 3 + PARAMS_MAX))
    except ValidationError:
        raise mcp.refused("Неверные параметры инструмента MCP", "invalid", 422) from None
    return await run_tool(section, sid, request.state.user.id, body)


def _check_read_source(uid: int, origin: speeches.Origin, url: str) -> None:
    issue = core.mcp_read_restriction(uid, origin, url, speeches.read_restriction, cleaner_route.is_external_url)
    if issue is not None:
        raise HTTPException(409, issue)


async def run_tool(section: str, sid: int, uid: int, body: RunIn, *, stamp=None):
    return await execute(core.mcp_run_section(section, sid, uid, body, stamp))


async def _listed_tools(session):
    async with asyncio.timeout(DISCOVERY_TIMEOUT):
        return await session.tools()


async def tools_for_run(section, session, listed, uid, item):
    tools = list(supported(section, listed, uid=uid, sid=session.sid, item=item))
    chosen = model_selection(session.sid, section)
    if chosen is not None:
        await section_models(section, session, tools, listed, uid)
    return restrict_tools(tools, chosen)


class JobIn(BaseModel):
    ticket: str = Field(max_length=1024)


@router.post("/{section}/status")
async def status(section: str, body: JobIn, request: Request):
    section_tools(section)
    session, (jid,) = redeem(request, section, body.ticket, "job")
    return await execute(core.mcp_section_status(session, section, jid))


HISTORY_PAGE = 30
HISTORY_MAX_WAIT = 3 * 3600
HISTORY_BATCH = 12
HISTORY_ACTIVE: set[str] = set()


def history_view(row, *, details=True):
    return core.history_view(row, details)


async def record_result(session, section, server, tool, args, result, remote_id, *, gallery_source=None, gallery_mask=None,
                        speech_batch=None):
    sources = gallery_source, gallery_mask, speech_batch, remote_id
    return await execute(core.mcp_record_result(session, (section, server, tool), args, result, sources, uuid.uuid4))


def end_history(rid, status, error=""):
    if core.mcp_end_history(state.DB, rid, status, error, clock.NOW()):
        import transcripts
        transcripts.import_mcp_history(rid)


async def cancel_gallery(uid, section, rid):
    return await execute(core.mcp_stop_gallery(uid, section, rid))


async def _save_artifact(session, aid, mime, name, maximum):
    reply = await relay(session, aid, mime, SimpleNamespace(headers={}), name=name)
    if not isinstance(reply, ArtifactStream):
        raise ValueError("artifact response")
    try:
        if reply.status_code != 200:
            raise ValueError("incomplete artifact")

        chunks = stream(core.mcp_file_bytes(reply.body_iterator, None))
        return await media.save_stream(session.uid, chunks, mime, name, maximum)
    finally:
        await reply.stack.aclose()


async def save_history(session, section, rid, result):
    return await execute(core.mcp_save_result(session, section, rid, result))


def _store_translation(uid, rid, metadata, text):
    import translate
    return translate.store_mcp_translation(uid, rid, metadata, text)


async def start_speech_part(session, row, item):
    mcp.require_destination(item["url"])
    rid = row["id"]
    args, jobs = core.mcp_speech_next(row["result"])
    try:
        with operations.bind(session.uid):
            await execute(core.mcp_submit_speech(session, row, item, args, jobs))
    except (HTTPException, TimeoutError):
        end_history(rid, "failed", "Не удалось запустить часть озвучки MCP")


def stop_user(uid):
    core.mcp_cancel_pending(state.DB, clock.NOW(), uid)


async def refresh_history(row):
    return await execute(core.mcp_refresh_record(row))


async def _publish_history(session, row, response):
    uid, rid = row["user_id"], row["id"]
    with operations.bind(uid):
        operations.check(uid)
        if core.mcp_history_exists(state.DB, rid):
            await save_history(session, row["section"], rid, response)


async def watch_history():
    await execute(core.mcp_watch_queue())


@router.get("/{section}/history")
async def history(section: str, request: Request, before: str = "", without_clips: bool = False):
    options = VIDEO_TOOLS, images.MCP_PHOTO_RESULT, HISTORY_PAGE
    return core.mcp_history_listing(state.DB, request.state.user.id, section, before, without_clips, options,
                                    (section_tools, mcp.refused))


def history_row(uid, section, rid):
    row = core.mcp_history_record(state.DB, uid, section, rid, section_tools)
    if row is None:
        raise mcp.refused("Запись истории MCP недоступна", "not_found", 404)
    return row


@router.get("/{section}/history/{rid}")
async def history_item(section: str, rid: str, request: Request):
    row = history_row(request.state.user.id, section, rid)
    return history_view(row)


@router.post("/{section}/history/{rid}/retry-files")
async def retry_files(section: str, rid: str, request: Request):
    return await execute(core.mcp_retry_files(request.state.user.id, section, rid))


async def _retry_file(uid, section, rid, session, saved, file, remaining):
    with operations.bind(uid):
        return await execute(core.mcp_retry_file(uid, section, rid, session, saved, file, remaining))


@router.delete("/{section}/history/{rid}", status_code=204)
async def delete_history(section: str, rid: str, request: Request):
    uid = request.state.user.id
    row = history_row(uid, section, rid)
    mids = core.mcp_delete_history(state.DB, uid, section, row, HISTORY_ACTIVE, mcp.refused)
    if mids is None:
        import transcripts
        return await transcripts.delete(rid, request)
    await execute(core.mcp_release_media(uid, mids))
    return Response(status_code=204)


def trash_gallery(row, section, *, source_id=None):
    if not core.mcp_trash_gallery(state.DB, row, section, source_id, GALLERY_ACTIVE, clock.NOW):
        raise HTTPException(409, {"code": "running", "message": "сначала отмените"})


async def purge_gallery(uid, item_id):
    row = core.mcp_deleted_result(state.DB, item_id, uid)
    if row is not None:
        await delete_gallery_file(row, source_id=row["source_media_id"], mask_id=row["mask_id"],
                                  share_kind="images" if row["section"] == "photo" else "videos")


async def delete_gallery_file(row, *, source_id=None, mask_id=None, share_kind=None):
    """Drop one result, retaining the job and inputs while another output still refers to them."""
    uid = row["user_id"]
    media_ids = core.mcp_delete_gallery(state.DB, row, (source_id, mask_id, share_kind),
                                        (GALLERY_ACTIVE, HISTORY_ACTIVE), HTTPException)
    await execute(core.mcp_release_media(uid, media_ids))


class ArtifactStream(StreamingResponse):
    def __init__(self, stack, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.stack = stack

    async def __call__(self, scope, receive, send):
        try:
            await super().__call__(scope, receive, send)
        finally:
            await self.stack.aclose()


@router.get("/{section}/files/{encoded}")
async def download(section: str, encoded: str, request: Request):
    if section != "jobs":  # A separate, owner-bound ticket from the MCP jobs contract.
        section_tools(section)
    session, (aid, mime, *name) = redeem(request, section, encoded, "file")    # билеты до 0.41.0 — без имени
    return await relay(session, aid, mime, request, name=name[0] if name and isinstance(name[0], str) else "")


GONE_FILE = "Файла больше нет на сервере MCP"


def endpoint(session: mcp.Session, path: str) -> httpx.URL:
    """Адрес маршрута контракта на хосте сервера MCP: тот же хост и порт, путь — из кода Studio (`/artifacts/…`,
    `/status`, `/user-files/…`), никогда не из ответа сервера или инструмента."""
    raw = core.contract_path(path)
    mcp.require_destination(session.url)
    return httpx.URL(session.url).copy_with(raw_path=raw)


async def relay(session, aid, mime, request, *, name=""):
    """Файл результата MCP `aid` потоком через Studio: диапазоны (`Range`), `nosniff`, предел DOWNLOAD_MAX;
    не картинка, звук или видео — вложением (под именем `name`, если оно есть). Сервер ответил 404 — 404 GONE_FILE."""
    # The transfer path is part of the service contract. Never fetch a URL from a tool result.
    url = endpoint(session, f"/artifacts/{aid}/content")
    headers = core.mcp_artifact_headers(session, request, httpx.Headers)
    if headers is None:
        return Response(status_code=416)
    async with AsyncExitStack() as stack:
        try:
            response = await stack.enter_async_context(upstream.stream(
                SimpleNamespace(id=session.sid), "GET", url, keyless=True, headers=headers, timeout=mcp.TIMEOUT))
        except (httpx.HTTPError, upstream.UpstreamRefused, ValueError):
            raise mcp.refused("Файл MCP недоступен") from None
        outgoing = core.mcp_artifact_response(response, mime, name, DOWNLOAD_MAX, INLINE_MIME, media, (mcp.refused, GONE_FILE))
        if response.status_code == 416:
            return Response(status_code=416, headers=outgoing)

        chunks = stream(core.mcp_file_bytes(response.aiter_bytes(), DOWNLOAD_MAX))
        return ArtifactStream(stack.pop_all(), chunks, media_type=mime, status_code=response.status_code, headers=outgoing)
