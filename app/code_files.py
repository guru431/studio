"""Файлы проекта, просмотр документов и изображений через открытый мост."""
from pydantic import BaseModel
import asyncio
import auth
import base64
import binascii
import bridge
import clock
import code_transport
import code_visualizations
import codecs
import io
import json
import media
import ocr_render
import project_access
import re
import unicodedata
import zipfile
from PIL import Image, UnidentifiedImageError
from code_transport import (
    BAD_BODY, DiscoveryQuery, ODD, PATH_MAX, PDFS, PDF_RENDERS, _forget_pdf, _refuse, _relay, _time,
    _warn, check_chat, check_pid, own_agent, require_capability,
)
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import Response
from pydantic import Field, StrictInt
from typing import Any, Literal
from urllib.parse import unquote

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
    own_agent(request, aid)
    check_pid(pid)
    require_capability(aid, "file_suggestions")
    data = await code_transport.ask(request, aid, "file_suggestions", project=pid, query=body.query.strip())
    return {"items": [path for path in data.get("items", [])[:50]
                      if isinstance(path, str) and len(path) <= PATH_MAX],
            "complete": data.get("complete") is True, "more": data.get("more") is True}


class FileSearch(DiscoveryQuery):
    path: Any = None             # папка поиска — check_path


@router.post("/agents/{aid}/projects/{pid}/files/search")
async def file_search(aid: int, pid: str, body: FileSearch, request: Request):
    """Строки файлов папки с `query` (мост 0.47.0, `hello.file_search`): запрос и папка — телом POST; найденные
    строки сервер передаёт странице и не хранит, в журнал — только код отказа (`_warn`)."""
    own_agent(request, aid)
    check_pid(pid)
    path = check_path(body.path)
    require_capability(aid, "file_search")
    data = await code_transport.ask(request, aid, "file_search", project=pid, path=path, query=body.query.strip())
    items = []
    for row in data.get("items", [])[:100] if isinstance(data.get("items"), list) else ():
        if (not isinstance(row, dict) or not isinstance(row.get("path"), str) or not row["path"]
                or type(row.get("line")) is not int
                or row["line"] < 1 or not isinstance(row.get("text"), str)
                or path and not row["path"].startswith(path + "/")):
            continue
        try:
            check_path(row["path"])
        except HTTPException:
            continue
        items.append({"path": row["path"], "line": row["line"], "text": row["text"][:400]})
    return {"items": items, "complete": data.get("complete") is True, "more": data.get("more") is True}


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
    own_agent(request, aid)
    check_pid(pid)
    require_capability(aid, "skills")
    data = await code_transport.ask(request, aid, "skills", project=pid)
    items = []
    for row in data.get("items") if isinstance(data.get("items"), list) else ():
        if (not isinstance(row, dict) or not isinstance(row.get("name"), str)
                or re.fullmatch(SKILL_NAME, row["name"]) is None or row.get("folder") not in SKILL_FOLDERS):
            continue
        description = row.get("description")
        items.append({"name": row["name"], "folder": row["folder"],
                      "description": description[:SKILL_DESCRIPTION_MAX] if isinstance(description, str) else ""})
    return {"items": items[:SKILLS_MAX], "truncated": data.get("truncated") is True or len(items) > SKILLS_MAX}


class ProjectSkill(BaseModel):
    name: str = Field(pattern=SKILL_NAME)
    folder: Literal[".agents/skills", ".claude/skills"]


@router.post("/agents/{aid}/projects/{pid}/skills/text")
async def project_skill_text(aid: int, pid: str, body: ProjectSkill, request: Request):
    """Текст навыка проекта без заголовка: имя — телом POST (строку запроса пишет журнал Apache); текст больше
    `SKILL_TEXT_MAX` байт UTF-8 (предел файла моста) — 502 `bridge`. Текст сервер передаёт странице и не хранит."""
    own_agent(request, aid)
    check_pid(pid)
    require_capability(aid, "skills")
    data = await code_transport.ask(request, aid, "skill", project=pid, name=body.name, folder=body.folder)
    text = data.get("text")
    if not isinstance(text, str) or len(text.encode("utf-8", "surrogatepass")) > SKILL_TEXT_MAX:
        error = _refuse(502, "bridge", ODD)
        _warn(request, aid, "skill", error)
        raise error
    return {"text": text}

BAD_PATH = "неверный путь"

TOO_LARGE = "файл больше 2 МиБ"
TOO_LARGE_RAW = "файл больше 10 МиБ"
NOT_PDF = "это не PDF"
NO_PAGE = "нет такой страницы"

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
    agent = own_agent(request, aid)
    check_pid(pid)
    require_capability(aid, "visualizations")
    raster = body.source.lower().endswith(code_visualizations.IMAGE_SUFFIXES)
    if raster:
        require_capability(aid, 'visualization_images')
    # Мост до `hello.visualization_scope` открывает участнику и общий каталог визуализаций Codex с HTML всех
    # проектов владельца: ему — только относительный путь, файл внутри проекта (протокол §17).
    if agent["user_id"] != request.state.user.id and re.match(r"[A-Za-z]:|[\\/]", body.source):
        require_capability(aid, "visualization_scope")
    data = await code_transport.ask(request, aid, "visualization", project=pid, source=body.source)
    if raster:
        image = data.get('image')
        if not isinstance(image, dict):
            raise _refuse(502, 'bridge', ODD)
        if isinstance(image.get('data'), str) and len(image['data']) > (code_transport.IMAGE_MAX + 2) // 3 * 4:
            raise _refuse(413, 'too_large', 'Изображение больше 10 МиБ')
        raw, mime = await asyncio.to_thread(_image_bytes, image, max_bytes=code_transport.IMAGE_MAX)
        # _image_bytes проверил и base64 (включая алфавит), и изображение; повторное кодирование не нужно.
        text = '<img alt="Визуализация" style="max-width:100%;height:auto" src="data:' + mime + ';base64,' + image['data'] + '">'
        own_agent(request, aid)
        if not code_transport._session_open(request.state.digest):
            raise _refuse(409, 'closed', 'Сеанс Студии закрыт')
    else:
        text = _strings(data, "text")["text"]
    if not raster:
        try:
            size = len(text.encode('utf-8'))
        except UnicodeEncodeError:
            raise _refuse(502, "bridge", ODD) from None
        if size > code_visualizations.MAX_BYTES:
            raise _refuse(413, "too_large", "Визуализация больше 10 МиБ")
    token = code_visualizations.keep(request.state.user.id, bridge.tag(request.state.digest), aid, pid, text,
                                     source='' if raster else body.source, external=body.external_libraries and not raster)
    return {"token": token}


@router.get("/agents/{aid}/projects/{pid}/visualization/{token}")
async def visualization_frame(aid: int, pid: str, token: str, request: Request):
    own_agent(request, aid)
    check_pid(pid)
    code_visualizations.expire()
    kept = code_visualizations.VIEWS.get(request.state.user.id)
    session = bridge.tag(request.state.digest)
    if not kept or kept[:4] != (token, session, aid, pid):
        raise _refuse(404, "not_found", "Визуализация закрыта — откройте её заново")
    # Cached HTML must not bypass the computer's PIN or a lost link.
    projects = await code_transport.ask(request, aid, "projects")
    fragment, source = kept[4:6]
    if source is None:
        from my_files import web_preview

        own_agent(request, aid)
        if not code_transport._session_open(request.state.digest) or code_visualizations.VIEWS.get(request.state.user.id) is not kept:
            raise _refuse(404, "not_found", "Визуализация закрыта — откройте её заново")
        return web_preview(fragment)
    images = []
    if source:
        project_dir = next((row['dir'] for row in projects.get('items', []) if isinstance(row, dict)
                            and row.get('pid') == pid and isinstance(row.get('dir'), str)), '')
        fragment, references = await asyncio.to_thread(code_visualizations.relative_images, fragment, source,
                                                       project_dir, PATH_MAX)
        remaining = code_visualizations.MAX_IMAGE_BYTES
        for path, urls in references.items():
            try:
                data = await code_transport.ask(request, aid, 'raw', project=pid, path=check_path(path), quiet=True, passive=True)
                raw, mime = await asyncio.to_thread(_image_bytes, data, max_bytes=min(code_transport.IMAGE_MAX, remaining))
            except HTTPException as error:
                if error.detail['code'] not in ('not_found', 'outside', 'invalid', 'path', 'too_large', 'not_image'):
                    raise
                continue
            remaining -= len(raw)
            images.append((urls, f'data:{mime};base64,{data["data"]}'))
            if not remaining:
                break
        if images:
            await code_transport.ask(request, aid, 'projects', passive=True)
    document = await asyncio.to_thread(code_visualizations.document, fragment, images)
    own_agent(request, aid)
    if not code_transport._session_open(request.state.digest):
        raise _refuse(409, 'closed', 'Сеанс Студии закрыт')
    if code_visualizations.VIEWS.get(request.state.user.id) is not kept:
        raise _refuse(404, 'not_found', 'Визуализация закрыта — откройте её заново')
    return Response(document, media_type="text/html", headers={
        "Content-Security-Policy": code_visualizations.frame_policy(kept[6]), "Referrer-Policy": "no-referrer",
        "Cache-Control": "no-store"})


@router.post("/agents/{aid}/projects/{pid}/files/web-preview")
async def project_web_preview(aid: int, pid: str, body: PathBody, request: Request):
    from my_files import web_document

    own_agent(request, aid)
    check_pid(pid)
    path = check_path(body.path)
    if not path.lower().endswith((".html", ".htm", ".svg")):
        raise _refuse(422, "invalid", "Не удалось открыть предпросмотр файла")
    result = await code_transport.ask(request, aid, "read", project=pid, path=path)
    text = _strings(result, "text")["text"]
    try:
        if len(text.encode("utf-8")) > media.WEB_PREVIEW_MAX:
            raise _refuse(413, "too_large", TOO_LARGE)
    except UnicodeEncodeError:
        raise _refuse(502, "bridge", ODD) from None
    own_agent(request, aid)
    if not code_transport._session_open(request.state.digest):
        raise _refuse(409, "closed", "Сеанс Студии закрыт")
    document = web_document("svg" if path.lower().endswith(".svg") else "html", text)
    token = code_visualizations.keep(request.state.user.id, bridge.tag(request.state.digest), aid, pid, document, source=None)
    return {"token": token, "text": text, "version": result.get("version")}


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
    if (isinstance(path, str) and len(path) <= PATH_MAX and "\\" not in path
            and not any(unicodedata.category(c) in ("Cc", "Cs") for c in path)
            and (path == "" or all(p not in ("", ".", "..") for p in path.split("/")))):
        return path
    raise _refuse(422, "path", BAD_PATH)


def _strings(data: dict, *names: str) -> dict:
    """Поля ответа моста, которые страница берёт строками; не строка — мост ответил непонятно."""
    if not all(isinstance(data.get(n), str) for n in names):
        raise _refuse(502, "bridge", ODD)
    return {n: data[n] for n in names}


@router.post("/agents/{aid}/projects/{pid}/files")
async def files(aid: int, pid: str, body: PathBody, request: Request):
    own_agent(request, aid)
    check_pid(pid)
    return _relay(await code_transport.ask(request, aid, "files", project=pid, path=check_path(body.path)))


@router.post("/agents/{aid}/projects/{pid}/files/stats")
async def file_stats(aid: int, pid: str, body: PathBody, request: Request):
    own_agent(request, aid)
    check_pid(pid)
    path = check_path(body.path)
    link = bridge.LINKS.get(aid)
    if link is not None and not link.hello.get("file_stats"):
        raise _refuse(409, "unsupported", "обновите мост на компьютере для подсчёта всех подпапок")
    data = await code_transport.ask(request, aid, "file_stats", project=pid, path=path)
    items = data.get("items")
    if not isinstance(items, list) or not items or len(items) > 5000:
        raise _refuse(502, "bridge", ODD)
    result = []
    for item in items:
        if (not isinstance(item, dict) or not isinstance(item.get("path"), str)
                or (path and item["path"] != path and not item["path"].startswith(path + "/"))
                or not all(type(item.get(key)) is int and item[key] >= 0 for key in ("size", "files", "folders"))):
            raise _refuse(502, "bridge", ODD)
        try:
            check_path(item["path"])
        except HTTPException:
            raise _refuse(502, "bridge", ODD) from None
        result.append({key: item[key] for key in ("path", "size", "files", "folders")}
                      | {"complete": item.get("complete") is True})
    if not any(item["path"] == path for item in result):
        raise _refuse(502, "bridge", ODD)
    return {"items": result, "complete": data.get("complete") is True and all(item["complete"] for item in result),
            "skipped_links": data.get("skipped_links") if type(data.get("skipped_links")) is int and data["skipped_links"] >= 0 else 0,
            "checked_at": _time(data.get("checked_at"))}


@router.post("/agents/{aid}/projects/{pid}/files/operate", status_code=204)
async def file_operation(aid: int, pid: str, body: FileOperation, request: Request):
    own_agent(request, aid)
    check_pid(pid)
    path = check_path(body.path)
    destination = check_path(body.destination) if body.destination is not None else None
    if not path or (body.operation == "move") != (destination is not None) or destination == "":
        raise _refuse(422, "invalid", BAD_BODY)
    project_access.editable(request, aid, pid)      # наблюдателю — 403 `readonly`, не `unsupported` старого моста
    require_capability(aid, "file_operations")
    await code_transport.ask(request, aid, "file_operation", project=pid, operation=body.operation, path=path,
              destination=destination)
    # Перенос/удаление PDF не оставляет старую копию в кэше просмотра.
    _forget_pdf(request.state.user.id, bridge.tag(request.state.digest))
    return Response(status_code=204)


@router.put("/agents/{aid}/projects/{pid}/files/upload", status_code=204)
async def file_upload(aid: int, pid: str, request: Request):
    """Файл с устройства в папку проекта (мост 0.47.0, `hello.file_upload`): тело — сами байты до RAW_MAX, путь от
    корня проекта — заголовком `X-Studio-Name` (encodeURIComponent; строку запроса пишет журнал Apache). Занятое имя —
    409 `exists`; `X-Studio-Replace: 1` — замена существующего файла после подтверждения на странице."""
    own_agent(request, aid)
    check_pid(pid)
    project_access.editable(request, aid, pid)      # наблюдателю — 403 `readonly` до чтения тела
    try:
        path = check_path(unquote(request.headers.get("x-studio-name", ""), errors="strict"))
    except UnicodeDecodeError:
        raise _refuse(422, "path", BAD_PATH) from None
    if not path:
        raise _refuse(422, "path", BAD_PATH)
    require_capability(aid, "file_upload")
    raw = await auth.small_body(request, RAW_MAX)
    if raw is None:
        raise _refuse(413, "too_large", TOO_LARGE_RAW)
    parts = {}
    if "x-studio-transfer" in request.headers:
        require_capability(aid, "file_upload_parts")
        token = request.headers["x-studio-transfer"]
        span = re.fullmatch(r"bytes (\d{1,10})-(\d{1,10})/(\d{1,10})", request.headers.get("content-range", ""))
        if (not re.fullmatch("[a-f0-9]{32}", token) or not span or not raw or
                request.headers.get("x-studio-replace") or own_agent(request, aid)["user_id"] != request.state.user.id):
            raise _refuse(422, "invalid", BAD_BODY)
        offset, end, total = map(int, span.groups())
        if end != offset + len(raw) - 1 or end >= total or total > 2 << 30:
            raise _refuse(422, "invalid", BAD_BODY)
        parts = {"transfer": token, "offset": offset, "total": total}
    await code_transport.ask(request, aid, "file_upload", project=pid, path=path, data=base64.b64encode(raw).decode("ascii"),
              replace=request.headers.get("x-studio-replace") == "1",
              reply_timeout=60 if parts and end + 1 == total else None, **parts)
    _forget_pdf(request.state.user.id, bridge.tag(request.state.digest))
    return Response(status_code=204)


@router.post("/agents/{aid}/projects/{pid}/files/download")
async def file_download(aid: int, pid: str, body: PathBody, request: Request):
    """Файл проекта до RAW_MAX вложением (просьба `raw`): путь — телом POST, имя — только в `Content-Disposition`
    (`media.disposition`); байты в памяти сервера не остаются."""
    own_agent(request, aid)
    check_pid(pid)
    path = check_path(body.path)
    if not path:
        raise _refuse(422, "path", BAD_PATH)
    raw = await asyncio.to_thread(_raw_bytes, await code_transport.ask(request, aid, "raw", project=pid, path=path))
    own_agent(request, aid)
    if not code_transport._session_open(request.state.digest):
        raise _refuse(409, "closed", "Сеанс Студии закрыт")
    return Response(raw, media_type="application/octet-stream", headers={
        "Content-Disposition": media.disposition(path.rsplit("/", 1)[-1]), "Cache-Control": "no-store",
        "X-Content-Type-Options": "nosniff"})


@router.post("/agents/{aid}/projects/{pid}/files/export-pdf")
async def export_pdf(aid: int, pid: str, request: Request):
    """Текущий текст редактора. Мост проверяет доступ к проекту, сам текст ему не передаётся."""
    import chat_exports

    own_agent(request, aid)
    check_pid(pid)
    project_access.editable(request, aid, pid)
    mime = request.headers.get("content-type", "").partition(";")[0].strip().lower()
    if mime not in ("text/plain", "text/markdown"):
        raise _refuse(415, "invalid", BAD_BODY)
    raw = await auth.small_body(request, FILE_MAX)
    if raw is None:
        raise _refuse(413, "too_large", TOO_LARGE)
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise _refuse(422, "invalid", BAD_BODY) from None
    if not text.strip():
        raise _refuse(422, "empty", "Нет текста для экспорта в PDF")

    async def check():
        projects = await code_transport.ask(request, aid, "projects", project=pid)
        project_access.editable(request, aid, pid)
        if not any(isinstance(item, dict) and item.get("pid") == pid for item in projects.get("items", [])):
            raise _refuse(404, "not_found", "нет такого проекта")

    await check()
    async with chat_exports.pdf_slot(request.state.user.id):
        document = await asyncio.to_thread(chat_exports.file_pdf_html, text, markdown=mime == "text/markdown")
        pdf = await chat_exports.render_pdf_async(document)
    await check()
    return Response(pdf, media_type="application/pdf", headers={
        "Content-Disposition": media.disposition("document.pdf"), "Cache-Control": "no-store",
        "X-Content-Type-Options": "nosniff"})


def _file_archive_names(names):
    # Эти имена попадут в ZIP: двоеточие Windows трактует как диск или поток файла.
    return media._entry_names([{"download_name": name.replace(":", "_").rstrip(" .")} for name in names])


async def _selected_zip(request, aid, pid, paths, directories):
    entry_limit = 1000
    names = _file_archive_names([path.rsplit("/", 1)[-1] for path in paths])
    pending = list(reversed([(path, name, path in directories) for path, name in zip(paths, names, strict=True)]))
    count = len(pending)
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w") as archive:
        while pending:
            path, name, directory = pending.pop()
            if directory:
                listing = await code_transport.ask(request, aid, "files", project=pid, path=path)
                children = listing.get("items")
                if not isinstance(children, list):
                    raise _refuse(502, "bridge", ODD)
                if listing.get("truncated") or count + len(children) > entry_limit:
                    raise _refuse(413, "too_large", "В архиве больше 1000 файлов и папок")
                if any(not isinstance(child, dict) or not isinstance(child.get("name"), str)
                       or not child["name"] or "/" in child["name"] or type(child.get("dir")) is not bool
                       for child in children):
                    raise _refuse(502, "bridge", ODD)
                count += len(children)
                child_names = _file_archive_names([child["name"] for child in children])
                entries = [(check_path(f"{path}/{child['name']}"), f"{name}/{child_name}", child["dir"])
                           for child, child_name in zip(children, child_names, strict=True)]
                pending.extend(reversed(entries))
                archive.writestr(name + "/", b"")
                continue
            data = await code_transport.ask(request, aid, "raw", project=pid, path=path)
            raw = await asyncio.to_thread(_raw_bytes, data)
            if output.tell() + len(raw) > 64 << 20:
                raise _refuse(413, "too_large", "Архив выбранных файлов больше 64 МиБ")
            archive.writestr(name, raw)
    if output.tell() > 64 << 20:
        raise _refuse(413, "too_large", "Архив выбранных файлов больше 64 МиБ")
    return output.getvalue()


@router.post("/agents/{aid}/projects/{pid}/files/archive")
async def file_archive(aid: int, pid: str, body: FileSelection, request: Request):
    own_agent(request, aid)
    check_pid(pid)
    paths = list(dict.fromkeys(check_path(path) for path in body.paths))
    directories = {check_path(path) for path in body.directories}
    if not all(paths) or not directories.issubset(paths) or len({path.rpartition("/")[0] for path in paths}) != 1:
        raise _refuse(422, "path", BAD_PATH)
    try:
        async with asyncio.timeout(45):
            output = await _selected_zip(request, aid, pid, paths, directories)
    except TimeoutError:
        raise _refuse(504, "timeout", "Подготовка архива заняла слишком много времени") from None
    own_agent(request, aid)
    if not code_transport._session_open(request.state.digest):
        raise _refuse(409, "closed", "Сеанс Студии закрыт")
    return Response(output, media_type="application/zip", headers={
        "Content-Disposition": media.disposition("files.zip"), "Cache-Control": "no-store"})


@router.post("/agents/{aid}/projects/{pid}/read")
async def read(aid: int, pid: str, body: TextReadBody, request: Request):
    """Чтение — POST: путь только в теле (строку запроса пишет журнал Apache)."""
    own_agent(request, aid)
    check_pid(pid)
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
    return _strings(data, "text", "version")


async def _text_preview(request: Request, aid: int, pid: str, path: str) -> Response:
    """Собирает один снимок файла по частям, проверяет UTF-8 и отдаёт исходные байты без JSON."""
    content = bytearray()
    decoder = codecs.getincrementaldecoder("utf-8")()
    snapshot = None
    size = None

    def append(encoded, count):
        try:
            chunk = base64.b64decode(encoded, validate=True)
        except ValueError:
            raise _refuse(502, "bridge", ODD) from None
        if len(chunk) != count:
            raise _refuse(502, "bridge", ODD)
        if b"\0" in chunk:
            raise _refuse(415, "binary", "двоичный файл")
        try:
            decoder.decode(chunk, final=len(content) + count == size)
        except UnicodeDecodeError:
            raise _refuse(415, "binary", "двоичный файл") from None
        content.extend(chunk)

    while size is None or len(content) < size:
        if await request.is_disconnected():
            return Response(status_code=499)
        part = await code_transport.ask(request, aid, "read_part", project=pid, path=path, offset=len(content), expected=snapshot)
        fields = _strings(part, "data", "snapshot")
        if size is None:
            size = part.get("size")
            snapshot = fields["snapshot"]
            if type(size) is not int or not 0 <= size <= FILE_PREVIEW_MAX or not re.fullmatch(r"[0-9a-f]{64}", snapshot):
                raise _refuse(502, "bridge", ODD)
        count = min(size - len(content), FILE_PREVIEW_CHUNK)
        if part.get("size") != size or fields["snapshot"] != snapshot or len(fields["data"]) != ((count + 2) // 3) * 4:
            raise _refuse(502, "bridge", ODD)
        await asyncio.to_thread(append, fields["data"], count)
    return Response(memoryview(content), media_type="text/plain",
                    headers={"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"})


@router.put("/agents/{aid}/projects/{pid}/file")
async def save(aid: int, pid: str, request: Request):
    """Правка: тело читается с пределом FILE_BODY_MAX, текст — до FILE_MAX байтов UTF-8; мост пишет, только если
    `version` совпал с нынешним (иначе 409 `conflict` с нынешним `version`)."""
    own_agent(request, aid)
    check_pid(pid)
    raw = await auth.small_body(request, FILE_BODY_MAX)
    if raw is None:
        raise _refuse(413, "too_large", TOO_LARGE)
    try:
        body = json.loads(raw)
    except (ValueError, RecursionError):
        body = None
    if not isinstance(body, dict):
        raise _refuse(422, "invalid", BAD_BODY)
    path = check_path(body.get("path"))
    text, version = body.get("text"), body.get("version")
    if not isinstance(text, str) or not isinstance(version, str):
        raise _refuse(422, "invalid", BAD_BODY)
    try:
        size = len(text.encode())
    except UnicodeEncodeError:                # одинокий суррогат из JSON — в UTF-8 его нет
        raise _refuse(422, "invalid", BAD_BODY) from None
    if size > FILE_MAX:
        raise _refuse(413, "too_large", TOO_LARGE)
    data = await code_transport.ask(request, aid, "save", project=pid, path=path, text=text, version=version)
    return _strings(data, "version")


def _raw_bytes(data: dict) -> bytes:
    """Файл из ответа `raw`: не больше RAW_MAX (предел протокола держит и мост) — иначе 413 `too_large`. Зовётся
    в потоке (`_pdf_load` / `_image_bytes`): раскодировать до 14 МиБ base64 — десятки миллисекунд."""
    text = data.get("data")
    if isinstance(text, str) and len(text) > (RAW_MAX + 2) // 3 * 4:          # не раскодировать заведомо лишнее
        raise _refuse(413, "too_large", TOO_LARGE_RAW)
    try:
        # ASCII-строка разбирается напрямую, без промежуточной копии Base64 в bytes.
        raw = binascii.a2b_base64(text, strict_mode=True)
    except (TypeError, ValueError):           # не строка, не ASCII, не base64 (binascii.Error — ValueError)
        raise _refuse(502, "bridge", ODD) from None
    if len(raw) > RAW_MAX:
        raise _refuse(413, "too_large", TOO_LARGE_RAW)
    return raw


def _pdf_bytes(data: dict) -> bytes:
    raw = _raw_bytes(data)
    if not raw.startswith(b"%PDF-"):
        raise _refuse(415, "not_pdf", NOT_PDF)
    return raw


def _image_bytes(data: dict, *, max_bytes: int | None = None) -> tuple[bytes, str]:
    raw = _raw_bytes(data)
    if max_bytes is not None and len(raw) > max_bytes:
        raise _refuse(413, 'too_large', 'Изображение больше 10 МиБ')
    try:
        with Image.open(io.BytesIO(raw)) as image:
            mime = {'PNG': 'image/png', 'JPEG': 'image/jpeg', 'WEBP': 'image/webp', 'GIF': 'image/gif'}.get(image.format)
            if not mime:
                raise _refuse(415, 'not_image', 'Формат изображения не поддерживается')
            if image.width * image.height > 16_000_000:
                raise _refuse(413, 'too_large', 'Изображение больше 16 мегапикселей')
            image.verify()
    except (Image.DecompressionBombError, Image.DecompressionBombWarning):
        # больше MAX_IMAGE_PIXELS Pillow, то есть и 16 Мп; предупреждение — ошибка, если фильтр
        # catch_warnings копии image_upload остался на процесс от перекрывшихся потоков
        raise _refuse(413, 'too_large', 'Изображение больше 16 мегапикселей') from None
    except (UnidentifiedImageError, OSError, ValueError, SyntaxError):
        raise _refuse(415, 'not_image', 'Изображение не читается') from None
    return raw, mime


@router.post('/agents/{aid}/projects/{pid}/image')
async def file_image(aid: int, pid: str, body: PathBody, request: Request):
    """A project image, memory only; paths stay in the POST body behind the normal PIN/session guards."""
    own_agent(request, aid)
    check_pid(pid)
    data = await code_transport.ask(request, aid, 'raw', project=pid, path=check_path(body.path))
    raw, mime = await asyncio.to_thread(_image_bytes, data)
    own_agent(request, aid)
    if not code_transport._session_open(request.state.digest):
        raise _refuse(409, 'closed', 'Сеанс Студии закрыт')
    return Response(raw, media_type=mime)


@router.post('/agents/{aid}/projects/{pid}/chats/{chat}/image')
async def history_image(aid: int, pid: str, chat: str, body: HistoryImage, request: Request):
    """Байты изображения принадлежащего чату сообщения; история и пути на сервере не сохраняются."""
    own_agent(request, aid)
    check_pid(pid)
    check_chat(chat)
    require_capability(aid, 'history_images')
    data = await code_transport.ask(request, aid, 'history_image', project=pid, chat=chat,
                     message_id=body.message_id, index=body.index, passive=True)
    if isinstance(data.get('data'), str) and len(data['data']) > (code_transport.IMAGE_MAX + 2) // 3 * 4:
        raise _refuse(413, 'too_large', 'Изображение больше 10 МиБ')
    raw, mime = await asyncio.to_thread(_image_bytes, data)
    if len(raw) > code_transport.IMAGE_MAX:
        raise _refuse(413, 'too_large', 'Изображение больше 10 МиБ')
    own_agent(request, aid)
    if not code_transport._session_open(request.state.digest):
        raise _refuse(409, 'closed', 'Сеанс Студии закрыт')
    return Response(raw, media_type=mime, headers={'Cache-Control': 'no-store', 'X-Content-Type-Options': 'nosniff'})


def _pdf_load(data: dict) -> tuple[bytes, int]:
    raw = _pdf_bytes(data)
    return raw, ocr_render.pdf_page_count(raw)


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
    own_agent(request, aid)
    check_pid(pid)
    path = check_path(body.path)
    uid, now = request.state.user.id, clock.NOW()
    key = (aid, pid, path, bridge.tag(request.state.digest))
    kept = PDFS.get(uid)
    if kept is not None and kept[0] == key:
        await code_transport.ask(request, aid, "projects")
        _, data, pages, _ = kept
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
    own_agent(request, aid)
    if not code_transport._session_open(request.state.digest):
        raise _refuse(409, "closed", "Сеанс Студии закрыт")
    if kept is None or kept[0] != key:
        PDFS[uid] = (key, data, pages, now)
    return Response(png, media_type="image/png", headers={"X-Studio-Pages": str(pages)})
