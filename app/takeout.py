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
import async_file
import logging
from functools import partial

from fastapi import APIRouter, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel

import chat_project_files
import db
import images
import lock_policy
import media
import memory
import protected_policy
import state
import trash
import videos
import workspace
from studio_native import core, execute, stream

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
LIVE, _LIVE_MCP_RECORDS, REFS, MCP_PHOTOS, MCP_VIDEOS, MORE_REFS = core.archive_source_rules(
    protected_policy.record_sql, images.MCP_PHOTOS, videos.MCP_VIDEOS)
MCP_GALLERIES = {"photo": ("mcp_photos", MCP_PHOTOS, images._mcp_photo_out,
                           ("media_id", "source_media_id", "mask_media_id")),
                 "video": ("mcp_videos", MCP_VIDEOS, partial(videos._mcp_video_out, with_chain=False),
                           ("media_id", "source_media_id"))}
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
    return core.export_media_rows(state.DB, user_id, sections, REFS, MORE_REFS, chat_project_files.PROTECTED_MEDIA)


def _file_names(rows):
    return core.takeout_filenames(rows, media.EXT, {})


def _settings(user_id: int) -> dict | None:
    return core.archive_settings(state.DB, user_id, memory.list_for)


def _chat(user_id: int, chat_id: str, files: dict) -> "dict | None":
    return core.archive_chat(state.DB, user_id, chat_id, files, chat_project_files.protected_media)


def _chat_projects(user_id: int, files: dict):
    return core.ArchiveProjects(user_id, files)


def _pages(table: str, user_id: int):
    """Строки раздела страницами по PAGE — курсором (created, id) последней строки, без OFFSET: у записей
    бывает одно время. Пустой раздел — одна пустая страница. Корзина (`trash.TABLES`) — мимо."""
    live = (LIVE if table in trash.TABLES else "") + _LIVE_MCP_RECORDS.get(table, "")
    return core.ArchivePages(state.DB, user_id, table, live, PAGE)


def _mcp_pages(uid, query):
    return core.ArchivePages(state.DB, uid, query, None, PAGE)


#: Чат выгружается по одному диалогу, остальные разделы — страницами из реестра ядра.
TABLES = core.archive_tables()
_voices = TABLES["voices"][1]


def export_summary(user_id: int, selected: tuple[str, ...]) -> dict:
    registry = TABLES, trash.TABLES, _LIVE_MCP_RECORDS, MCP_GALLERIES
    return core.archive_summary(state.DB, user_id, selected, registry, trash.storage, SECTIONS, _chat_projects)


# ---- запись: JSON и суммы — в потоке ------------------------------------------------

def _json(value) -> bytes:
    return core.json_bytes(value, ensure_ascii=False, indent=1)


def _pack(value) -> tuple[bytes, int, str]:
    """Байты записи (JSON или готовые), CRC-32 и sha256 — в потоке: данные — уже словари, базы здесь нет."""
    return core.archive_pack(value, _json)


def _release(user_id: int, mark: object) -> None:
    if RUNNING.get(user_id) is mark:
        del RUNNING[user_id]


class _Revoked(Exception):
    """Сессия выгрузки отозвана; не выдавать данные переиспользованного user_id."""


def _stream(user_id: int, sections: tuple[str, ...], rows: list, mark: object, *, session_digest: str | None = None):
    return stream(core.archive_stream(user_id, sections, rows, mark, session_digest))


# ---- маршруты ----------------------------------------------------------------------

async def _share_ready() -> None:
    await execute(core.archive_check_storage())


@router.post("/me/export")
async def create_export(body: ExportIn, request: Request):
    return await execute(core.archive_prepare(request, body.sections))


async def _export_ready(uid: int, token: str) -> tuple:
    """Проверки загрузки по токену: свой и живой (404), шара (503), нет другой выгрузки (409, последней —
    без await после неё: возврат из сопрограммы цикл не уступает). Ответ — (разделы, строки файлов)."""
    return await execute(core.archive_admit(uid, token, None))


@router.get("/me/export/{token}/check", status_code=204)
async def check_export(token: str, request: Request):
    """Те же проверки, что у загрузки, без неё: ссылка `<a download>` отказ JSON не покажет — страница
    спрашивает до перехода и говорит словами в окне."""
    await _export_ready(request.state.user.id, token)


@router.get("/me/export/{token}")
async def get_export(token: str, request: Request):
    return await execute(core.archive_admit(request.state.user.id, token, request))
