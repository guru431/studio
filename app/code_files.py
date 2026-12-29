"""Файлы проекта, просмотр документов и изображений через открытый мост."""
from pydantic import BaseModel
import asyncio
import auth
import bridge
import clock
import code_transport
import code_visualizations
from studio_native import core
import media
import ocr_render
import project_access
from PIL import Image
from code_transport import (
    BAD_BODY, DiscoveryQuery, ODD, PATH_MAX, PDFS, PDF_RENDERS, _forget_pdf, _refuse, _relay,
    _warn, own_agent, require_capability,
)
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import Response
from pydantic import Field, StrictInt
from typing import Any, Literal

router = APIRouter()


FILE_MAX = 2 * 1024 * 1024
FILE_BODY_MAX = 3 * 1024 * 1024
FILE_PREVIEW_MAX = 50 * 1024 * 1024
FILE_PREVIEW_CHUNK = 4 * 1024 * 1024
PREVIEW_SLOTS = asyncio.Semaphore(2)
RAW_MAX = 10 * 1024 * 1024


class HistoryImage(BaseModel):
    message_id: str = Field(min_length=1, max_length=100, pattern=r"^[^\x00-\x1f]+$")
    index: StrictInt = Field(ge=0, lt=32)


@router.post("/agents/{aid}/projects/{pid}/files/suggest")
async def file_suggestions(aid: int, pid: str, body: DiscoveryQuery, request: Request):
    code_transport.project_request(request, aid, pid, capability="file_suggestions")
    data = await code_transport.ask(request, aid, "file_suggestions", project=pid, query=body.query.strip())
    return _files.suggestions(data)


class FileSearch(DiscoveryQuery):
    path: Any = None             # папка поиска — check_path


@router.post("/agents/{aid}/projects/{pid}/files/search")
async def file_search(aid: int, pid: str, body: FileSearch, request: Request):
    """Строки файлов папки с `query` (мост 0.47.0, `hello.file_search`): запрос и папка — телом POST; найденные
    строки сервер передаёт странице и не хранит, в журнал — только код отказа (`_warn`)."""
    code_transport.project_request(request, aid, pid)
    path = check_path(body.path)
    require_capability(aid, "file_search")
    data = await code_transport.ask(request, aid, "file_search", project=pid, path=path, query=body.query.strip())
    return core.path_search(data, path, PATH_MAX)


#: имя навыка проекта (`skills.NAME` моста), папки (`skills.FOLDERS`), предел текста — `limits.SKILL_MAX` моста
SKILL_NAME = r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$"
SKILL_FOLDERS = (".agents/skills", ".claude/skills")
SKILL_TEXT_MAX = 64 * 1024     # байт UTF-8 текста навыка проекта
SKILLS_MAX = 100                 # строк списка навыков проекта
SKILL_DESCRIPTION_MAX = 200


@router.get("/agents/{aid}/projects/{pid}/skills")
async def project_skills(aid: int, pid: str, request: Request):
    """Навыки папки проекта без текста (мост 0.48.0, `hello.skills`): имя, описание, папка. Старому мосту просьба
    не уходит — 409 `unsupported`; участнику и наблюдателю — как чтение проекта. В журнал — только код отказа."""
    code_transport.project_request(request, aid, pid, capability="skills")
    data = await code_transport.ask(request, aid, "skills", project=pid)
    return core.folder_skills(data, SKILL_FOLDERS, SKILLS_MAX, SKILL_DESCRIPTION_MAX)


class ProjectSkill(BaseModel):
    name: str = Field(pattern=SKILL_NAME)
    folder: Literal[".agents/skills", ".claude/skills"]


@router.post("/agents/{aid}/projects/{pid}/skills/text")
async def project_skill_text(aid: int, pid: str, body: ProjectSkill, request: Request):
    """Текст навыка проекта без заголовка: имя — телом POST (строку запроса пишет журнал Apache); текст больше
    `SKILL_TEXT_MAX` байт UTF-8 (предел файла моста) — 502 `bridge`. Текст сервер передаёт странице и не хранит."""
    code_transport.project_request(request, aid, pid, capability="skills")
    data = await code_transport.ask(request, aid, "skill", project=pid, name=body.name, folder=body.folder)
    return _files.skill(data, SKILL_TEXT_MAX, request, aid, _warn)

BAD_PATH = "неверный путь"

TOO_LARGE = "файл больше 2 МиБ"
TOO_LARGE_RAW = "файл больше 10 МиБ"
NOT_PDF = "это не PDF"
NO_PAGE = "нет такой страницы"
_files = core.WorkspaceFiles(PATH_MAX, _refuse, (BAD_PATH, BAD_BODY, ODD, TOO_LARGE, TOO_LARGE_RAW))

#: PDFium раздела — не больше PDF_RENDERS потоков: очередь за замком `ocr_render.PDFIUM` ждёт на цикле событий
#: и не занимает потоки общего пула `to_thread` (шара, выгрузка, распознавание)
RENDERS = asyncio.Semaphore(PDF_RENDERS)


class PathBody(BaseModel):
    path: Any = None             # вид — check_path: свой 422 `path`, не общий FastAPI


class TextReadBody(PathBody):
    preview: bool = False


class VisualizationBody(BaseModel):
    source: str = Field(min_length=1, max_length=PATH_MAX, pattern=r"^[^\x00-\x1f\x7f]+$")
    external_libraries: bool = False


@router.post("/agents/{aid}/projects/{pid}/visualization")
async def visualization(aid: int, pid: str, body: VisualizationBody, request: Request):
    agent = code_transport.project_request(request, aid, pid, capability="visualizations")
    raster = _files.visualization(agent, request.state.user.id, aid, body.source, code_visualizations.IMAGE_SUFFIXES,
                                  require_capability)
    data = await code_transport.ask(request, aid, "visualization", project=pid, source=body.source)
    mime = None
    if raster:
        data = _image_payload(data, inline=True)
        _, mime = await asyncio.to_thread(_image_bytes, data, max_bytes=code_transport.IMAGE_MAX)
    return core.workspace_visualization(request, (aid, pid), body, data, mime, code_visualizations,
                                        (code_transport.response_ready, _refuse, ODD))


@router.get("/agents/{aid}/projects/{pid}/visualization/{token}")
async def visualization_frame(aid: int, pid: str, token: str, request: Request):
    code_transport.project_request(request, aid, pid)
    kept = core.workspace_frame_lookup(request, (aid, pid), token, code_visualizations.VIEWS, clock.NOW, _refuse)
    checks = own_agent, code_transport._session_open, _refuse
    # Cached HTML must not bypass the computer's PIN or a lost link.
    projects = await code_transport.ask(request, aid, "projects")
    fragment, source = kept[4:6]
    if source is None:
        from my_files import web_preview

        core.workspace_frame_ready(request, aid, kept, code_visualizations, checks)
        return web_preview(fragment)
    images = core.PreviewImages(code_visualizations.MAX_IMAGE_BYTES, code_transport.IMAGE_MAX)
    if source:
        project_dir = core.visualization_directory(projects, pid)
        fragment, references = await asyncio.to_thread(code_visualizations.relative_images, fragment, source,
                                                       project_dir, PATH_MAX)
        for path, urls in references.items():
            try:
                data = await code_transport.ask(request, aid, 'raw', project=pid, path=check_path(path), quiet=True, passive=True)
                raw, mime = await asyncio.to_thread(_image_bytes, data, max_bytes=images.limit)
            except HTTPException as error:
                if error.detail['code'] not in ('not_found', 'outside', 'invalid', 'path', 'too_large', 'not_image'):
                    raise
                continue
            if not images.append(urls, data, mime, len(raw)):
                break
        if images.items:
            await code_transport.ask(request, aid, 'projects', passive=True)
    document = await asyncio.to_thread(code_visualizations.document, fragment, images.items)
    headers = core.workspace_frame_ready(request, aid, kept, code_visualizations, checks)
    return Response(document, media_type="text/html", headers=headers)


@router.post("/agents/{aid}/projects/{pid}/files/web-preview")
async def project_web_preview(aid: int, pid: str, body: PathBody, request: Request):
    from my_files import web_document

    code_transport.project_request(request, aid, pid)
    path = check_path(body.path)
    kind = core.workspace_web_kind(path, _refuse)
    result = await code_transport.ask(request, aid, "read", project=pid, path=path)
    return core.workspace_web_document(request, (aid, pid), kind, result, (media.WEB_PREVIEW_MAX, TOO_LARGE, ODD),
                                       (code_transport.response_ready, web_document, code_visualizations.keep), _refuse)


class PdfPage(PathBody):
    page: StrictInt = Field(ge=1)


class FileOperation(PathBody):
    operation: Literal["create_file", "create_dir", "move", "delete"]
    destination: Any = None


class FileSelection(BaseModel):
    paths: list[str] = Field(min_length=1, max_length=100)
    directories: list[str] = Field(default_factory=list, max_length=100)


def check_path(path: object) -> str:
    """Путь внутри проекта (протокол §6): `""` — корень, иначе части через `/` — без пустых, `.` и `..`, без `\\`,
    управляющих знаков и одиноких суррогатов, не длиннее PATH_MAX. Иное — 422 `path` до моста."""
    return _files.path(path, False)


@router.post("/agents/{aid}/projects/{pid}/files")
async def files(aid: int, pid: str, body: PathBody, request: Request):
    code_transport.project_request(request, aid, pid)
    return _relay(await code_transport.ask(request, aid, "files", project=pid, path=check_path(body.path)))


@router.post("/agents/{aid}/projects/{pid}/files/stats")
async def file_stats(aid: int, pid: str, body: PathBody, request: Request):
    code_transport.project_request(request, aid, pid)
    path = _files.stats_path(body.path, bridge.LINKS.get(aid))
    data = await code_transport.ask(request, aid, "file_stats", project=pid, path=path)
    return _files.stats(data, path)


@router.post("/agents/{aid}/projects/{pid}/files/operate", status_code=204)
async def file_operation(aid: int, pid: str, body: FileOperation, request: Request):
    code_transport.project_request(request, aid, pid)
    args = _files.operation(body, request, aid, pid, project_access.editable, require_capability)
    await code_transport.ask(request, aid, "file_operation", project=pid, **args)
    # Перенос/удаление PDF не оставляет старую копию в кэше просмотра.
    _forget_pdf(request.state.user.id, bridge.tag(request.state.digest))
    return Response(status_code=204)


@router.put("/agents/{aid}/projects/{pid}/files/upload", status_code=204)
async def file_upload(aid: int, pid: str, request: Request):
    """Файл с устройства в папку проекта (мост 0.47.0, `hello.file_upload`): тело — сами байты до RAW_MAX, путь от
    корня проекта — заголовком `X-Studio-Name` (encodeURIComponent; строку запроса пишет журнал Apache). Занятое имя —
    409 `exists`; `X-Studio-Replace: 1` — замена существующего файла после подтверждения на странице."""
    code_transport.project_request(request, aid, pid, edit=True)
    path = _files.upload_path(request, aid, require_capability)
    raw = await auth.small_body(request, RAW_MAX)
    options = core.workspace_upload(request, aid, raw, require_capability, own_agent, _refuse, (TOO_LARGE_RAW, BAD_BODY))
    await code_transport.ask(request, aid, "file_upload", project=pid, path=path, data=core.base64_text(raw), **options)
    _forget_pdf(request.state.user.id, bridge.tag(request.state.digest))
    return Response(status_code=204)


@router.post("/agents/{aid}/projects/{pid}/files/download")
async def file_download(aid: int, pid: str, body: PathBody, request: Request):
    """Файл проекта до RAW_MAX вложением (просьба `raw`): путь — телом POST, имя — только в `Content-Disposition`
    (`media.disposition`); байты в памяти сервера не остаются."""
    code_transport.project_request(request, aid, pid)
    path = _files.path(body.path, True)
    raw = await asyncio.to_thread(_raw_bytes, await code_transport.ask(request, aid, "raw", project=pid, path=path))
    code_transport.response_ready(request, aid)
    return Response(raw, media_type="application/octet-stream", headers={
        "Content-Disposition": media.disposition(path.rsplit("/", 1)[-1]), "Cache-Control": "no-store",
        "X-Content-Type-Options": "nosniff"})


@router.post("/agents/{aid}/projects/{pid}/files/export-pdf")
async def export_pdf(aid: int, pid: str, request: Request):
    """Текущий текст редактора. Мост проверяет доступ к проекту, сам текст ему не передаётся."""
    import chat_exports

    code_transport.project_request(request, aid, pid, edit=True)
    markdown = core.workspace_pdf_mime(request.headers.get("content-type", ""), _refuse, BAD_BODY)
    raw = await auth.small_body(request, FILE_MAX)
    text = core.workspace_pdf_source(raw, _refuse, TOO_LARGE, BAD_BODY)

    async def check():
        projects = await code_transport.ask(request, aid, "projects", project=pid)
        project_access.editable(request, aid, pid)
        if not core.project_present(projects, pid):
            raise _refuse(404, "not_found", "нет такого проекта")

    await check()
    async with chat_exports.pdf_slot(request.state.user.id):
        document = await asyncio.to_thread(chat_exports.file_pdf_html, text, markdown=markdown)
        pdf = await chat_exports.render_pdf_async(document)
    await check()
    return Response(pdf, media_type="application/pdf", headers={
        "Content-Disposition": media.disposition("document.pdf"), "Cache-Control": "no-store",
        "X-Content-Type-Options": "nosniff"})


@router.post("/agents/{aid}/projects/{pid}/files/archive")
async def file_archive(aid: int, pid: str, body: FileSelection, request: Request):
    code_transport.project_request(request, aid, pid)
    archive = _files.archive(body, RAW_MAX)
    try:
        async with asyncio.timeout(45):
            while entry := archive.request():
                op, path = entry
                data = await code_transport.ask(request, aid, op, project=pid, path=path)
                await asyncio.to_thread(archive.append, data, _files, clock.NOW)
            output = archive.finish()
    except OverflowError:
        raise _refuse(413, "too_large", "Архив выбранных файлов больше 64 МиБ") from None
    except TimeoutError:
        raise _refuse(504, "timeout", "Подготовка архива заняла слишком много времени") from None
    code_transport.response_ready(request, aid)
    return Response(output, media_type="application/zip", headers={
        "Content-Disposition": media.disposition("files.zip"), "Cache-Control": "no-store"})


@router.post("/agents/{aid}/projects/{pid}/read")
async def read(aid: int, pid: str, body: TextReadBody, request: Request):
    """Чтение — POST: путь только в теле (строку запроса пишет журнал Apache)."""
    code_transport.project_request(request, aid, pid)
    path = check_path(body.path)
    link = bridge.LINKS.get(aid)
    preview = body.preview and link is not None and link.hello.get("file_read_parts")
    try:
        data = await code_transport.ask(request, aid, "read", project=pid, path=path, quiet=bool(preview))
    except HTTPException as error:
        if not preview or error.status_code != 413:
            raise
        if PREVIEW_SLOTS.locked():
            raise _refuse(429, "busy", "Дождитесь завершения предпросмотра")
        try:
            async with PREVIEW_SLOTS, asyncio.timeout(90):
                return await _text_preview(request, aid, pid, path)
        except TimeoutError:
            raise _refuse(504, "timeout", "Подготовка предпросмотра заняла слишком много времени") from None
        except HTTPException as exc:
            if exc.status_code == 413 and isinstance(exc.detail, dict):
                exc.detail["max_bytes"] = FILE_PREVIEW_MAX
            raise
    return _files.strings(data, ("text", "version"))


async def _text_preview(request: Request, aid: int, pid: str, path: str) -> Response:
    """Собирает один снимок файла по частям, проверяет UTF-8 и отдаёт исходные байты без JSON."""
    preview = core.WorkspaceText(FILE_PREVIEW_MAX, FILE_PREVIEW_CHUNK)
    while fields := preview.request():
        if await request.is_disconnected():
            return Response(status_code=499)
        part = await code_transport.ask(request, aid, "read_part", project=pid, path=path, **fields)
        await asyncio.to_thread(preview.append, part, _files)
    return Response(preview.finish(), media_type="text/plain",
                    headers={"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"})


@router.put("/agents/{aid}/projects/{pid}/file")
async def save(aid: int, pid: str, request: Request):
    """Правка: тело читается с пределом FILE_BODY_MAX, текст — до FILE_MAX байтов UTF-8; мост пишет, только если
    `version` совпал с нынешним (иначе 409 `conflict` с нынешним `version`)."""
    code_transport.project_request(request, aid, pid, edit=True)
    raw = await auth.small_body(request, FILE_BODY_MAX)
    fields = _files.edit(raw, FILE_MAX)
    data = await code_transport.ask(request, aid, "save", project=pid, **fields)
    return _files.strings(data, ("version",))


def _raw_bytes(data: dict) -> bytes:
    """Файл из ответа `raw`: не больше RAW_MAX (предел протокола держит и мост) — иначе 413 `too_large`. Зовётся
    в потоке (`_pdf_load` / `_image_bytes`): раскодировать до 14 МиБ base64 — десятки миллисекунд."""
    return _files.raw(data, RAW_MAX)


def _image_payload(data, *, inline=False):
    return core.workspace_picture(data, inline, code_transport.IMAGE_MAX, _refuse, ODD)


def _image_bytes(data: dict, *, max_bytes: int | None = None) -> tuple[bytes, str]:
    return core.workspace_image(_raw_bytes(data), max_bytes, Image, _refuse)


@router.post('/agents/{aid}/projects/{pid}/image')
async def file_image(aid: int, pid: str, body: PathBody, request: Request):
    """A project image, memory only; paths stay in the POST body behind the normal PIN/session guards."""
    code_transport.project_request(request, aid, pid)
    data = await code_transport.ask(request, aid, 'raw', project=pid, path=check_path(body.path))
    raw, mime = await asyncio.to_thread(_image_bytes, data)
    code_transport.response_ready(request, aid)
    return Response(raw, media_type=mime)


@router.post('/agents/{aid}/projects/{pid}/chats/{chat}/image')
async def history_image(aid: int, pid: str, chat: str, body: HistoryImage, request: Request):
    """Байты изображения принадлежащего чату сообщения; история и пути на сервере не сохраняются."""
    code_transport.project_request(request, aid, pid, chat, capability="history_images")
    data = await code_transport.ask(request, aid, 'history_image', project=pid, chat=chat,
                     message_id=body.message_id, index=body.index, passive=True)
    raw, mime = await asyncio.to_thread(_image_bytes, _image_payload(data))
    if len(raw) > code_transport.IMAGE_MAX:
        raise _refuse(413, 'too_large', 'Изображение больше 10 МиБ')
    code_transport.response_ready(request, aid)
    return Response(raw, media_type=mime, headers={'Cache-Control': 'no-store', 'X-Content-Type-Options': 'nosniff'})


def _pdf_load(data: dict) -> tuple[bytes, int]:
    return core.workspace_pdf_info(_raw_bytes(data), ocr_render.pdf_page_count, _refuse, NOT_PDF)


async def _pdfium(fn, *args):
    """PDFium — в потоке (замок `ocr_render.PDFIUM` держит он сам), не больше PDF_RENDERS сразу: страница
    300 DPI — десятые доли секунды."""
    try:
        async with RENDERS:
            return await asyncio.to_thread(fn, *args)
    except ocr_render.ScanError as e:
        raise _refuse(422, "pdf", str(e)) from None


@router.post("/agents/{aid}/projects/{pid}/pdf")
async def pdf(aid: int, pid: str, body: PdfPage, request: Request):
    """Страница PDF картинкой PNG, число страниц — заголовком `X-Studio-Pages`. Файл — просьба `raw`, затем
    из PDFS: память одна на пользователя и привязана к сессии — другая сессия без PIN памятью не пройдёт мимо
    `closed` моста. И из памяти страница — только после дешёвой просьбы `projects`: открыт ли компьютер этой
    сессии (заперлась и отперлась, новый канал, мост перезапущен, не на связи), решает мост, а не память."""
    code_transport.project_request(request, aid, pid)
    path = check_path(body.path)
    preview = core.WorkspacePage(request, aid, pid, path, PDFS, clock.NOW())
    if cached := preview.cached():
        await code_transport.ask(request, aid, "projects")
        data, pages = cached
    else:
        import office_preview

        result = await code_transport.ask(request, aid, "raw", project=pid, path=path)
        suffix = "." + path.rsplit(".", 1)[-1].lower()
        if suffix in office_preview.EXTENSIONS:
            try:
                data = await office_preview.convert(await asyncio.to_thread(_raw_bytes, result), suffix)
            except office_preview.PreviewError:
                raise _refuse(422, "invalid", "Не удалось открыть предпросмотр файла") from None
            pages = await _pdfium(ocr_render.pdf_page_count, data)
        else:
            data, pages = await _pdfium(_pdf_load, result)
    if body.page > pages:
        raise _refuse(404, "page", NO_PAGE)
    png = await _pdfium(ocr_render.render_page, data, body.page - 1)
    headers = preview.publish(request, PDFS, data, pages, code_transport.response_ready)
    return Response(png, media_type="image/png", headers=headers)
