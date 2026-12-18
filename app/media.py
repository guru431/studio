"""Файлы истории (картинки, ролики, документы) на шаре CIFS в `STUDIO_MEDIA_DIR` (спека, раздел 7.6).

- Путь `u{user_id}/{YYYY}/{MM}/{id}{ext}`, превью — `{id}.thumb.webp` рядом. Файл пишется во
  временный рядом и встаёт на место `os.replace`; строка `media` появляется только после файлов.
  Шара недоступна — `StorageError`, ни строки, ни временного файла.
- Путь без строки `media` не теряется: очередь удаления `purge` (без ссылки на учётку) держит пути
  файлов, которые не удалились (шара отказала), и файлов, которые пишутся сейчас (save_async,
  save_stream: отмена или остановка службы посреди записи оставили бы их без строки) — вставка
  строки снимает путь с очереди той же транзакцией. Очередь проходит purge(): при старте службы,
  раз в PURGE_SEC (start_purger) и при стирании истории; удаление записи (delete_async) убирает
  только свои пути и ждёт их не дольше DELETE_WAIT_SEC. Строка не встала — файлы удаляются тем же
  проходом по одному пути (в потоке).
- Поток записи не остановить: отмена ожидания (и срок SAVE_TIMEOUT_SEC — тогда StorageError «не
  отвечает») его не бросает — путь остаётся в SAVING, пока поток не кончит, и проход очереди
  уберёт записанное после.
- Объём своих файлов (usage) и очередь (waiting) — для «Хранилища» (`GET /api/me/storage`,
  account_profile.py): только из базы, без обхода шары.
- `GET /api/media/{id}` отдаёт только своё, с диапазонами: Safari на iPhone без `Range` ролик не
  играет. С диска читается только нужный кусок.
- Имена файлов и содержимое в журнал не пишутся: `download_name` — только в `Content-Disposition`.
- Выделенное в лентах — одним архивом: `POST /api/media/archives` (список телом) даёт токен,
  `GET /api/media/archives/<токен>` — ZIP без сжатия на лету, файлами с шары блоками CHUNK; CRC и
  размер записи — в её локальном заголовке (первым проходом по файлу), без дескриптора данных.
"""
import asyncio
import contextlib
import hashlib
import json
import logging
import os
import re
import secrets
import struct
import uuid
import zlib
from dataclasses import dataclass
from datetime import datetime, timezone
from io import BytesIO
from pathlib import Path
from typing import AsyncIterator
from zoneinfo import ZoneInfo
from urllib.parse import quote

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import Response, StreamingResponse
from PIL import Image
from pydantic import BaseModel
from starlette.concurrency import iterate_in_threadpool

import clock
import db
import lock_policy
import operations
import protected_policy
import state

THUMB_SIDE = 384
CHUNK = 64 << 10
PURGE_SEC = 300
#: Сколько запрос ждёт записи на шару (save_async целиком, у save_stream — каждый шаг в потоке).
#: Зависшая CIFS иначе держала бы запрос до таймаута Apache (ProxyPass timeout=150) и пользователь
#: видел бы 502 вместо слов службы. Правка фото пишет два файла подряд (исходник и маску): 2×45 = 90 с
#: оставляют ~60 с на чтение тела и разбор фото. Сверяет test_deploy.
SAVE_TIMEOUT_SEC = 45
LARGE_UPLOAD_MAX = 1 << 30                   # streaming source files for transcripts and project folders
WEB_PREVIEW_MAX = 2 << 20                     # bytes accepted by the isolated HTML and SVG viewer
STALLED = "не удалось сохранить файл: хранилище не отвечает"
#: Сколько «Удалить» ждёт удаления своих файлов: строки уже нет, путь в очереди — дальше ответ не ждёт шару.
DELETE_WAIT_SEC = 5
RANGE_RE = re.compile(r"bytes=(\d*)-(\d*)")
UNSATISFIABLE = "unsatisfiable"     # byte_range: одиночный диапазон вне файла — 416
DOCX = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
#: виды файлов «Хранилища» в «Прочем» (usage): по началу mime; документы — ещё PDF, DOCX и JSON итогов расшифровки
KINDS = ("image", "video", "audio", "document", "other")
EXT = {"image/png": ".png", "image/jpeg": ".jpg", "image/webp": ".webp", "image/gif": ".gif",
       "video/mp4": ".mp4", "application/pdf": ".pdf", "text/plain": ".txt", "text/markdown": ".md",
       DOCX: ".docx",
       "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet": ".xlsx",
       "application/vnd.openxmlformats-officedocument.presentationml.presentation": ".pptx",
       "application/epub+zip": ".epub",
       "audio/mpeg": ".mp3", "audio/mp4": ".m4a", "audio/x-m4a": ".m4a", "audio/wav": ".wav", "audio/x-wav": ".wav",
       "audio/ogg": ".ogg", "audio/webm": ".webm", "audio/flac": ".flac", "audio/aac": ".aac", "video/webm": ".webm",
       "video/quicktime": ".mov", "application/json": ".json"}
GONE = {"code": "gone", "message": "файла нет"}
#: Архив выделенного: не больше ARCHIVE_MAX файлов, список живёт ARCHIVE_TTL_SEC (повторный GET в
#: срок — можно: браузер повторяет загрузку), живых списков у пользователя — не больше ARCHIVE_KEEP.
ARCHIVE_MAX = 1000
ARCHIVE_TTL_SEC = 600
ARCHIVE_KEEP = 5
#: размер записи или смещение от этого — поля ZIP64 (тесты понижают, чтобы пройти эту ветку)
ZIP64_AT = 0xFFFFFFFF
HEX = re.compile(r"[0-9a-f]{32}")
#: токен → (user_id, media id по порядку, время создания); в памяти службы, как задания
ARCHIVES: dict[str, tuple[int, list[str], float]] = {}

log = logging.getLogger("studio")
router = APIRouter(prefix="/api")


class StorageError(Exception):
    def __init__(self, message: str = "не удалось сохранить файл: хранилище недоступно"):
        super().__init__(message)


class TooBig(StorageError):
    """Поток длиннее предела save_stream: файла нет."""


# ---- запись ----------------------------------------------------------------

def _plan(user_id: int, mime: str) -> tuple[str, str]:
    """(id, rel_path) нового файла; дата каталога — по clock.NOW() в UTC."""
    media_id = uuid.uuid4().hex
    day = datetime.fromtimestamp(clock.NOW(), timezone.utc)
    return media_id, f"u{user_id}/{day:%Y}/{day:%m}/{media_id}{EXT.get(mime, '.bin')}"


def _thumb_of(full: Path, media_id: str) -> Path:
    return full.with_name(f"{media_id}.thumb.webp")


def _tmp(target: Path) -> Path:
    return target.with_name(f".{target.name}.tmp")


def _discard(*paths: Path) -> None:
    for p in paths:
        try:
            p.unlink(missing_ok=True)
        except OSError:
            pass


def _thumbnail(data: bytes) -> bytes | None:
    """WebP с длинной стороной ≤ THUMB_SIDE; не картинка — None (файл сохранится без превью)."""
    try:
        with Image.open(BytesIO(data)) as img:
            img.thumbnail((THUMB_SIDE, THUMB_SIDE))
            if img.mode not in ("RGB", "RGBA"):
                img = img.convert("RGBA" if "A" in img.getbands() or "transparency" in img.info else "RGB")
            out = BytesIO()
            img.save(out, "WEBP", quality=80)
            return out.getvalue()
    except (OSError, ValueError, Image.DecompressionBombError):
        return None


def _insert(media_id: str, user_id: int, rel: str, mime: str, size: int, has_thumb: bool,
            download_name: str) -> None:
    """Строка media и снятие её пути с очереди удаления — одной транзакцией. Не встала — путь
    остаётся в очереди (у save — встаёт в неё): файлы удаляет не цикл событий, а проход очереди."""
    state.DB.execute("BEGIN")
    try:
        operations.check(user_id)
        state.DB.execute("INSERT INTO media(id, user_id, rel_path, mime, size, has_thumb, download_name, created)"
                         " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                         (media_id, user_id, rel, mime, size, int(has_thumb), download_name, clock.NOW()))
        state.DB.execute("DELETE FROM purge WHERE media_id = ?", (media_id,))
        state.DB.execute("COMMIT")
    except BaseException:
        state.DB.execute("ROLLBACK")
        queue(user_id, [(media_id, rel)])
        raise


async def _insert_or_purge(media_id: str, user_id: int, rel: str, *row) -> str:
    """_insert с цикла событий; строка не встала — файлы её пути сразу, в потоке (_purge)."""
    try:
        _insert(media_id, user_id, rel, *row)
    except BaseException:
        await _purge([(media_id, rel)])
        raise
    return media_id


def _release_when_done(media_id: str, task: asyncio.Future) -> None:
    """Снять путь с SAVING, когда запись в потоке кончится (сейчас или после отмены и срока)."""
    if task.done():
        SAVING.discard(media_id)
    else:
        task.add_done_callback(lambda _: SAVING.discard(media_id))


def _storage_failed(user_id: int, e: OSError) -> StorageError:
    log.warning("media пользователя %d: запись не удалась (%s)", user_id, type(e).__name__)
    return StorageError()


@dataclass(frozen=True)
class Written:
    """Файлы на шаре без строки media: итог write(), строку ставит insert()."""
    id: str
    user_id: int
    rel: str
    mime: str
    size: int
    has_thumb: bool
    download_name: str


def write(user_id: int, data: bytes, mime: str, download_name: str, *, thumb: bool = False,
          plan: tuple[str, str] | None = None) -> Written:
    """Файл и превью (Pillow и запись на шару) без базы — можно в asyncio.to_thread. База — нет:
    одно соединение SQLite общее, вставка из потока попала бы в чужую транзакцию запроса.
    plan — (id, rel_path) из _plan, уже поставленный в очередь удаления (save_async)."""
    media_id, rel = plan or _plan(user_id, mime)
    full = state.CFG.media_dir / rel
    small = _thumbnail(data) if thumb else None
    parts = [(full, data)] + ([(_thumb_of(full, media_id), small)] if small is not None else [])
    try:
        full.parent.mkdir(parents=True, exist_ok=True)
        for target, body in parts:
            _tmp(target).write_bytes(body)
            os.replace(_tmp(target), target)
    except OSError as e:
        _discard(*(p for target, _ in parts for p in (_tmp(target), target)))
        raise _storage_failed(user_id, e) from None
    return Written(media_id, user_id, rel, mime, len(data), small is not None, download_name)


def insert(written: Written) -> str:
    """Строка media записанных файлов — с цикла событий (или из синхронного кода), не из потока."""
    w = written
    _insert(w.id, w.user_id, w.rel, w.mime, w.size, w.has_thumb, w.download_name)
    return w.id


def save(user_id: int, data: bytes, mime: str, download_name: str, *, thumb: bool = False) -> str:
    """write и insert подряд — для синхронного кода; из async — save_async."""
    return insert(write(user_id, data, mime, download_name, thumb=thumb))


async def save_async(user_id: int, data: bytes, mime: str, download_name: str, *, thumb: bool = False) -> str:
    """Как save: файлы — в потоке, строка — здесь, на цикле событий. Отмена ожидания и срок
    SAVE_TIMEOUT_SEC поток не останавливают, и он допишет файлы, до строки которых дело уже не
    дойдёт: поэтому путь заранее стоит в очереди удаления (снимает его insert), а проход purge его
    не трогает, пока поток пишет."""
    plan = _plan(user_id, mime)
    queue(user_id, [plan])
    SAVING.add(plan[0])
    task = asyncio.ensure_future(asyncio.to_thread(write, user_id, data, mime, download_name, thumb=thumb, plan=plan))
    WRITERS.add(task)
    task.add_done_callback(WRITERS.discard)
    try:
        written = await asyncio.wait_for(asyncio.shield(task), SAVE_TIMEOUT_SEC)
    except TimeoutError:
        log.warning("media пользователя %d: хранилище не ответило за %d с", user_id, SAVE_TIMEOUT_SEC)
        raise StorageError(STALLED) from None
    finally:
        _release_when_done(plan[0], task)
    w = written
    return await _insert_or_purge(w.id, w.user_id, w.rel, w.mime, w.size, w.has_thumb, w.download_name)


def _drop(out, *paths: Path) -> None:
    """Закрыть недописанный файл и убрать его — в потоке: close ждёт идущую запись."""
    if out is not None:
        try:
            out.close()
        except OSError:
            pass
    _discard(*paths)


async def _stream(full: Path, chunks: AsyncIterator[bytes], max_bytes: int, stalled: asyncio.Future) -> int:
    """Тело save_stream — отдельной задачей: поток во временный файл и на место; отказ или отмена —
    ни временного, ни итогового файла. Шаг в потоке ждётся до конца и при отмене (отмена выходит
    наружу после него: иначе уборка обогнала бы перенос файла на место); шаг дольше
    SAVE_TIMEOUT_SEC отмечает stalled — save_stream ответит, не дожидаясь."""
    async def step(fn, *args, **kwargs):
        fut = asyncio.ensure_future(asyncio.to_thread(fn, *args, **kwargs))
        try:
            done, _ = await asyncio.wait({fut}, timeout=SAVE_TIMEOUT_SEC)
            if not done:
                if not stalled.done():
                    stalled.set_result(None)
                await asyncio.wait({fut})
        except asyncio.CancelledError:
            await asyncio.wait({fut})
            raise
        return fut.result()

    tmp, size, out = _tmp(full), 0, None

    def opened():
        nonlocal out
        out = open(tmp, "wb")                    # в потоке: и отменённый шаг оставит, что закрыть

    try:
        await step(full.parent.mkdir, parents=True, exist_ok=True)
        await step(opened)
        async for chunk in chunks:
            size += len(chunk)
            if size > max_bytes:
                raise TooBig("файл больше предела")
            await step(out.write, chunk)
        await step(out.close)
        await step(os.replace, tmp, full)
    except BaseException:
        await step(_drop, out, tmp, full)
        raise
    return size


async def save_stream(user_id: int, chunks: AsyncIterator[bytes], mime: str, download_name: str,
                      max_bytes: int) -> str:
    """Как save, но потоком и без превью (ролики); больше max_bytes — StorageError, файла нет.
    Путь — в очереди удаления, пока строки нет, и в SAVING, пока запись не кончилась (как у
    save_async): запись — одной задачей (_stream) под защитой от отмены. Отмена ожидания и шаг
    дольше SAVE_TIMEOUT_SEC отменяют задачу: она доделывает шаг в потоке, убирает свои файлы и
    только тогда снимает путь с SAVING."""
    media_id, rel = _plan(user_id, mime)
    queue(user_id, [(media_id, rel)])
    SAVING.add(media_id)
    stalled = asyncio.get_running_loop().create_future()
    task = asyncio.ensure_future(_stream(state.CFG.media_dir / rel, chunks, max_bytes, stalled))
    WRITERS.add(task)
    task.add_done_callback(WRITERS.discard)
    try:
        await asyncio.wait({task, stalled}, return_when=asyncio.FIRST_COMPLETED)
        if not task.done():
            log.warning("media пользователя %d: хранилище не ответило за %d с", user_id, SAVE_TIMEOUT_SEC)
            raise StorageError(STALLED)
        size = task.result()
    except OSError as e:
        raise _storage_failed(user_id, e) from None
    finally:
        task.cancel()                            # уже кончилась — ничего; иначе — остановится после шага
        _release_when_done(media_id, task)
    return await _insert_or_purge(media_id, user_id, rel, mime, size, False, download_name)


# ---- чтение и удаление -----------------------------------------------------

def _row(user_id: int, media_id: str):
    lock_policy.require_media(user_id, media_id)
    row = state.DB.execute("SELECT id, rel_path, mime, has_thumb, download_name FROM media"
                           " WHERE id = ? AND user_id = ?", (media_id, user_id)).fetchone()
    if row is None:
        raise HTTPException(404, GONE)
    return row


def _file(row, thumb: bool) -> Path:
    full = state.CFG.media_dir / row["rel_path"]
    return _thumb_of(full, row["id"]) if thumb and row["has_thumb"] else full


def path(user_id: int, media_id: str, thumb: bool = False) -> Path:
    """Путь своего файла (превью — если есть, иначе оригинал); чужой или неизвестный — 404 gone."""
    return _file(_row(user_id, media_id), thumb)


def _remove(media_id: str, rel_path: str) -> None:
    """Файл и превью, и их временные (запись оборвалась); нет файла — не ошибка, прочая OSError —
    наружу. Без базы — для asyncio.to_thread."""
    full = state.CFG.media_dir / rel_path
    thumb = _thumb_of(full, media_id)
    for p in (full, thumb, _tmp(full), _tmp(thumb)):
        p.unlink(missing_ok=True)


def remove_files(rows) -> list:
    """Файлы многих строк media `(id, rel_path)` одним вызовом в asyncio.to_thread (стирание
    истории, очередь удаления); базы не касается. Возвращает строки, чьи файлы не удалились."""
    failed = []
    for media_id, rel_path in rows:
        try:
            _remove(media_id, rel_path)
        except OSError:
            failed.append((media_id, rel_path))
    return failed


# ---- очередь удаления ------------------------------------------------------

#: id media, чьи файлы сейчас пишет поток save_async / save_stream: путь уже в очереди, но проход
#: purge его не трогает, пока запись не кончилась (строку вставят — путь уйдёт из очереди)
SAVING: set[str] = set()


def queue(user_id: int, rows) -> None:
    """Пути `(id, rel_path)` — в очередь удаления; с цикла событий (внутри транзакции зовущего — тоже)."""
    state.DB.executemany("INSERT OR IGNORE INTO purge(media_id, user_id, rel_path, queued) VALUES (?, ?, ?, ?)",
                         [(media_id, user_id, rel, clock.NOW()) for media_id, rel in rows])


async def _purge(rows: list) -> None:
    """Файлы путей очереди — в потоке; удалённые снимаются с очереди, прочие ждут следующего прохода."""
    failed = {media_id for media_id, _ in await asyncio.to_thread(remove_files, rows)}
    state.DB.executemany("DELETE FROM purge WHERE media_id = ?", [(m,) for m, _ in rows if m not in failed])
    state.DB.executemany("UPDATE purge SET tries = tries + 1 WHERE media_id = ?", [(m,) for m in failed])
    if failed:
        log.warning("очередь удаления: не удалилось файлов — %d", len(failed))


async def purge(user_id: int | None = None) -> None:
    """Проход очереди удаления — вся (start_purger) или одного пользователя (стирание его истории);
    пути, которые ещё пишутся (SAVING), пропускаются."""
    where, args = ("WHERE user_id = ?", (user_id,)) if user_id is not None else ("", ())
    rows = [(r["media_id"], r["rel_path"]) for r in
            state.DB.execute(f"SELECT media_id, rel_path FROM purge {where}", args) if r["media_id"] not in SAVING]
    if rows:
        await _purge(rows)


def waiting(user_id: int | None = None) -> tuple[int, float | None]:
    """Очередь удаления пользователя или вся (панель — только числом): сколько путей ждут и когда
    встал самый старый; пути, которые пишутся сейчас (SAVING), не в счёт."""
    # счёт — в SQLite: после долгого простоя шары очередь — тысячи путей, а SAVING — единицы
    saving = list(SAVING)
    conds, args = (["user_id = ?"], [user_id]) if user_id is not None else ([], [])
    if saving:
        conds.append(f"media_id NOT IN ({', '.join('?' * len(saving))})")
        args += saving
    where = f"WHERE {' AND '.join(conds)}" if conds else ""
    count, oldest = state.DB.execute(f"SELECT COUNT(*), MIN(queued) FROM purge {where}", args).fetchone()
    return count, oldest


def pending(user_id: int) -> int:
    """Сколько файлов пользователя ждут в очереди удаления (кроме тех, что пишутся сейчас)."""
    return waiting(user_id)[0]


def usage(user_id: int) -> dict:
    """Свои файлы по видам KINDS — из строк media (размер оригинала, превью не в счёт), шару не трогает."""
    found = {r["kind"]: (r["files"], r["bytes"]) for r in state.DB.execute(
        "SELECT CASE WHEN mime LIKE 'image/%' THEN 'image' WHEN mime LIKE 'video/%' THEN 'video'"
        " WHEN mime LIKE 'audio/%' THEN 'audio'"
        " WHEN mime LIKE 'text/%' OR mime IN ('application/pdf', 'application/json', ?) THEN 'document'"
        " ELSE 'other' END AS kind, COUNT(*) AS files, SUM(size) AS bytes FROM media WHERE user_id = ?"
        " GROUP BY kind", (DOCX, user_id))}
    kinds = [{"kind": k, "files": found.get(k, (0, 0))[0], "bytes": found.get(k, (0, 0))[1]} for k in KINDS]
    return {"kinds": kinds, "total": {"files": sum(k["files"] for k in kinds), "bytes": sum(k["bytes"] for k in kinds)}}


async def _purge_loop() -> None:
    while True:
        try:
            await purge()
            if orphans_due():
                await sweep_orphans()
        except Exception as e:                    # noqa: BLE001 — очередь не должна вставать
            log.warning("очередь удаления: сбой прохода (%s)", type(e).__name__)
        await clock.SLEEP(PURGE_SEC)


def start_purger() -> asyncio.Task:
    """Первый проход — сразу: при старте службы доудаляется оставшееся от прошлой (в том числе
    недописанное до остановки)."""
    return asyncio.create_task(_purge_loop())


def alive(user_id: int, media_id: str) -> bool:
    """Строка media есть (удаление снимает её до того, как ждать шару). С цикла событий — сразу перед
    INSERT строки, которая на неё сошлётся, без await между ними."""
    return state.DB.execute(
        "SELECT 1 FROM media WHERE id = ? AND user_id = ?", (media_id, user_id)).fetchone() is not None


#: Все столбцы схемы с id файла media: запись с таким id держит файл (referenced, sweep_orphans). Новый
#: столбец `*media_id` без строки здесь роняет test_media_orphans; на базе с незнакомым столбцом (код откатили
#: после шага схемы новее) чистка «сирот» не идёт вовсе. JSON-снимки (`images.chain`, `videos.chain`,
#: `chat_shares.snapshot`) файлов не держат: цепочка показывает пропавший шаг «удалён», а файлы снимка
#: «Поделиться» — строки `chat_share_files`.
REFERENCES = {
    "images": ("media_id", "source_media_id", "mask_media_id"),
    "videos": ("media_id", "source_media_id"),
    "attachments": ("media_id",),
    "chat_media": ("media_id",),                # звук и видео диалога для MCP
    "chat_project_files": ("media_id",),
    "project_file_trash": ("media_id",),
    "transcripts": ("source_media_id", "result_media_id", "listen_media_id"),
    "voices": ("media_id",),
    "voice_samples": ("media_id",),
    "speeches": ("media_id", "previous_media_id"),
    "scans": ("source_media_id",),
    "scan_pages": ("media_id",),
    "translations": ("source_media_id",),
    "mcp_section_files": ("media_id",),
    "transcript_files": ("media_id",),
    "mcp_gallery_trash": ("media_id", "source_media_id"),
    "chat_share_files": ("media_id",),          # своего user_id нет — владелец у chat_shares
}
#: `*media_id`, которые не ссылки: очередь удаления держит путь файла, чьей строки уже нет; загрузка на MCP
#: ссылается на строку `chat_media`, а не на файл
NOT_REFERENCES = {("project_index_failures", "media_id"), ("purge", "media_id"), ("mcp_media_uploads", "chat_media_id"),
                  ("protected_chat_media", "media_id"), ("chat_result_media", "media_id")}  # отметки происхождения не удерживают файл на диске


def _owned(table: str, columns: tuple) -> str:
    """Подзапрос «есть запись пользователя с этим id в столбцах таблицы»: параметры — user_id, media_id."""
    if table == "chat_share_files":
        return ("SELECT 1 FROM chat_share_files f JOIN chat_shares s ON s.id = f.share_id"
                " WHERE s.user_id = ? AND f.media_id = ?")
    return f"SELECT 1 FROM {table} WHERE user_id = ? AND ? IN ({', '.join(columns)})"


_REFERENCED = " UNION ALL ".join(_owned(t, c) for t, c in REFERENCES.items()) + " LIMIT 1"


def referenced(user_id: int, media_id: str) -> bool:
    """На файл ссылается запись истории — картинка (итог, исходник, маска), ролик, вложение или медиа чата,
    расшифровка (запись, итог), голос, озвучка, документ распознавания (исходник) или его страница,
    перевод (исходный файл или снимок), снимок «Поделиться» (REFERENCES): удаление другой записи его не трогает."""
    return state.DB.execute(_REFERENCED, (user_id, media_id) * len(REFERENCES)).fetchone() is not None


# ---- чистка «сирот» (идея 2026-11-09) ----------------------------------------

#: Строка media без записи истории (запрос оборвала остановка службы между сохранением файла и записью):
#: старше ORPHAN_AGE_SEC — запись к ней уже не придёт. Проход — раз в ORPHAN_EVERY_SEC (отметка — в settings
#: `orphans`, переживает перезапуски), не больше ORPHAN_BATCH строк; пути — в очередь удаления.
ORPHAN_AGE_SEC = 86400
ORPHAN_EVERY_SEC = 86400
ORPHAN_BATCH = 1000


def _unknown_references() -> list[str]:
    """Столбцы `*media_id` базы, которых нет в REFERENCES и NOT_REFERENCES (база новее кода)."""
    known = {(t, c) for t, cols in REFERENCES.items() for c in cols} | NOT_REFERENCES
    return sorted(f"{t}.{c}" for t, c in state.DB.execute(
        "SELECT m.name, p.name FROM sqlite_master m JOIN pragma_table_info(m.name) p"
        " WHERE m.type = 'table' AND p.name LIKE '%media\\_id' ESCAPE '\\'") if (t, c) not in known)


def orphans() -> dict | None:
    """Итог последнего прохода `{at, found}` (для панели; found null — пропущен) или None — прохода ещё не было."""
    row = state.DB.execute("SELECT value FROM settings WHERE key = 'orphans'").fetchone()
    return json.loads(row["value"]) if row else None


def orphans_due() -> bool:
    last = orphans()
    return last is None or clock.NOW() - last["at"] >= ORPHAN_EVERY_SEC


async def sweep_orphans() -> int | None:
    """Строки media старше ORPHAN_AGE_SEC, на которые не ссылается ни одна запись (REFERENCES), — в очередь
    удаления, как delete_async: строка и путь — одной транзакцией без await, файлы — в потоке. Итог — число
    найденных; None — проход не шёл: в базе есть незнакомые ссылки на файлы или она новее кода — удалять
    по неполному списку значило бы терять файлы. В журнал — только числа."""
    unknown = _unknown_references()
    newer = state.DB.execute("PRAGMA user_version").fetchone()[0] > db.VERSION
    if unknown or newer:
        _record_orphans(None)
        log.warning("чистка файлов: пропущена — в базе незнакомые ссылки на файлы (%d)", len(unknown))
        return None
    held = " UNION ".join(f"SELECT {c} AS ref FROM {t}" for t, cols in REFERENCES.items() for c in cols)
    state.DB.execute("BEGIN")
    try:
        # NOT IN по списку с NULL не находит ничего: NULL отсеяны
        rows = [r for r in state.DB.execute(
            f"SELECT id, user_id, rel_path FROM media WHERE created < ? AND id NOT IN"
            f" (SELECT ref FROM ({held}) WHERE ref IS NOT NULL) ORDER BY created LIMIT ?",
            (clock.NOW() - ORPHAN_AGE_SEC, ORPHAN_BATCH)) if r["id"] not in SAVING]
        for r in rows:
            queue(r["user_id"], [(r["id"], r["rel_path"])])
        state.DB.executemany("DELETE FROM media WHERE id = ?", [(r["id"],) for r in rows])
        _record_orphans(len(rows))
        state.DB.execute("COMMIT")
    except BaseException:
        state.DB.execute("ROLLBACK")
        raise
    if rows:
        log.info("чистка файлов: без записи истории — %d", len(rows))
        await _purge([(r["id"], r["rel_path"]) for r in rows])
    return len(rows)


def _record_orphans(found: "int | None") -> None:
    """Отметка прохода; found None — проход пропущен (база с незнакомыми ссылками), панель так и скажет."""
    state.DB.execute("INSERT OR REPLACE INTO settings(key, value) VALUES ('orphans', ?)",
                     (json.dumps({"at": clock.NOW(), "found": found}),))


#: удаления файлов, которых delete_async не дождался за DELETE_WAIT_SEC (шара зависла): пока такое идёт,
#: следующие удаления не занимают ещё поток пула to_thread — их пути ждут проход очереди
REMOVING: set[asyncio.Task] = set()
WRITERS: set[asyncio.Task] = set()


async def settle():
    if pending := REMOVING | WRITERS:
        await asyncio.wait(pending, timeout=5)


async def delete_async(user_id: int, media_id: str, *, video_attempt: str | None = None) -> None:
    """Строка уходит сразу, её путь — в очередь удаления (одной транзакцией, до всякого await):
    новое задание исходником файл уже не возьмёт (alive), а путь не потеряется. Файлы своей строки —
    в потоке, ответ ждёт их не дольше DELETE_WAIT_SEC; не удалились или не дождались — доудалит
    проход очереди, не ошибка. Прежние отказы очереди этот вызов не трогает. Нет файла или строки —
    тоже не ошибка."""
    row = state.DB.execute("SELECT id, rel_path FROM media WHERE id = ? AND user_id = ?",
                           (media_id, user_id)).fetchone()
    if row is None:
        return
    rows = [(row["id"], row["rel_path"])]
    state.DB.execute("BEGIN")
    try:
        if video_attempt is not None:
            state.DB.execute("DELETE FROM videos WHERE id=? AND user_id=? AND gateway_id IS NULL "
                             "AND state IN ('queued','in_progress')", (video_attempt, user_id))
            if referenced(user_id, media_id):
                state.DB.execute("COMMIT")
                return
        queue(user_id, rows)
        state.DB.execute("DELETE FROM media WHERE id = ? AND user_id = ?", (media_id, user_id))
        state.DB.execute("COMMIT")
    except BaseException:
        state.DB.execute("ROLLBACK")
        raise
    if REMOVING:                    # шара висит на прежнем удалении: путь ждёт проход очереди
        return
    task = asyncio.ensure_future(_purge(rows))
    try:
        await asyncio.wait_for(asyncio.shield(task), DELETE_WAIT_SEC)
    except TimeoutError:
        REMOVING.add(task)
        task.add_done_callback(REMOVING.discard)
        log.warning("удаление файлов: хранилище не ответило за %d с — доудалит очередь", DELETE_WAIT_SEC)


def byte_range(header: str, size: int) -> "tuple[int, int] | str | None":
    """Один диапазон `bytes=a-b`, `a-` или `-n` → (начало, конец включительно); UNSATISFIABLE — 416
    (начало за концом файла, `-0`, `-n` у пустого файла). None — заголовок не наш одиночный диапазон (несколько диапазонов,
    другая единица, `5-1`, мусор): его не замечают, ответ — файл целиком (RFC 9110 §14.2)."""
    match = RANGE_RE.fullmatch(header.strip())
    if match is None or match.groups() == ("", ""):
        return None
    first, last = match.groups()
    # Unsupported bounds are ignored, like multi-range requests. Keep integer parsing bounded
    # even when the header fits the HTTP server's limit but exceeds Python's digit limit.
    if len(first) > 20 or len(last) > 20:
        return None
    if first == "":
        if int(last) == 0 or size == 0:          # у пустого файла нет ни байта: (0, -1) — не диапазон
            return UNSATISFIABLE
        return max(0, size - int(last)), size - 1
    start, end = int(first), int(last) if last else size - 1
    if last and end < start:
        return None
    if start >= size:
        return UNSATISFIABLE
    return start, min(end, size - 1)


def disposition(name: str) -> str:
    """ASCII-замена в `filename` (без кавычек, `\\` и управляющих), полное имя — в `filename*` (RFC 5987)."""
    plain = "".join(ch if " " <= ch <= "~" and ch not in '"\\' else "_" for ch in name) or "file"
    header = f'attachment; filename="{plain}"'
    if plain != name:
        header += f"; filename*=UTF-8''{quote(name, safe='')}"
    return header


def _read(file: Path, start: int, length: int, opener=None):
    """Кусок файла блоками CHUNK; Starlette крутит обычный генератор в пуле потоков."""
    with (opener(file) if opener else open(file, "rb")) as f:
        f.seek(start)
        while length > 0:
            block = f.read(min(CHUNK, length))
            if not block:
                return
            length -= len(block)
            yield block


async def checked_chunks(reader, live):
    try:
        while block := await asyncio.to_thread(next, reader, b""):
            if not live():
                return
            yield block
    finally:
        await asyncio.to_thread(reader.close)


# ---- архив выделенного ---------------------------------------------------------

class ArchiveIn(BaseModel):
    media_ids: list[str]


def _archive_rows(user_id: int, ids: list[str]) -> list:
    """Свои строки media из ids в их порядке; чужих и неизвестных нет."""
    marks = ",".join("?" * len(ids))
    found = {row["id"]: row for row in state.DB.execute(
        f"SELECT id, rel_path, download_name, created FROM media WHERE user_id = ? AND id IN ({marks})",
        (user_id, *ids))}
    return [found[i] for i in ids if i in found]


async def _archive_ready(user_id: int, ids: list[str]) -> list:
    """Строки архива; ни одной — 404, шара не отвечает (stat первого файла) или не смонтирована (нет
    первого файла и каталога шары) — 503."""
    rows = _archive_rows(user_id, ids)
    if not rows:
        raise HTTPException(404, GONE)
    protected_policy.require_media(user_id, False, *(r["id"] for r in rows))
    try:
        try:
            await asyncio.to_thread((state.CFG.media_dir / rows[0]["rel_path"]).stat)
        except FileNotFoundError:
            await asyncio.to_thread(state.CFG.media_dir.stat)
    except OSError:
        log.warning("archive: хранилище недоступно")
        raise HTTPException(503, {"code": "storage", "message": "хранилище недоступно"}) from None
    return rows


def _safe_name(name: str) -> str:
    """Имя внутри архива: без `/`, `\\` и управляющих, без ведущих точек (одним «_»), пустое — file."""
    plain = "".join("_" if ch in "/\\" or ch < " " or ch == "\x7f" else ch for ch in name)
    if plain.startswith("."):
        plain = "_" + plain.lstrip(".")
    return plain or "file"


def _entry_names(rows) -> list[str]:
    """download_name строк; совпавшие (без учёта регистра — Windows) — `-2`, `-3` перед расширением."""
    taken, names = set(), []
    for row in rows:
        name = _safe_name(row["download_name"])
        stem, dot, ext = name.rpartition(".")
        if not dot or not stem:
            stem, dot, ext = name, "", ""
        candidate, n = name, 1
        while candidate.lower() in taken:
            n += 1
            candidate = f"{stem}-{n}{dot}{ext}"
        taken.add(candidate.lower())
        names.append(candidate)
    return names


def open_summed(file: Path, chunk: int = CHUNK, sha: bool = False, *, opener=None):
    """Файл открытым, CRC-32, размер и sha256 (`sha`, иначе None) — первым проходом: заголовок записи ZIP
    уходит раньше её данных. Данные вызывающий читает с того же дескриптора (он уже в начале) и сам
    закрывает: второе открытие файла, удалённого между проходами, оборвало бы весь архив, а удалённый
    открытый файл на Linux читается. Общий у архива выделенного (_zip) и выгрузки истории (takeout.py)."""
    crc = size = 0
    digest = hashlib.sha256() if sha else None
    with contextlib.ExitStack() as stack:
        f = stack.enter_context(opener(file) if opener else open(file, "rb"))
        while block := f.read(chunk):
            crc = zlib.crc32(block, crc)
            if digest is not None:
                digest.update(block)
            size += len(block)
        f.seek(0)
        stack.pop_all()                                    # сбой до этого места — файл закрыт
    return f, crc, size, digest.hexdigest() if digest is not None else None


def user_zone(user_id: int) -> ZoneInfo:
    """Пояс учётки (`users.timezone`): часы процесса в контейнере — UTC, а лента показывает время учётки."""
    return ZoneInfo(state.DB.execute("SELECT timezone FROM users WHERE id = ?", (user_id,)).fetchone()[0])


def _dos_time(created: float, zone: ZoneInfo) -> tuple[int, int]:
    if created <= datetime(1980, 1, 1, tzinfo=zone).timestamp():
        return 0, 33
    if created >= datetime(2108, 1, 1, tzinfo=zone).timestamp():
        return (23 << 11) | (59 << 5) | 29, (127 << 9) | (12 << 5) | 31
    t = datetime.fromtimestamp(created, zone)
    return (t.hour << 11 | t.minute << 5 | t.second // 2,
            (t.year - 1980) << 9 | t.month << 5 | t.day)


def _zip_entry(name: bytes, flags: int, dos: tuple[int, int], crc: int, size: int, offset: int) -> tuple[bytes, bytes]:
    """Локальный заголовок записи ZIP_STORED и её строка центрального каталога. CRC и размер — в
    самом заголовке: запись без сжатия с дескриптором данных (бит 3) не открывают Archive Utility
    macOS и потоковые читатели. Большие размер и смещение — в поле ZIP64 (тип 1)."""
    big, far = size >= ZIP64_AT, offset >= ZIP64_AT
    need = 45 if big or far else 20
    field = 0xFFFFFFFF if big else size
    local_extra = struct.pack("<HHQQ", 1, 16, size, size) if big else b""
    local = struct.pack("<IHHHHHIIIHH", 0x04034B50, need, flags, 0, *dos, crc, field, field,
                        len(name), len(local_extra)) + name + local_extra
    data = (struct.pack("<QQ", size, size) if big else b"") + (struct.pack("<Q", offset) if far else b"")
    extra = struct.pack("<HH", 1, len(data)) + data if data else b""
    attributes = (0o40755 << 16 | 0x10) if name.endswith(b"/") else 0o100644 << 16
    central = struct.pack("<IHHHHHHIIIHHHHHII", 0x02014B50, 3 << 8 | need, need, flags, 0, *dos, crc, field, field,
                          len(name), len(extra), 0, 0, 0, attributes,
                          0xFFFFFFFF if far else offset) + name + extra
    return local, central


def _zip_end(count: int, start: int, size: int) -> bytes:
    """Конец центрального каталога; не влезает в 16/32 бита — сначала запись и указатель ZIP64."""
    end = b""
    if count >= 0xFFFF or start >= ZIP64_AT or size >= ZIP64_AT:
        end = (struct.pack("<IQHHIIQQQQ", 0x06064B50, 44, 3 << 8 | 45, 45, 0, 0, count, count, size, start)
               + struct.pack("<IIQI", 0x07064B50, 0, start + size, 1))
    return end + struct.pack("<IHHHHIIH", 0x06054B50, 0, 0, min(count, 0xFFFF), min(count, 0xFFFF),
                             min(size, 0xFFFFFFFF), min(start, 0xFFFFFFFF), 0)


class ZipWriter:
    """Учёт потокового ZIP_STORED — общий у архива выделенного (_zip) и выгрузки истории (takeout.py):
    локальный заголовок записи по CRC, размеру и времени, смещения, центральный каталог, конец архива.
    Данные записи вызывающий отдаёт сам, сразу после заголовка, ровно `size` байт. ZIP хранит время без пояса —
    оно пишется в поясе учётки `zone`."""

    def __init__(self, zone: ZoneInfo):
        self.offset, self.central, self.zone = 0, [], zone

    @property
    def count(self) -> int:
        return len(self.central)

    def entry(self, name: str, created: float, crc: int, size: int) -> bytes:
        raw = name.encode()
        local, row = _zip_entry(raw, 0 if raw.isascii() else 0x800, _dos_time(created, self.zone), crc, size, self.offset)
        self.central.append(row)
        self.offset += len(local) + size
        return local

    def end(self) -> bytes:
        table = b"".join(self.central)
        return table + _zip_end(len(self.central), self.offset, len(table))


def _zip(entries: list[tuple[str, Path | None, float]], zone: ZoneInfo, *, strict=False, opener=None):
    for _, block in _zip_chunks(entries, zone, strict=strict, opener=opener):
        yield block


def _zip_chunks(entries: list[tuple[str, Path | None, float]], zone: ZoneInfo, *, strict=False, opener=None):
    """ZIP_STORED на лету; Starlette крутит обычный генератор в пуле потоков. Файла уже нет —
    пропускается; шара оборвала чтение — исключение без пути: ответ рвётся, браузер покажет сбой."""
    out = ZipWriter(zone)
    try:
        for name, file, created in entries:
            if file is None:
                yield None, out.entry(name, created, 0, 0)
                continue
            try:
                f, crc, size, _ = open_summed(file, opener=opener) if opener else open_summed(file)
            except FileNotFoundError:
                if strict:
                    raise
                continue
            with f:
                yield file, out.entry(name, created, crc, size)
                left = size
                while left > 0:
                    block = f.read(min(CHUNK, left))
                    if not block:
                        raise OSError("файл стал короче")
                    left -= len(block)
                    yield file, block
    except OSError:
        log.warning("archive: хранилище оборвало чтение")
        raise StorageError("хранилище оборвало чтение") from None
    yield None, out.end()


@router.post("/media/archives")
async def create_archive(body: ArchiveIn, request: Request):
    """Список выделенного → токен архива. Список едет телом, а не строкой запроса: строка упирается
    в предел Apache (8190 знаков) и пишется в его журнал."""
    ids = list(dict.fromkeys(body.media_ids))
    if not 0 < len(ids) <= ARCHIVE_MAX or not all(HEX.fullmatch(i) for i in ids):
        raise HTTPException(400, {"code": "invalid", "message": "неверный список файлов"})
    uid, now = request.state.user.id, clock.NOW()
    for token in [t for t, (_, _, at) in ARCHIVES.items() if now - at > ARCHIVE_TTL_SEC]:
        del ARCHIVES[token]
    rows = await _archive_ready(uid, ids)
    token = secrets.token_urlsafe(18)
    ARCHIVES[token] = (uid, [row["id"] for row in rows], now)
    for old in [t for t, (owner, _, _) in ARCHIVES.items() if owner == uid][:-ARCHIVE_KEEP]:
        del ARCHIVES[old]
    return {"id": token, "files": len(rows)}


@router.get("/media/archives/{token}")
async def get_archive(token: str, request: Request):
    uid = request.state.user.id
    held = ARCHIVES.get(token)
    if held is None or held[0] != uid or clock.NOW() - held[2] > ARCHIVE_TTL_SEC:
        raise HTTPException(404, GONE)
    rows = await _archive_ready(uid, held[1])
    log.info("archive: %d файлов", len(rows))
    entries = [(name, state.CFG.media_dir / row["rel_path"], row["created"])
               for name, row in zip(_entry_names(rows), rows)]
    zone = user_zone(uid)
    day = datetime.fromtimestamp(clock.NOW(), zone).strftime("%Y-%m-%d")
    assets = {}
    for (_, path, _), row in zip(entries, rows, strict=True):
        assets.setdefault(path, []).append(row["id"])

    async def stream():
        chunks = _zip_chunks(entries, zone)
        try:
            async for path, block in iterate_in_threadpool(chunks):
                # У центрального каталога общий блок с именами всех файлов.
                ids = held[1] if path is None else assets[path]
                if (not lock_policy.stream_live(request.state.digest, uid)
                        or protected_policy.any_protected_media(uid, ids)):
                    raise StorageError("доступ к файлу архива изменился")
                yield block
        finally:
            await asyncio.to_thread(chunks.close)

    return StreamingResponse(stream(), media_type="application/zip",
                             headers={"Content-Disposition": disposition(f"studio-{day}.zip"),
                                      "Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"})


@router.get("/media/{media_id}")
async def get_media(media_id: str, request: Request, thumb: str = "", download: str = ""):
    return await serve(request.state.user.id, media_id, request, thumb=thumb, download=download)


async def serve(uid: int, media_id: str, request: Request, *, thumb: str = "", download: str = "",
                filename: str | None = None, cache: str = "private, max-age=86400", live=None, attachment=False):
    row = _row(uid, media_id)
    file = _file(row, thumb == "1")
    try:
        size = (await asyncio.to_thread(file.stat)).st_size
    except FileNotFoundError:
        raise HTTPException(404, GONE) from None
    except OSError:
        log.warning("media %s: хранилище недоступно", row["id"])
        raise HTTPException(503, {"code": "storage", "message": "хранилище недоступно"}) from None
    mime = "image/webp" if file.name.endswith(".thumb.webp") else row["mime"]
    if attachment:
        mime = "application/octet-stream"
    if live is None:
        viewer = request.state.user.id
        sections = lock_policy.media_sections(uid, media_id) if uid == viewer else {"chat"}
        def live():
            return lock_policy.stream_live(request.state.digest, viewer, sections)
    headers = {"Accept-Ranges": "bytes", "Cache-Control": cache,
               "X-Content-Type-Options": "nosniff"}
    if download == "1" or filename is not None:
        headers["Content-Disposition"] = disposition(filename or row["download_name"])
    return ranged_file(file, size, mime, request, headers, live)


def ranged_file(file, size, mime, request, headers, live, *, opener=None):
    spec = request.headers.get("range")
    span = None if spec is None else byte_range(spec, size)
    if span is None:
        return StreamingResponse(checked_chunks(_read(file, 0, size, opener), live), media_type=mime,
                                 headers=headers | {"Content-Length": str(size)})
    if span == UNSATISFIABLE:
        return Response(status_code=416, headers=headers | {"Content-Range": f"bytes */{size}"})
    start, end = span
    return StreamingResponse(checked_chunks(_read(file, start, end - start + 1, opener), live), status_code=206, media_type=mime,
                             headers=headers | {"Content-Range": f"bytes {start}-{end}/{size}",
                                                "Content-Length": str(end - start + 1)})
