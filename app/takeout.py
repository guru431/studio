"""Выгрузка своей истории одним ZIP (спека 2026-10-21-studio-export-restore-check, раздел 5).

- `POST /api/me/export` `{"sections": [...]}` (подмножество SECTIONS) → `{id, files, bytes}`: токен
  в памяти службы (EXPORTS, как media.ARCHIVES) на EXPORT_TTL_SEC, живых — не больше EXPORT_KEEP на
  пользователя; files и bytes — оценка по строкам media выбранных разделов.
- `GET /api/me/export/<токен>` — ZIP_STORED потоком (писатель — media.ZipWriter): README.txt,
  settings.json, `chats/<id>.json` (диалог — своим файлом), разделы страницами по PAGE записей
  (`images/0001.json` …; пустой раздел — одна пустая страница; у Claude Code ещё рабочее место —
  `code_chats/workspace.json`), `files/<media id><расширение>`,
  последним — manifest.json с sha256 всего записанного. Идёт не больше одной выгрузки у пользователя
  (RUNNING): вторая загрузка, пока идёт первая, — 409 `busy` словами.
- Всё — своё (`user_id` сессии). Нет токенов подключений, хеша пароля, сессий, CSRF, passkey, хешей ключей
  устройств Claude Code (`agents` не выгружается — только `agent_events`) и подписок push.
- База — только с цикла событий (одна state.DB): генератор асинхронный, строки читает порциями —
  диалог, страница раздела. JSON, CRC-32 и sha256 — в потоке (asyncio.to_thread, `_pack`): страница
  картинок с цепочками — мегабайты, и цикл событий (потоки чата всех) их не ждёт; заголовок записи и
  её данные уходят разными кусками, без склейки. Файл открывается один раз (media.open_summed):
  первый проход — суммы, второй — данные с того же дескриптора.
- Это не снимок: строка, ушедшая во время выгрузки, пропускается, её файл — в manifest.missing. Файла
  нет и каталога шары тоже нет (шару отмонтировали) — обрыв ответа, а не «целый» архив без файлов.
- Шару проверяют, только если есть файлы: выгрузка одних диалогов законна и без неё.
- Журнал — «export: N файлов» и предупреждение на сбой, без имён, путей и промптов.
"""
import asyncio
import async_file
import logging
import secrets
import weakref
from datetime import datetime
from functools import partial

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel

import chains
import chat_project_files
import clock
import db
import images
import knowledge
import lock_policy
import media
import memory
import protected_policy
import state
import trash
import videos
import voices
import workspace
from studio_native import core

#: порядок вкладок студии; Claude Code — в конце: отметки чатов (code) и история подключений (agents)
SECTIONS = ("chat", "photo", "video", "transcribe", "speech", "voices", "ocr", "translate", "knowledge",
            "code", "agents", "security")
#: большая выгрузка качается дольше 10 минут архива выделенного
EXPORT_TTL_SEC = 3600
EXPORT_KEEP = 2
#: блок чтения файла — один шаг потока
CHUNK = 1 << 20
#: записей раздела на страницу JSON: пик памяти — страница (10k картинок с цепочками — 64 МиБ JSON)
PAGE = 500
#: токен → (user_id, разделы, время создания)
EXPORTS: dict[str, tuple[int, tuple[str, ...], float]] = {}
#: user_id → метка идущей выгрузки: одна за раз (снимает конец генератора или его уход из памяти)
RUNNING: dict[int, object] = {}
#: раздел → (таблица, столбцы со ссылкой на media, условие); таблицы и столбцы — из кода
#: Корзина (`deleted`, trash.py) не выгружается: ни записи, ни её файлы
LIVE = " AND deleted IS NULL"
#: файлы диалогов — только тех, где не срабатывал защищённый источник MCP (`chats.protected_used`): такой диалог
#: выгружается без сообщений, вложений и медиа (`_chat`), данные источника из Студии не уходят
_LIVE_CHATS = "SELECT id FROM chats WHERE deleted IS NULL AND protected_used = 0"
_LIVE_MCP_RECORDS = {table: f" AND NOT {protected_policy.record_sql(table)}"
                     for table in ("transcripts", "scans", "speeches", "translations")}
REFS = {
    "chat": ("attachments", ("media_id",),
             f" AND message_id IN (SELECT id FROM messages WHERE unchosen = 0 AND chat_id IN ({_LIVE_CHATS}))"),
    "photo": ("images", ("media_id", "source_media_id", "mask_media_id"), LIVE),
    "video": ("videos", ("media_id", "source_media_id"), LIVE),
    "transcribe": ("transcripts", ("source_media_id", "result_media_id", "listen_media_id"),
                   LIVE + _LIVE_MCP_RECORDS["transcripts"]),
    "ocr": ("scans", ("source_media_id",), LIVE + _LIVE_MCP_RECORDS["scans"]),
    "speech": ("speeches", ("media_id",), LIVE + _LIVE_MCP_RECORDS["speeches"]),
    "voices": ("voices", ("media_id",), LIVE),
    "translate": ("translations", ("source_media_id",), LIVE + _LIVE_MCP_RECORDS["translations"]),
}
#: вторые таблицы раздела с файлами — так же, со своим user_id (медиа диалога, фото страниц распознавания, образцы)
MCP_PHOTOS = (f"SELECT p.*, json_extract(p.photo, '$.source_media_id') AS source_media_id,"
              f" json_extract(p.photo, '$.mask_media_id') AS mask_media_id FROM ({images.MCP_PHOTOS}) p"
              " LEFT JOIN mcp_servers s ON s.id = p.server_id WHERE s.protected = 0")
MCP_VIDEOS = ("SELECT v.* FROM (" + videos.MCP_VIDEOS + ") v LEFT JOIN mcp_servers s ON s.id = v.server_id"
              " WHERE s.protected = 0")
MCP_GALLERIES = {"photo": ("mcp_photos", MCP_PHOTOS, images._mcp_photo_out,
                           ("media_id", "source_media_id", "mask_media_id")),
                 "video": ("mcp_videos", MCP_VIDEOS, partial(videos._mcp_video_out, with_chain=False),
                           ("media_id", "source_media_id"))}
MORE_REFS = {"chat": (("chat_media", ("media_id",), f"{LIVE} AND chat_id IN ({_LIVE_CHATS})"),
                      ("chat_project_files", ("media_id",), "")),
             **{section: ((f"({query})", columns, ""),)
                for section, (_, query, _, columns) in MCP_GALLERIES.items()},
             "transcribe": (("transcript_files", ("media_id",),
                             " AND transcript_id IN (SELECT id FROM transcripts WHERE deleted IS NULL"
                             + _LIVE_MCP_RECORDS["transcripts"] + ")"),),
             "ocr": (("scan_pages", ("media_id",), " AND scan_id IN (SELECT id FROM scans WHERE deleted IS NULL"
                      + _LIVE_MCP_RECORDS["scans"] + ")"),),
             "voices": (("voice_samples", ("media_id",),
                         " AND voice_id IN (SELECT id FROM voices WHERE deleted IS NULL)"
                         " AND id NOT IN (SELECT id FROM voice_sample_trash)"),)}
STORAGE = {"code": "storage", "message": "хранилище недоступно"}
BUSY = {"code": "busy", "message": "выгрузка уже идёт — дождитесь, пока она скачается"}

README = """Выгрузка истории студии

Что внутри:
- settings.json — профиль (логин, имя, тема, виды лент), подключения (адреса без ключей), разделы
  (подключения и отмеченные модели, умолчания), пресеты и роли чата (имя, текст, порядок),
  навыки (skills: имя, описание, текст, где доступен — chat, agents или both, кнопкой в пустом чате
  «Агентов» — quick, по частям — parts, порядок, origin — из какого умолчания засеян),
  личная память чата (memory_on — включена ли, memory — записи: текст и время, новые первыми),
  тон и глоссарий перевода (translate: tone, glossary — пары термин и перевод по порядку).
- chats/<id>.json — диалог: сообщения по порядку, вложения (текст документа и ссылка на файл), у ответов —
  найденное «Интернетом» (tools: поиски, страницы, субтитры с их текстом), рассуждение модели (reasoning,
  reasoning_sec — секунды) и план работы (todo: шаги и их состояние), звук и видео диалога для MCP
  (media: имя, тип, размер, ссылка на файл). Диалоги с данными защищённых источников MCP не выгружаются:
  у них только название, модель и время (protected: true), без сообщений, вложений и файлов.
- images/0001.json, images/0002.json … — картинки страницами по 500: промпт, модель, размер, seed,
  цепочка промптов, файлы итога, исходника, маски.
- mcp_photos/, mcp_videos/ — фото и ролики MCP с файлами результата и исходника, у фото также с маской.
  Защищённые источники и записи из корзины исключены.
- videos/ — ролики, transcripts/ — расшифровки (правки и дополнительные файлы), speeches/ — озвучки, voices/ —
  образцы голосов, так же страницами. Файлы — ссылками «files/…».
- scans/ — распознанные документы, так же страницами: имя, состояние, страницы с текстом (Markdown) и
  состоянием, у правленой страницы — ещё распознанный моделью текст (recognized); исходный PDF и
  картинки страниц — ссылками «files/…».
- translations/0001.json … — переводы, так же страницами: вид (текст, файл, снимок), языки (выбранные,
  определённый, итоговый), исходный текст и перевод, куски по порядку (у снимка — рамка блока в долях
  0…1000) с состоянием; исходный файл или снимок — ссылкой «files/…».
- knowledge_bases/ — личные базы знаний и живые документы с доступными фрагментами в исходном порядке.
  Исходные файлы в базах не хранятся. Поле extraction сообщает, сохранился ли весь текст.
- code_chats/ — чаты Claude Code: компьютер, проект (id), номер сессии, открыт или закрыт; текста нет —
  он на компьютере. code_chats/workspace.json — рабочее место раздела: компьютер панели, открытый проект
  и вид, вкладки проектов (номера сессий по порядку и активная).
- agent_events/ — история подключений компьютеров Claude Code.
- security_events/ — журнал безопасности учётки: входы и неудачи, отпирания, завершение сессий, аварийный
  выход, ссылки «Поделиться»; вид устройства, признак сессии и адрес, без паролей и PIN.
- files/<id>.<расширение> — сами файлы (без миниатюр).
- manifest.json — последним: что в архиве, сколько записей в разделах (counts), sha256 каждого файла
  (files) и каждой записи JSON и этого описания (entries), id файлов, которых на хранилище уже не
  было (missing).

Ключей подключений, ключа Exa, ключей устройств, пароля и сессий в выгрузке нет. Обратно в студию
выгрузка не загружается — это формат для чтения и хранения. Время — секунды Unix (UTC).
"""

log = logging.getLogger("studio")
router = APIRouter(prefix="/api")


class ExportIn(BaseModel):
    sections: list[str]


# ---- чтение базы (цикл событий) --------------------------------------------------

def _media_rows(user_id: int, sections: tuple[str, ...]) -> list:
    """Свои строки media, на которые ссылаются записи выбранных разделов, — по времени."""
    query = core.takeout_media_query(sections, REFS, MORE_REFS, chat_project_files.PROTECTED_MEDIA)
    if query is None:
        return []
    sql, count = query
    return state.DB.execute(sql, (user_id,) * count).fetchall()


def _file_names(rows):
    return core.takeout_filenames(rows, media.EXT, {})


def _settings(user_id: int) -> dict | None:
    return core.archive_settings(state.DB, user_id, memory.list_for)


def _chat(user_id: int, chat_id: str, files: dict) -> "dict | None":
    return core.archive_chat(state.DB, user_id, chat_id, files, chat_project_files.protected_media)


def _chat_projects(user_id: int, files: dict):
    projects = state.DB.execute(
        "SELECT id,name,description,context,memory_on,inbox,user_id FROM chat_projects WHERE user_id=? OR id IN"
        " (SELECT project_id FROM chat_project_files WHERE user_id=?) ORDER BY inbox DESC, created, id",
        (user_id, user_id)).fetchall()
    for project in projects:
        yield core.archive_project(state.DB, user_id, project, files, chat_project_files.protected_media,
                                   memory.enabled, memory.list_for)


def _pages(table: str, user_id: int):
    """Строки раздела страницами по PAGE — курсором (created, id) последней строки, без OFFSET: у записей
    бывает одно время. Пустой раздел — одна пустая страница. Корзина (`trash.TABLES`) — мимо."""
    live = (LIVE if table in trash.TABLES else "") + _LIVE_MCP_RECORDS.get(table, "")
    return core.ArchivePages(state.DB, user_id, table, live, PAGE)


def _images(user_id: int, rows: list, files: dict) -> list:
    return core.takeout_images(((r, chains.of_image(user_id, r)) for r in rows), files)


def _mcp_pages(uid, query):
    return core.ArchivePages(state.DB, uid, query, None, PAGE)


def _videos(user_id: int, rows: list, files: dict) -> list:
    return core.takeout_videos(((r, chains.of_video(user_id, r)) for r in rows), files)


def _transcripts(user_id: int, rows: list, files: dict) -> list:
    return core.archive_related(state.DB, "transcripts", user_id, rows, files, "")


def _scans(user_id: int, rows: list, files: dict) -> list:
    """Документы распознавания со страницами (страницы — одним запросом на страницу выгрузки)."""
    return core.archive_related(state.DB, "scans", user_id, rows, files, "")


def _speeches(user_id: int, rows: list, files: dict) -> list:
    return core.takeout_speeches(rows, files)


def _voices(user_id: int, rows: list, files: dict) -> list:
    return core.archive_related(state.DB, "voices", user_id, rows, files, voices.LIVE)


def _translations(user_id: int, rows: list, files: dict) -> list:
    """Переводы с кусками (куски — одним запросом на страницу выгрузки; своего user_id у них нет — только
    записи из `rows`, а те — свои). Тексты кусков — только у снимка (блоки с рамками): у текста и файла исходник
    и перевод уже в записи, куски — номер, состояние и слова отказа."""
    return core.archive_related(state.DB, "translations", user_id, rows, files, "")


def _knowledge_bases(user_id: int, rows: list, files: dict) -> list:
    return core.archive_knowledge(state.DB, user_id, rows, knowledge.OVERLAP)


def _code_chats(user_id: int, rows: list, files: dict) -> list:
    """Отметки студии о чатах Claude Code — без текста: он на компьютере."""
    return core.takeout_code_chats(rows)


def _agent_events(user_id: int, rows: list, files: dict) -> list:
    """История подключений компьютеров (с именем компьютера на момент события); ключа устройства тут нет."""
    return core.takeout_agent_events(rows)


def _security_events(user_id: int, rows: list, files: dict) -> list:
    """Журнал безопасности учётки (security_log.py): входы, отпирания, сессии, ссылки — без секретов."""
    return core.takeout_security_events(rows)


#: раздел → (таблица и каталог страниц, сборщик страницы); чат — отдельно, по файлу на диалог
TABLES = {"photo": ("images", _images), "video": ("videos", _videos), "transcribe": ("transcripts", _transcripts),
          "ocr": ("scans", _scans), "speech": ("speeches", _speeches), "voices": ("voices", _voices),
          "translate": ("translations", _translations), "knowledge": ("knowledge_bases", _knowledge_bases),
          "code": ("code_chats", _code_chats),
          "agents": ("agent_events", _agent_events), "security": ("security_events", _security_events)}


def export_summary(user_id: int, selected: tuple[str, ...]) -> dict:
    registry = TABLES, trash.TABLES, _LIVE_MCP_RECORDS, MCP_GALLERIES
    return core.archive_summary(state.DB, user_id, selected, registry, trash.storage, SECTIONS, _chat_projects)


# ---- запись: JSON и суммы — в потоке ------------------------------------------------

def _json(value) -> bytes:
    return core.json_bytes(value, ensure_ascii=False, indent=1)


def _pack(value) -> tuple[bytes, int, str]:
    """Байты записи (JSON или готовые), CRC-32 и sha256 — в потоке: данные — уже словари, базы здесь нет."""
    data = value if isinstance(value, bytes) else _json(value)
    crc, _, digest = core.zip_sums((data,), True)
    return data, crc, digest


def _release(user_id: int, mark: object) -> None:
    if RUNNING.get(user_id) is mark:
        del RUNNING[user_id]


class _Revoked(Exception):
    """Сессия выгрузки отозвана; не выдавать данные переиспользованного user_id."""


async def _stream(user_id: int, sections: tuple[str, ...], rows: list, mark: object, *, session_digest: str | None = None):
    out, now = media.ZipWriter(media.user_zone(user_id)), clock.NOW()
    paths = _file_names(rows)
    files = core.ArchiveIndex(user_id, paths, chat_project_files.protected_media)

    def check_session():
        if session_digest is None:
            return
        if not lock_policy.stream_live(session_digest, user_id):
            raise _Revoked()

    def check_media(ids):
        if any(chat_project_files.protected_media(user_id, mid) for mid in ids):
            raise _Revoked()

    async def record(name: str, value, listed: bool = True, chat_id: str | None = None,
                     source_ids: set[int] | None = None, section_table: str | None = None):
        """Заголовок записи и её данные — разными кусками: склейка — ещё одна копия страницы."""
        def check():
            check_session()
            if not core.archive_readable(state.DB, user_id, files, value, source_ids, chat_id, section_table,
                                         protected_policy.record_sql):
                raise _Revoked()

        data, crc, digest = await asyncio.to_thread(_pack, value)
        check()
        if listed:
            files.entry(name, digest)
        yield out.entry(name, now, crc, len(data))
        check()
        files.released()
        yield data

    try:
        check_session()
        settings = _settings(user_id)
        if settings is None:
            return
        user = {key: settings['profile'][key] for key in ('login', 'name')}
        async for piece in record("README.txt", README.encode("utf-8")):
            yield piece
        async for piece in record("settings.json", settings):
            yield piece
        del settings
        if "chat" in sections:
            for project in _chat_projects(user_id, files):
                async for piece in record(f"projects/{project['id']}.json", project):
                    yield piece
            ids = state.DB.execute("SELECT id FROM chats WHERE user_id = ? AND deleted IS NULL"
                                   " ORDER BY created, id", (user_id,))
            for chat_id in files.chats(ids):
                chat = _chat(user_id, chat_id, files)
                if chat is not None:
                    async for piece in record(files.chat(chat_id), chat, chat_id=chat_id):
                        yield piece
        for section, (name, collect) in TABLES.items():
            if section in sections:
                files.start(name)
                for n, page in enumerate(_pages(name, user_id), 1):
                    items = collect(user_id, page, files)
                    section_table = name if name in _LIVE_MCP_RECORDS else None
                    async for piece in record(files.page(name, n, len(items)), items, section_table=section_table):
                        yield piece
        for section, (name, query, collect, columns) in MCP_GALLERIES.items():
            if section not in sections:
                continue
            files.start(name)
            for n, page in enumerate(_mcp_pages(user_id, query), 1):
                items, sources = core.takeout_gallery(page, files, collect, columns)
                async for piece in record(files.page(name, n, len(items)), items, source_ids=sources):
                    yield piece
        if "code" in sections:
            async for piece in record("code_chats/workspace.json", workspace.doc(user_id)):
                yield piece
        try:
            for row in rows:
                if chat_project_files.protected_media(user_id, row["id"]):
                    continue
                alive = state.DB.execute("SELECT rel_path FROM media WHERE id = ? AND user_id = ?",
                                         (row["id"], user_id)).fetchone()
                if alive is None:                              # строка ушла во время выгрузки
                    files.absent(row["id"])
                    continue
                try:
                    f, crc, size, digest = await async_file.file_io(
                        media.open_summed, state.CFG.media_dir / alive["rel_path"], CHUNK, True, dispose=async_file.discard_summed)
                except FileNotFoundError:
                    # каталога шары нет (отмонтировали) — OSError и обрыв, а не «missing» у всех остальных
                    await asyncio.to_thread(state.CFG.media_dir.stat)
                    files.absent(row["id"])
                    continue
                try:
                    check_session()
                    if chat_project_files.protected_media(user_id, row["id"]):
                        continue
                    if size != row["size"]:
                        files.absent(row["id"])
                        continue
                    yield out.entry(paths[row["id"]], row["created"], crc, size)
                    left = size
                    while left > 0:
                        check_session()
                        block = await async_file.file_io(f.read, min(CHUNK, left))
                        check_session()
                        check_media((row["id"],))
                        if not block:
                            raise OSError("файл стал короче")
                        left -= len(block)
                        yield block
                finally:
                    await async_file.file_io(f.close)
                files.file(row, size, digest)
        except OSError:
            log.warning("export: хранилище оборвало чтение")
            raise media.StorageError("хранилище оборвало чтение") from None
        manifest = files.manifest(db.VERSION, now, user, sections)
        async for piece in record("manifest.json", manifest, listed=False):
            yield piece
        check_session()
        yield out.end()
    except _Revoked:
        return
    finally:
        _release(user_id, mark)


# ---- маршруты ----------------------------------------------------------------------

async def _share_ready() -> None:
    try:
        await asyncio.to_thread(state.CFG.media_dir.stat)
    except OSError:
        log.warning("export: хранилище недоступно")
        raise HTTPException(503, STORAGE) from None


@router.post("/me/export")
async def create_export(body: ExportIn, request: Request):
    try:
        chosen = core.export_options(body.sections, SECTIONS)
    except ValueError:
        raise HTTPException(400, {"code": "invalid", "message": "выберите разделы выгрузки"}) from None
    uid, now = request.state.user.id, clock.NOW()
    core.export_limits(EXPORTS, None, now, EXPORT_TTL_SEC, EXPORT_KEEP)
    rows = _media_rows(uid, chosen)
    if rows:
        await _share_ready()
    token = secrets.token_urlsafe(18)
    EXPORTS[token] = (uid, chosen, now)
    core.export_limits(EXPORTS, uid, now, EXPORT_TTL_SEC, EXPORT_KEEP)
    return core.export_info(token, rows, export_summary(uid, chosen))


async def _export_ready(uid: int, token: str) -> tuple:
    """Проверки загрузки по токену: свой и живой (404), шара (503), нет другой выгрузки (409, последней —
    без await после неё: возврат из сопрограммы цикл не уступает). Ответ — (разделы, строки файлов)."""
    selected = core.export_ticket(EXPORTS.get(token), uid, clock.NOW, EXPORT_TTL_SEC)
    if selected is None:
        raise HTTPException(404, media.GONE)
    rows = _media_rows(uid, selected)
    if rows:
        await _share_ready()
    if uid in RUNNING:
        raise HTTPException(409, BUSY)
    return selected, rows


@router.get("/me/export/{token}/check", status_code=204)
async def check_export(token: str, request: Request):
    """Те же проверки, что у загрузки, без неё: ссылка `<a download>` отказ JSON не покажет — страница
    спрашивает до перехода и говорит словами в окне."""
    await _export_ready(request.state.user.id, token)


@router.get("/me/export/{token}")
async def get_export(token: str, request: Request):
    uid = request.state.user.id
    # проверка и метка — без await между ними: две загрузки разом не проскочат обе
    sections, rows = await _export_ready(uid, token)
    mark = object()
    RUNNING[uid] = mark
    body = _stream(uid, sections, rows, mark, session_digest=request.state.digest)
    weakref.finalize(body, _release, uid, mark)            # ответ так и не начался — метку снимет уход из памяти
    log.info("export: %d файлов", len(rows))
    day = datetime.fromtimestamp(clock.NOW(), media.user_zone(uid)).strftime("%Y-%m-%d")
    return StreamingResponse(body, media_type="application/zip",
                             headers={"Content-Disposition": media.disposition(f"studio-export-{day}.zip"),
                                      "Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"})
