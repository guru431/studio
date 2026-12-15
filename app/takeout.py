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
import hashlib
import json
import logging
import secrets
import weakref
import zlib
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
             f" AND message_id IN (SELECT id FROM messages WHERE chat_id IN ({_LIVE_CHATS}))"),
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
              " LEFT JOIN mcp_servers s ON s.id = p.server_id WHERE COALESCE(s.protected, 0) = 0")
MCP_VIDEOS = ("SELECT v.* FROM (" + videos.MCP_VIDEOS + ") v LEFT JOIN mcp_servers s ON s.id = v.server_id"
              " WHERE COALESCE(s.protected, 0) = 0")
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

def _maybe_json(text):
    try:
        return json.loads(text) if isinstance(text, str) else text
    except ValueError:
        return text


def _media_rows(user_id: int, sections: tuple[str, ...]) -> list:
    """Свои строки media, на которые ссылаются записи выбранных разделов, — по времени."""
    parts = [f"SELECT {col} FROM {table} WHERE user_id = ?{extra}"
             for table, cols, extra in (r for s in sections if s in REFS for r in (REFS[s], *MORE_REFS.get(s, ())))
             for col in cols]
    if not parts:
        return []
    return state.DB.execute(
        "SELECT id, rel_path, mime, size, download_name, created FROM media WHERE user_id = ?"
         f" AND id IN ({' UNION '.join(parts)}) AND NOT EXISTS (SELECT 1 FROM ({chat_project_files.PROTECTED_MEDIA}) a"
         " WHERE a.media_id = media.id AND a.user_id = media.user_id) ORDER BY created, id",
         (user_id,) * (len(parts) + 1)).fetchall()


def _file_name(row) -> str:
    return f"files/{row['id']}{media.EXT.get(row['mime'], '.bin')}"


def _settings(user_id: int) -> dict | None:
    user = state.DB.execute("SELECT login, name, theme, views, screen_lock, memory_on, translate_tone FROM users"
                            " WHERE id = ?", (user_id,)).fetchone()
    if user is None:
        return None
    return {
        "profile": {"login": user["login"], "name": user["name"], "theme": user["theme"],
                    "views": _maybe_json(user["views"]), "screen_lock": bool(user["screen_lock"])},
        "connections": [{"id": r["id"], "name": r["name"], "kind": r["kind"], "base_url": r["base_url"]}
                        for r in state.DB.execute("SELECT id, name, kind, base_url FROM connections"
                                                  " WHERE user_id = ? ORDER BY id", (user_id,))],
        "sections": {
            "links": [{"section": r["section"], "connection_id": r["connection_id"], "models": _maybe_json(r["models"])}
                      for r in state.DB.execute("SELECT section, connection_id, models FROM section_links"
                                                " WHERE user_id = ? ORDER BY section, connection_id", (user_id,))],
            "defaults": [dict(r) for r in state.DB.execute("SELECT section, connection_id, model FROM section_defaults"
                                                           " WHERE user_id = ? ORDER BY section", (user_id,))],
        },
        "presets": [{k: _maybe_json(r[k]) if k == "params" else r[k] for k in r.keys() if k != "user_id"}
                    for r in state.DB.execute("SELECT * FROM presets WHERE user_id = ? ORDER BY created, id",
                                              (user_id,))],
        "roles": [{k: r[k] for k in r.keys() if k != "user_id"}
                  for r in state.DB.execute("SELECT * FROM chat_roles WHERE user_id = ? ORDER BY position, created, id",
                                            (user_id,))],
        "skills": [{k: r[k] for k in r.keys() if k != "user_id"}
                   for r in state.DB.execute("SELECT * FROM skills WHERE user_id = ? ORDER BY position, id", (user_id,))],
        "memory_on": bool(user["memory_on"]),
        "memory": memory.list_for(user_id),            # личная память «Чата» — расшифрованной, новые первыми
        "translate": {"tone": user["translate_tone"],  # тон и глоссарий «Перевода» (translate.preferences)
                      "glossary": [dict(r) for r in state.DB.execute(
                          "SELECT term, translation FROM translate_glossary WHERE user_id = ? ORDER BY n", (user_id,))]},
    }


def _chat(user_id: int, chat_id: str, files: dict) -> "dict | None":
    chat = state.DB.execute("SELECT id, title, model, created, updated, protected_used, project_id FROM chats"
                            " WHERE id = ? AND user_id = ?" + LIVE, (chat_id, user_id)).fetchone()
    if chat is None:
        return None                                        # удалён (или в корзину) во время выгрузки
    meta = {key: chat[key] for key in ("id", "title", "model", "created", "updated", "project_id")}
    if chat["protected_used"]:                             # сработал защищённый источник — только сведения диалога
        return {**meta, "protected": True, "messages": [], "media": []}
    attachments: dict[str, list] = {}
    for a in state.DB.execute(
            "SELECT id, message_id, kind, name, chars, text, media_id FROM attachments WHERE user_id = ?"
            " AND message_id IN (SELECT id FROM messages WHERE chat_id = ?) ORDER BY created, rowid", (user_id, chat_id)):
        if chat_project_files.protected_media(user_id, a["media_id"]):
            continue
        attachments.setdefault(a["message_id"], []).append(
            {"id": a["id"], "kind": a["kind"], "name": a["name"], "chars": a["chars"], "text": a["text"],
             "file": files.get(a["media_id"])})
    messages = [{"id": m["id"], "role": m["role"], "content": m["content"], "status": m["status"], "model": m["model"],
                 "created": m["created"], "attachments": attachments.get(m["id"], []),
                 "tools": _maybe_json(m["tools"] or "[]"),                 # шаги «Интернета» целиком
                 "reasoning": m["reasoning"], "reasoning_sec": m["reasoning_sec"],
                 "todo": _maybe_json(m["todo"]),                            # план ответа (todo_write)
                 "skill": _maybe_json(m["skill"])}                          # навык; его текст — в начале content
                for m in state.DB.execute("SELECT id, role, content, status, model, created, tools, reasoning,"
                                          " reasoning_sec, todo, skill FROM messages"
                                          " WHERE chat_id = ? AND unchosen = 0 ORDER BY created, rowid", (chat_id,))]
    chat_media = [{"id": r["id"], "name": r["name"], "mime": r["mime"], "size": r["size"], "created": r["created"],
                   "file": files.get(r["media_id"])}
                  for r in state.DB.execute("SELECT id, name, mime, size, created, media_id FROM chat_media"
                                            " WHERE chat_id = ? AND user_id = ? AND deleted IS NULL"
                                            " ORDER BY created, rowid",
                                            (chat_id, user_id))
                  if not chat_project_files.protected_media(user_id, r["media_id"])]
    return {**meta, "messages": messages, "media": chat_media}


def _chat_projects(user_id: int, files: dict):
    projects = state.DB.execute(
        "SELECT id,name,description,context,memory_on,inbox,user_id FROM chat_projects WHERE user_id=? OR id IN"
        " (SELECT project_id FROM chat_project_files WHERE user_id=?) ORDER BY inbox DESC, created, id",
        (user_id, user_id)).fetchall()
    for project in projects:
        pid = project["id"]
        own = project["user_id"] == user_id
        entries = state.DB.execute(
            "WITH RECURSIVE tree(id) AS (SELECT id FROM chat_project_files WHERE project_id=? AND user_id=?"
            " UNION SELECT f.parent_id FROM chat_project_files f JOIN tree ON f.id=tree.id WHERE f.parent_id IS NOT NULL)"
            " SELECT id,parent_id,name,media_id,source_section,user_id FROM chat_project_files"
            " WHERE project_id=? AND id IN tree ORDER BY created,id", (pid, user_id, pid))
        scope = None if project["inbox"] else pid
        card = _pick(project, "id", "name", "description", "context", "memory_on", "inbox") if own else {
            "id": pid, "name": "", "shared": True}
        rows = []
        for row in entries:
            if row["user_id"] != user_id:
                rows.append(_pick(row, "id", "parent_id") | {"name": "folder-" + row["id"], "file": None})
            elif not chat_project_files.protected_media(user_id, row["media_id"]):
                rows.append(_pick(row, "id", "parent_id", "name", "source_section") | {"file": files.get(row["media_id"])})
        yield card | {"memory_on": own and memory.enabled(user_id, scope),
                      "memory": [] if not own or scope is None else memory.list_for(user_id, scope), "files": rows}


def _pages(table: str, user_id: int):
    """Строки раздела страницами по PAGE — курсором (created, id) последней строки, без OFFSET: у записей
    бывает одно время. Пустой раздел — одна пустая страница. Корзина (`trash.TABLES`) — мимо."""
    where, args = "", ()
    live = (LIVE if table in trash.TABLES else "") + _LIVE_MCP_RECORDS.get(table, "")
    while True:
        rows = state.DB.execute(f"SELECT * FROM {table} WHERE user_id = ?{live}{where} ORDER BY created, id LIMIT ?",
                                (user_id, *args, PAGE)).fetchall()
        if rows or not args:
            yield rows
        if len(rows) < PAGE:
            return
        where = " AND (created > ? OR (created = ? AND id > ?))"
        args = (rows[-1]["created"], rows[-1]["created"], rows[-1]["id"])


def _pick(row, *keys) -> dict:
    return {k: row[k] for k in keys}


def _images(user_id: int, rows: list, files: dict) -> list:
    return [_pick(r, "id", "kind", "model", "prompt", "size", "seed", "strength", "state", "detail", "created",
                  "finished")
            | {"chain": chains.of_image(user_id, r), "file": files.get(r["media_id"]),
               "source_file": files.get(r["source_media_id"]), "mask_file": files.get(r["mask_media_id"])}
            for r in rows]


def _mcp_pages(uid, query):
    after = (-1, "")
    while rows := state.DB.execute(
        f"SELECT * FROM ({query}) WHERE user_id = ? AND (created, id) > (?, ?)"
        " ORDER BY created, id LIMIT ?", (uid, *after, PAGE)).fetchall():
        yield rows
        after = (rows[-1]["created"], rows[-1]["id"])


def _videos(user_id: int, rows: list, files: dict) -> list:
    return [_pick(r, "id", "model", "prompt", "prompt_source", "seconds", "quality", "smooth", "seed", "state", "progress",
                  "detail", "created", "finished")
            | {"chain": chains.of_video(user_id, r), "file": files.get(r["media_id"]),
               "source_file": files.get(r["source_media_id"])}
            for r in rows]


def _transcripts(user_id: int, rows: list, files: dict) -> list:
    extra = {}
    if rows:
        placeholders = ",".join("?" for _ in rows)
        for row in state.DB.execute(
            "SELECT f.transcript_id, f.media_id, m.download_name FROM transcript_files f"
            " JOIN media m ON m.id = f.media_id AND m.user_id = f.user_id"
            f" WHERE f.user_id = ? AND f.transcript_id IN ({placeholders}) ORDER BY f.rowid",
            (user_id, *(r["id"] for r in rows))):
            if (file := files.get(row["media_id"])) is not None:
                extra.setdefault(row["transcript_id"], []).append({"name": row["download_name"], "file": file})
    return [_pick(r, "id", "model", "name", "duration", "speakers", "state", "detail", "created", "finished")
            | {"file": files.get(r["source_media_id"]), "listen_file": files.get(r["listen_media_id"]),
               "result_file": files.get(r["result_media_id"]),
                "edits": _maybe_json(r["edits"]), "files": extra.get(r["id"], [])}
            | ({"result": json.loads(r["legacy_result"])} if r["legacy_result"] is not None else {})
            for r in rows]


def _scans(user_id: int, rows: list, files: dict) -> list:
    """Документы распознавания со страницами (страницы — одним запросом на страницу выгрузки)."""
    pages: dict[str, list] = {}
    if rows:
        marks = ", ".join("?" * len(rows))
        for p in state.DB.execute(f"SELECT scan_id, n, state, text, recognized, detail, media_id FROM scan_pages"
                                  f" WHERE user_id = ? AND scan_id IN ({marks}) ORDER BY scan_id, n",
                                  (user_id, *(r["id"] for r in rows))):
            pages.setdefault(p["scan_id"], []).append(_pick(p, "n", "state", "text", "recognized", "detail")
                                                      | {"file": files.get(p["media_id"])})
    return [_pick(r, "id", "model", "name", "origin", "state", "detail", "created", "finished")
            | {"file": files.get(r["source_media_id"]), "pages": pages.get(r["id"], [])}
            for r in rows]


def _speeches(user_id: int, rows: list, files: dict) -> list:
    return [_pick(r, "id", "chat_id", "chat_created", "model", "voice", "voice_name", "text", "duration",
                  "state", "detail", "created", "finished")
            | {"file": files.get(r["media_id"])} for r in rows]


def _voices(user_id: int, rows: list, files: dict) -> list:
    samples: dict[str, list] = {}
    if rows:
        marks = ", ".join("?" * len(rows))
        for sample in state.DB.execute(f"SELECT * FROM voice_samples s WHERE user_id = ? AND voice_id IN ({marks})"
                                        f" AND {voices.LIVE} ORDER BY created, id", (user_id, *(r["id"] for r in rows))):
            samples.setdefault(sample["voice_id"], []).append(
                _pick(sample, "id", "ref_text", "duration", "created") | {"file": files.get(sample["media_id"])})
    return [_pick(r, "id", "name", "ref_text", "duration", "created") | {"file": files.get(r["media_id"])}
            | {"samples": samples.get(r["id"], [])}
            for r in rows]


def _translations(user_id: int, rows: list, files: dict) -> list:
    """Переводы с кусками (куски — одним запросом на страницу выгрузки; своего user_id у них нет — только
    записи из `rows`, а те — свои). Тексты кусков — только у снимка (блоки с рамками): у текста и файла исходник
    и перевод уже в записи, куски — номер, состояние и слова отказа."""
    parts: dict[str, list] = {}
    if rows:
        marks = ", ".join("?" * len(rows))
        for p in state.DB.execute(f"SELECT p.translation_id, t.kind = 'photo' AS photo, p.n, p.state, p.detail,"
                                  f" CASE WHEN t.kind = 'photo' THEN p.source END AS source,"
                                  f" CASE WHEN t.kind = 'photo' THEN p.text END AS text, p.box"
                                  f" FROM translation_parts p JOIN translations t ON t.id = p.translation_id"
                                  f" WHERE p.translation_id IN ({marks}) ORDER BY p.translation_id, p.n",
                                  tuple(r["id"] for r in rows)):
            part = (_pick(p, "n", "source", "text", "state", "detail") | {"box": _maybe_json(p["box"])} if p["photo"]
                    else _pick(p, "n", "state", "detail"))
            parts.setdefault(p["translation_id"], []).append(part)
    return [_pick(r, "id", "kind", "model", "name", "source_lang", "target_lang", "detected_lang", "result_lang",
                  "source", "text", "state", "detail", "created", "finished")
            | {"file": files.get(r["source_media_id"]), "parts": parts.get(r["id"], [])}
            for r in rows]


def _knowledge_bases(user_id: int, rows: list, files: dict) -> list:
    bases = {row["id"]: _pick(row, "id", "name", "created") | {"documents": []} for row in rows}
    if not bases:
        return []
    docs = {}
    for row in state.DB.execute("SELECT id, kb_id, name, chars, state, created FROM kb_documents"
                                " WHERE user_id = ? AND deleted IS NULL AND kb_id IN (SELECT value FROM json_each(?))"
                                " ORDER BY created, id", (user_id, json.dumps(list(bases)))):
        doc = docs[row["id"]] = _pick(row, "id", "name", "chars", "state", "created") | {"chunks": [], "original": False}
        bases[row["kb_id"]]["documents"].append(doc)
    for row in state.DB.execute("SELECT doc_id, n, text FROM kb_chunks WHERE doc_id IN (SELECT value FROM json_each(?))"
                                " ORDER BY doc_id, n", (json.dumps(list(docs)),)):
        docs[row["doc_id"]]["chunks"].append(_pick(row, "n", "text"))
    for doc in docs.values():
        pieces = doc["chunks"]
        length = sum(len(part["text"]) for part in pieces) - max(0, len(pieces) - 1) * knowledge.OVERLAP
        doc["extraction"] = ("unavailable" if not pieces else "complete" if length == doc["chars"]
                             and all(part["n"] == n for n, part in enumerate(pieces, 1)) else "partial")
    return list(bases.values())


def _code_chats(user_id: int, rows: list, files: dict) -> list:
    """Отметки студии о чатах Claude Code — без текста: он на компьютере."""
    return [_pick(r, "agent_id", "project", "session_id", "state", "created", "updated", "engine") for r in rows]


def _agent_events(user_id: int, rows: list, files: dict) -> list:
    """История подключений компьютеров (с именем компьютера на момент события); ключа устройства тут нет."""
    return [_pick(r, "id", "created", "kind", "agent_id", "agent_name", "device", "ip") for r in rows]


def _security_events(user_id: int, rows: list, files: dict) -> list:
    """Журнал безопасности учётки (security_log.py): входы, отпирания, сессии, ссылки — без секретов."""
    return [_pick(r, "id", "created", "kind", "detail", "device", "session", "ip", "count", "first") for r in rows]


#: раздел → (таблица и каталог страниц, сборщик страницы); чат — отдельно, по файлу на диалог
TABLES = {"photo": ("images", _images), "video": ("videos", _videos), "transcribe": ("transcripts", _transcripts),
          "ocr": ("scans", _scans), "speech": ("speeches", _speeches), "voices": ("voices", _voices),
          "translate": ("translations", _translations), "knowledge": ("knowledge_bases", _knowledge_bases),
          "code": ("code_chats", _code_chats),
          "agents": ("agent_events", _agent_events), "security": ("security_events", _security_events)}


def export_summary(user_id: int, selected: tuple[str, ...]) -> dict:
    counts = {"chat": state.DB.execute("SELECT count(*) FROM chats WHERE user_id = ? AND deleted IS NULL",
                                       (user_id,)).fetchone()[0]}
    for section, (table, _) in TABLES.items():
        live = (LIVE if table in trash.TABLES else "") + _LIVE_MCP_RECORDS.get(table, "")
        counts[section] = state.DB.execute(f"SELECT count(*) FROM {table} WHERE user_id = ?{live}", (user_id,)).fetchone()[0]
    for section, (_, gallery, _, _) in MCP_GALLERIES.items():
        counts[section] += state.DB.execute(f"SELECT count(*) FROM ({gallery}) WHERE user_id = ?", (user_id,)).fetchone()[0]
    trashed = sum(value["count"] for value in trash.storage(user_id, set(SECTIONS))["trash"].values())
    protected = state.DB.execute("SELECT count(*) FROM chats WHERE user_id = ? AND deleted IS NULL AND protected_used = 1",
                                 (user_id,)).fetchone()[0]
    tree = {"projects": 0, "folders": 0, "files": 0}
    for project in _chat_projects(user_id, {r[0]: True for r in state.DB.execute(
            "SELECT media_id FROM chat_project_files WHERE user_id=? AND media_id IS NOT NULL", (user_id,))}):
        tree["projects"] += 1
        for item in project["files"]:
            tree["files" if item["file"] else "folders"] += 1
    return {"counts": counts, "selected": list(selected), "trash": trashed, "protected_chats": protected, "tree": tree}


# ---- запись: JSON и суммы — в потоке ------------------------------------------------

def _json(value) -> bytes:
    return json.dumps(value, ensure_ascii=False, indent=1).encode("utf-8")


def _pack(value) -> tuple[bytes, int, str]:
    """Байты записи (JSON или готовые), CRC-32 и sha256 — в потоке: данные — уже словари, базы здесь нет."""
    data = value if isinstance(value, bytes) else _json(value)
    return data, zlib.crc32(data), hashlib.sha256(data).hexdigest()


def _release(user_id: int, mark: object) -> None:
    if RUNNING.get(user_id) is mark:
        del RUNNING[user_id]


class _Revoked(Exception):
    """Сессия выгрузки отозвана; не выдавать данные переиспользованного user_id."""


async def _stream(user_id: int, sections: tuple[str, ...], rows: list, mark: object, *, session_digest: str | None = None):
    out, now = media.ZipWriter(media.user_zone(user_id)), clock.NOW()
    watched = set()
    missing = set()

    class ExportFiles(dict):
        def get(self, key, default=None):
            if key is not None and not chat_project_files.protected_media(user_id, key):
                watched.add(key)
                if key not in self:
                    missing.add(key)
                return super().get(key, default)
            return default

    files = ExportFiles((r["id"], _file_name(r)) for r in rows)
    entries, counts = [], {}

    def check_session():
        if session_digest is None:
            return
        row, now = lock_policy.session(session_digest), clock.NOW()
        if (row is None or row["user_id"] != user_id or row["disabled"] or row["expires"] <= now
                or lock_policy.expired(row, now)):
            raise _Revoked()

    def check_media(ids):
        if any(chat_project_files.protected_media(user_id, mid) for mid in ids):
            raise _Revoked()

    async def record(name: str, value, listed: bool = True, chat_id: str | None = None,
                     source_ids: set[int] | None = None, section_table: str | None = None):
        """Заголовок записи и её данные — разными кусками: склейка — ещё одна копия страницы."""
        def check():
            check_session()
            check_media(watched)
            if source_ids:
                placeholders = ",".join("?" for _ in source_ids)
                if state.DB.execute(f"SELECT 1 FROM mcp_servers WHERE protected = 1 AND id IN ({placeholders})",
                                    tuple(source_ids)).fetchone():
                    raise _Revoked()
            if chat_id and not value.get("protected") and state.DB.execute(
                    "SELECT 1 FROM chats WHERE id = ? AND protected_used = 1", (chat_id,)).fetchone():
                raise _Revoked()
            if section_table and value:
                placeholders = ",".join("?" for _ in value)
                if state.DB.execute(f"SELECT 1 FROM {section_table} WHERE user_id = ? AND id IN ({placeholders})"
                                    f" AND {protected_policy.record_sql(section_table)}",
                                    (user_id, *(item["id"] for item in value))).fetchone():
                    raise _Revoked()

        data, crc, digest = await asyncio.to_thread(_pack, value)
        check()
        if listed:
            entries.append({"path": name, "sha256": digest})
        yield out.entry(name, now, crc, len(data))
        check()
        watched.clear()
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
            ids = [r["id"] for r in state.DB.execute("SELECT id FROM chats WHERE user_id = ? AND deleted IS NULL"
                                                     " ORDER BY created, id", (user_id,))]
            counts["chats"] = 0
            for chat_id in ids:
                chat = _chat(user_id, chat_id, files)
                if chat is not None:
                    counts["chats"] += 1
                    async for piece in record(f"chats/{chat_id}.json", chat, chat_id=chat_id):
                        yield piece
        for section, (name, collect) in TABLES.items():
            if section in sections:
                counts[name] = 0
                for n, page in enumerate(_pages(name, user_id), 1):
                    items = collect(user_id, page, files)
                    counts[name] += len(items)
                    section_table = name if name in _LIVE_MCP_RECORDS else None
                    async for piece in record(f"{name}/{n:04d}.json", items, section_table=section_table):
                        yield piece
        for section, (name, query, collect, columns) in MCP_GALLERIES.items():
            if section not in sections:
                continue
            counts[name] = 0
            for n, page in enumerate(_mcp_pages(user_id, query), 1):
                items = []
                sources = set()
                for row in page:
                    file = files.get(row["media_id"])
                    if row["media_id"] and file is None:
                        continue
                    item = collect(row) | {"file": file}
                    for column in columns[1:]:
                        reference = files.get(row[column])
                        item[column.removesuffix("_media_id") + "_file"] = reference
                        if reference is None:
                            item[column] = None
                    items.append(item)
                    sources.add(row["server_id"])
                counts[name] += len(items)
                async for piece in record(f"{name}/{n:04d}.json", items, source_ids=sources):
                    yield piece
        if "code" in sections:
            async for piece in record("code_chats/workspace.json", workspace.doc(user_id)):
                yield piece
        listed = []
        try:
            for row in rows:
                if chat_project_files.protected_media(user_id, row["id"]):
                    continue
                alive = state.DB.execute("SELECT rel_path FROM media WHERE id = ? AND user_id = ?",
                                         (row["id"], user_id)).fetchone()
                if alive is None:                              # строка ушла во время выгрузки
                    missing.add(row["id"])
                    continue
                try:
                    f, crc, size, digest = await asyncio.to_thread(
                        media.open_summed, state.CFG.media_dir / alive["rel_path"], CHUNK, True)
                except FileNotFoundError:
                    # каталога шары нет (отмонтировали) — OSError и обрыв, а не «missing» у всех остальных
                    await asyncio.to_thread(state.CFG.media_dir.stat)
                    missing.add(row["id"])
                    continue
                try:
                    check_session()
                    if chat_project_files.protected_media(user_id, row["id"]):
                        continue
                    if size != row["size"]:
                        missing.add(row["id"])
                        continue
                    yield out.entry(files[row["id"]], row["created"], crc, size)
                    left = size
                    while left > 0:
                        check_session()
                        block = await asyncio.to_thread(f.read, min(CHUNK, left))
                        check_session()
                        check_media((row["id"],))
                        if not block:
                            raise OSError("файл стал короче")
                        left -= len(block)
                        yield block
                finally:
                    f.close()
                listed.append({"path": files[row["id"]], "media_id": row["id"], "mime": row["mime"], "size": size,
                               "sha256": digest, "download_name": row["download_name"], "created": row["created"]})
        except OSError:
            log.warning("export: хранилище оборвало чтение")
            raise media.StorageError("хранилище оборвало чтение") from None
        counts["files"] = len(listed)
        manifest = {"format": "studio-export", "version": 1, "created": now, "schema": db.VERSION,
                    "user": user, "sections": list(sections),
                    "counts": counts, "files": listed, "entries": entries,
                    "missing": sorted(mid for mid in missing if not chat_project_files.protected_media(user_id, mid))}
        watched.update(item["media_id"] for item in listed)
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
    if not body.sections or any(s not in SECTIONS for s in body.sections):
        raise HTTPException(400, {"code": "invalid", "message": "выберите разделы выгрузки"})
    chosen = tuple(s for s in SECTIONS if s in body.sections)
    uid, now = request.state.user.id, clock.NOW()
    for token in [t for t, (_, _, at) in EXPORTS.items() if now - at > EXPORT_TTL_SEC]:
        del EXPORTS[token]
    rows = _media_rows(uid, chosen)
    if rows:
        await _share_ready()
    token = secrets.token_urlsafe(18)
    EXPORTS[token] = (uid, chosen, now)
    for old in [t for t, (owner, _, _) in EXPORTS.items() if owner == uid][:-EXPORT_KEEP]:
        del EXPORTS[old]
    return {"id": token, "files": len(rows), "bytes": sum(r["size"] for r in rows), "summary": export_summary(uid, chosen)}


async def _export_ready(uid: int, token: str) -> tuple:
    """Проверки загрузки по токену: свой и живой (404), шара (503), нет другой выгрузки (409, последней —
    без await после неё: возврат из сопрограммы цикл не уступает). Ответ — (разделы, строки файлов)."""
    held = EXPORTS.get(token)
    if held is None or held[0] != uid or clock.NOW() - held[2] > EXPORT_TTL_SEC:
        raise HTTPException(404, media.GONE)
    rows = _media_rows(uid, held[1])
    if rows:
        await _share_ready()
    if uid in RUNNING:
        raise HTTPException(409, BUSY)
    return held[1], rows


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
