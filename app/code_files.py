"""Файлы проекта, просмотр документов и изображений через открытый мост."""
from pydantic import BaseModel
import asyncio
import auth
import bridge
import clock
import code_transport
import code_visualizations
from studio_native import core, execute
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
    return await execute(core.workspace_file_query(request, aid, pid, body, False))


class FileSearch(DiscoveryQuery):
    path: Any = None             # папка поиска — check_path


@router.post("/agents/{aid}/projects/{pid}/files/search")
async def file_search(aid: int, pid: str, body: FileSearch, request: Request):
    """Строки файлов папки с `query` (мост 0.47.0, `hello.file_search`): запрос и папка — телом POST; найденные
    строки сервер передаёт странице и не хранит, в журнал — только код отказа (`_warn`)."""
    return await execute(core.workspace_file_query(request, aid, pid, body, True))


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
    return await execute(core.workspace_skill_request(request, aid, pid, None))


class ProjectSkill(BaseModel):
    name: str = Field(pattern=SKILL_NAME)
    folder: Literal[".agents/skills", ".claude/skills"]


@router.post("/agents/{aid}/projects/{pid}/skills/text")
async def project_skill_text(aid: int, pid: str, body: ProjectSkill, request: Request):
    """Текст навыка проекта без заголовка: имя — телом POST (строку запроса пишет журнал Apache); текст больше
    `SKILL_TEXT_MAX` байт UTF-8 (предел файла моста) — 502 `bridge`. Текст сервер передаёт странице и не хранит."""
    return await execute(core.workspace_skill_request(request, aid, pid, body))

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
    return await execute(core.workspace_project_visual(request, aid, pid, body))


@router.get("/agents/{aid}/projects/{pid}/visualization/{token}")
async def visualization_frame(aid: int, pid: str, token: str, request: Request):
    return await execute(core.workspace_visual_page(request, aid, pid, token))


@router.post("/agents/{aid}/projects/{pid}/files/web-preview")
async def project_web_preview(aid: int, pid: str, body: PathBody, request: Request):
    return await execute(core.workspace_project_web(request, aid, pid, body))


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
    await execute(core.workspace_file_operation(request, aid, pid, body))
    return Response(status_code=204)


@router.put("/agents/{aid}/projects/{pid}/files/upload", status_code=204)
async def file_upload(aid: int, pid: str, request: Request):
    """Файл с устройства в папку проекта (мост 0.47.0, `hello.file_upload`): тело — сами байты до RAW_MAX, путь от
    корня проекта — заголовком `X-Studio-Name` (encodeURIComponent; строку запроса пишет журнал Apache). Занятое имя —
    409 `exists`; `X-Studio-Replace: 1` — замена существующего файла после подтверждения на странице."""
    await execute(core.workspace_save_file(request, aid, pid, True))
    return Response(status_code=204)


@router.post("/agents/{aid}/projects/{pid}/files/download")
async def file_download(aid: int, pid: str, body: PathBody, request: Request):
    """Файл проекта до RAW_MAX вложением (просьба `raw`): путь — телом POST, имя — только в `Content-Disposition`
    (`media.disposition`); байты в памяти сервера не остаются."""
    raw, name = await execute(core.workspace_download_file(request, aid, pid, body))
    return Response(raw, media_type="application/octet-stream", headers={
        "Content-Disposition": media.disposition(name), "Cache-Control": "no-store",
        "X-Content-Type-Options": "nosniff"})


@router.post("/agents/{aid}/projects/{pid}/files/export-pdf")
async def export_pdf(aid: int, pid: str, request: Request):
    """Текущий текст редактора. Мост проверяет доступ к проекту, сам текст ему не передаётся."""
    pdf = await execute(core.workspace_export_document(request, aid, pid))
    return Response(pdf, media_type="application/pdf", headers={
        "Content-Disposition": media.disposition("document.pdf"), "Cache-Control": "no-store",
        "X-Content-Type-Options": "nosniff"})


@router.post("/agents/{aid}/projects/{pid}/files/archive")
async def file_archive(aid: int, pid: str, body: FileSelection, request: Request):
    output = await execute(core.workspace_file_archive(request, aid, pid, body))
    return Response(output, media_type="application/zip", headers={
        "Content-Disposition": media.disposition("files.zip"), "Cache-Control": "no-store"})


@router.post("/agents/{aid}/projects/{pid}/read")
async def read(aid: int, pid: str, body: TextReadBody, request: Request):
    """Чтение — POST: путь только в теле (строку запроса пишет журнал Apache)."""
    return await execute(core.workspace_read_file(request, aid, pid, body))


async def _text_preview(request: Request, aid: int, pid: str, path: str) -> Response:
    """Собирает один снимок файла по частям, проверяет UTF-8 и отдаёт исходные байты без JSON."""
    data = await execute(core.workspace_read_parts(request, aid, pid, path, (FILE_PREVIEW_MAX, FILE_PREVIEW_CHUNK), _files))
    if data is None:
        return Response(status_code=499)
    return Response(data, media_type="text/plain",
                    headers={"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"})


@router.put("/agents/{aid}/projects/{pid}/file")
async def save(aid: int, pid: str, request: Request):
    """Правка: тело читается с пределом FILE_BODY_MAX, текст — до FILE_MAX байтов UTF-8; мост пишет, только если
    `version` совпал с нынешним (иначе 409 `conflict` с нынешним `version`)."""
    return await execute(core.workspace_save_file(request, aid, pid, False))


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
    raw, mime = await execute(core.workspace_read_image(request, aid, pid, body, None))
    return Response(raw, media_type=mime)


@router.post('/agents/{aid}/projects/{pid}/chats/{chat}/image')
async def history_image(aid: int, pid: str, chat: str, body: HistoryImage, request: Request):
    """Байты изображения принадлежащего чату сообщения; история и пути на сервере не сохраняются."""
    raw, mime = await execute(core.workspace_read_image(request, aid, pid, body, chat))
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
    png, headers = await execute(core.workspace_render_page(request, aid, pid, body))
    return Response(png, media_type="image/png", headers=headers)
