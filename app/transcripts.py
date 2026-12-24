"""Расшифровка записей (спека 2026-10-20-studio-sections-voice-design, 6.3).

1. Загрузка — тело запроса и есть запись (`Content-Type` — её тип, имя — заголовком `X-Studio-Name`,
   `encodeURIComponent`: строка запроса попала бы в журнал Apache). Тело идёт потоком на шару
   (`media.save_stream`, до UPLOAD_MAX) — не в память: служба живёт в MemoryMax=2G. Тип записи — по
   заголовку, иначе по расширению имени; не звук — 415. Задания пользователя — очередью (п. 7).
2. Задание — в фоне, как картинки: `probe` (длиннее DURATION_MAX — отказ словами), сжатие в mp3
   16 кГц моно во временный файл (audio.py), освобождение моделей картинок и gemma-abl
   (speech.free_card), распознавание подключением раздела «Расшифровка» (WhisperX с собеседниками).
   Карта занята (503) — ждём и повторяем раз в RETRY_SEC до WAIT_MAX_SEC: чужая генерация — не
   отказ. Состояние словами: «готовлю запись», «распознаю · м:сс», «жду карту · м:сс».
3. Итог — JSON реплик в media (`result_media_id`), собеседники — «Собеседник N» (speech.speakers);
   плеер берёт сжатый MP3 (`listen_media_id`), прежние записи — исходник. «Отменить» обрывает своё ожидание и запрос
   (обрыв шлюз дальше не передаёт — WhisperX дослушает запись в пустоту; освободить слот `asr`
   нечем). Перезапуск службы — недоделанное становится ошибкой (`recover`).
4. Журнал — только id и коды: имя файла, звук и текст туда не пишутся. База — только с цикла
   событий; файлы и ffmpeg — в потоке и подпроцессе.
5. JOBS — только идущие задания: кончившееся (и отменённое стиранием истории или удалением учётки)
   уходит из него, убрав временный файл, вместе с записью итога; долговечное — строка `transcripts`.
6. Правка (спека 2026-10-21-studio-transcript-edit-chat-design): тексты реплик и имена собеседников —
   JSON `transcripts.edits` поверх файла итога, который не меняется (`raw` в нём — сегменты до склейки,
   для SRT). Показываемые реплики собирает одна `view` — для GET, выгрузок, «Копировать» и вложения в
   чат (`POST …/attachments`). Последнее сохранение побеждает; текст и имена в журнал не пишутся.
   Имя записи (`name` того же PATCH, в любом состоянии) — documents.rename: расширение прежнего имени остаётся.
7. Очередь (как у сканов): запись встаёт `queued` («в очереди · N»), один раннер на пользователя
   (`RUNNERS`, `kick`) берёт старейшую в `working`; ждущих — не больше QUEUE_MAX (дальше 409 busy).
   Отмена ждущей — сразу `cancelled`; перезапуск службы: идущая — «прервано», ждущие остаются в очереди
   и продолжаются (`resume`); стирание истории и учётки отменяет и ждущие.
8. Длинная запись (спека 2026-11-21-studio-source-capabilities-design, п. 23): длиннее TOTAL_MAX (с допуском
   TOTAL_SLACK) — отказ до работы;
   длиннее предела источника (`speech.limits`) — части `audio.cut` длиной в предел, распознавание по очереди
   («распознаю · часть 2 из 4»), склейка со сдвигом времени; собеседники в каждой части нумеруются заново — перед
   каждой частью после первой служебная реплика MARKER. Язык распознавания — `transcripts.language` (None — «Авто»):
   заголовок `X-Studio-Language` загрузки и `language` «Расшифровать ещё раз».
"""
import asyncio
from contextlib import asynccontextmanager
from functools import partial
import json
import logging
import math
import unicodedata
import uuid
from dataclasses import asdict, dataclass, field
from urllib.parse import unquote

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import Response
from pydantic import BaseModel, Field

import audio
import auth
import chat
import card
import clock
import connections
import db
import documents
import exports
import forms
import lock_policy
import mcp_sections
import media
import minutes
import model_options
import operations
import protected_policy
import push
import sections
import speech
import state

UPLOAD_MAX = media.LARGE_UPLOAD_MAX
DURATION_MAX = 60 * 60                       # предел одного запроса, если источник своего не сообщает
TOTAL_MAX = 4 * 3600                         # самая длинная запись: дольше — отказ до работы
#: допуск сверх TOTAL_MAX (с): время записи на странице и длительность, измеренная ffmpeg, расходятся — запись
#: встречи, вставшая на паузу у предела, не должна застревать на устройстве; страница сверяет с тем же допуском
TOTAL_SLACK = 30
MARKER = "— Часть {} (с {}): собеседники пронумерованы заново —"
MARKER_PREFIX, _, MARKER_SUFFIX = MARKER.split("{}")
NAME_MAX = 255
RETRY_SEC = 15
WAIT_MAX_SEC = 1800
TERMINAL = {"done", "error", "cancelled"}
EDIT_TEXT_MAX = 20_000
NAME_EDIT_MAX = 60
NAME_BANNED = {"Cc", "Zl", "Zp"}             # имя — одной строкой; знаки формата (Cf: ZWJ, мягкий перенос) — можно
INTERRUPTED = "прервано перезапуском студии"
QUEUE_MAX = 5
QUEUED = "в очереди"
#: столбцы строки для ленты, опроса и ответов — без `text` (весь текст записи, нужен только индексу поиска)
COLUMNS = ("id, user_id, connection_id, model, name, source_media_id, result_media_id, duration, speakers, state,"
           " detail, created, finished, edits, language, listen_media_id, mcp_source,"
           " legacy_result IS NOT NULL AS legacy")

log = logging.getLogger("studio")
router = APIRouter(prefix="/api/transcripts")


class JobError(Exception):
    """Отказ задания словами для человека."""


@dataclass
class Job:
    id: str
    user_id: int
    conn: object
    model: str
    source_media_id: str
    language: "str | None" = None
    listen_media_id: "str | None" = None
    mcp_source: "dict | None" = None
    files: list[str] = field(default_factory=list)
    minutes_kind: str = ""
    dubbing: dict | None = None
    part: str = ""                           # «часть 2 из 4» длинной записи, иначе пусто
    stage: str = "готовлю запись"
    stage_at: float = 0.0
    task: "asyncio.Task | None" = None
    by_user: bool = False                    # отмена — человеком (иначе — остановка службы)


JOBS: dict[str, Job] = {}
#: user_id → раннер его очереди (п. 7)
RUNNERS: dict[int, asyncio.Task] = {}
#: id ждущей записи → эпоха создания (`operations.capture` при постановке; раннер исполняет её под ней)
EPOCHS: dict[str, tuple] = {}
MINUTES: dict[str, str] = {}
DUBBING: dict[str, dict] = {}


def _clock(sec: float) -> str:
    s = max(0, int(sec))
    return f"{s // 60}:{s % 60:02d}"


def detail(job: Job) -> str:
    """Состояние идущего задания словами со временем этапа."""
    if job.stage in ("распознаю", "жду карту"):
        part = f" · {job.part}" if job.part else ""
        return f"{job.stage}{part} · {_clock(clock.NOW() - job.stage_at)}"
    return job.stage


def waiting(row) -> str:
    """Слова ждущей записи: место в очереди пользователя (п. 7)."""
    ahead = state.DB.execute("SELECT COUNT(*) FROM transcripts WHERE user_id = ? AND state = 'queued'"
                             " AND (created < ? OR (created = ? AND id < ?))",
                             (row["user_id"], row["created"], row["created"], row["id"])).fetchone()[0]
    return f"{QUEUED} · {ahead + 1}"


def _row(user_id: int, tid: str):
    """Своя расшифровка не из корзины (`deleted`, trash.py), иначе 404."""
    row = state.DB.execute(f"SELECT {COLUMNS} FROM transcripts WHERE id = ? AND user_id = ? AND deleted IS NULL",
                           (tid, user_id)).fetchone()
    if row is None:
        raise HTTPException(404, {"code": "gone", "message": "такой расшифровки нет"})
    return row


def edits_of(row) -> dict:
    """Правки строки: тексты, имена и назначения собеседников по номерам реплик."""
    data = json.loads(row["edits"]) if row["edits"] else {}
    return {key: dict(data.get(key) or {}) for key in ("texts", "names", "speakers")} | {
        "speaker_count": data.get("speaker_count")}


def _speakers(row, edits: dict) -> "int | None":
    """Число разных показываемых имён, без загрузки результата для списка."""
    if edits["speaker_count"] is not None:
        return edits["speaker_count"]
    count = row["speakers"]
    names = edits["names"]
    if not count or not names:
        return count
    return len({names.get(label, label) for label in (speech.LABEL.format(n) for n in range(1, count + 1))})


def view(row, result: dict) -> list[dict]:
    """Показываемые реплики — распознавание с правками: `{start, end, speaker, label, text, edited}`,
    у правленой ещё `original`. Одна для GET, выгрузок и вложения в чат."""
    return _edited_segments(result, edits_of(row))


def _edited_segments(result: dict, edits: dict) -> list[dict]:
    out = []
    for n, s in enumerate(result["segments"]):
        index = str(n)
        original_label = s.get("speaker")
        label, text = edits["speakers"].get(index, original_label), edits["texts"].get(index)
        item = {"start": s["start"], "end": s["end"], "speaker": edits["names"].get(label, label) if label else None,
                "label": label, "text": s["text"] if text is None else text, "edited": text is not None}
        if (text is None and label is None and s["start"] == s["end"]
                and s["text"].startswith(MARKER_PREFIX) and s["text"].endswith(MARKER_SUFFIX)):
            item["system"] = True
        if text is not None:
            item["original"] = s["text"]
        if label != original_label:
            item["original_label"] = original_label
        out.append(item)
    return out


def text_of(row, result: dict) -> str:
    """Текст для поиска (`transcripts.text`, спека 2026-10-21-studio-history-search): показываемые
    реплики одной строкой."""
    return " ".join(s["text"] for s in view(row, result))


def _out(row, segments: "list | None" = None) -> dict:
    job = JOBS.get(row["id"])
    edits = edits_of(row)
    out = {"id": row["id"], "name": row["name"], "state": row["state"],
           "detail": detail(job) if job is not None and row["state"] == "working"
           else waiting(row) if row["state"] == "queued" else row["detail"],
           "model": row["model"], "connection_id": row["connection_id"], "duration": row["duration"],
           "speakers": _speakers(row, edits),
           "source_media_id": row["source_media_id"], "created": row["created"], "finished": row["finished"],
           "listen_media_id": row["listen_media_id"],
           "names": edits["names"], "edited": any(edits[key] for key in ("texts", "names", "speakers")),
           "language": row["language"]}
    if row["mcp_source"]:
        out["mcp"] = mcp_sections.public_media_source(row["mcp_source"])
    if segments is not None:
        out["segments"] = segments
        files = state.DB.execute("SELECT m.id, m.download_name AS name FROM transcript_files f JOIN media m"
                                 " ON m.id = f.media_id AND m.user_id = f.user_id"
                                 " WHERE f.user_id = ? AND f.transcript_id = ? ORDER BY f.rowid",
                                 (row["user_id"], row["id"])).fetchall()
        if files:
            out["files"] = [dict(file) for file in files]
    return card.mark(out, "transcribe", row)


def _store(job: Job) -> None:
    state.DB.execute("UPDATE transcripts SET detail = ? WHERE id = ? AND state = 'working'", (job.stage, job.id))


def _finish(tid: str, state_: str, detail_: str, **extra) -> None:
    cols = "".join(f", {k} = ?" for k in extra)                  # имена — из кода, не из запроса
    changed = state.DB.execute(f"UPDATE transcripts SET state = ?, detail = ?, finished = ?{cols}"
                               " WHERE id = ? AND finished IS NULL",
                               (state_, detail_, clock.NOW(), *extra.values(), tid)).rowcount
    EPOCHS.pop(tid, None)
    MINUTES.pop(tid, None)
    DUBBING.pop(tid, None)
    if changed:
        push.job_finished("transcripts", tid)


def _full_queue(user_id: int) -> bool:
    return state.DB.execute("SELECT COUNT(*) FROM transcripts WHERE user_id = ? AND state = 'queued'",
                            (user_id,)).fetchone()[0] >= QUEUE_MAX


def _busy() -> HTTPException:
    return HTTPException(409, {"code": "busy", "message": (
        f"в очереди уже {QUEUE_MAX} записей — дождитесь их или отмените")})


def kick(user_id: int) -> None:
    """Раннер очереди пользователя, если его нет (п. 7)."""
    task = RUNNERS.get(user_id)
    if task is None or task.done():
        task = RUNNERS[user_id] = asyncio.create_task(_runner(user_id))
        task.add_done_callback(lambda t: RUNNERS.pop(user_id) if RUNNERS.get(user_id) is t else None)


async def _runner(user_id: int) -> None:
    """Старейшая ждущая запись пользователя — в работу, по одной, пока очередь не пуста. Каждая — под своей
    эпохой (`EPOCHS`), а не под эпохой запроса, запустившего раннер: после очистки истории живой раннер
    берёт и новые записи."""
    lock_policy.RESTRICTED.set(frozenset())          # закрытые разделы запроса, создавшего раннер, ему чужие
    while True:
        row = state.DB.execute(f"SELECT {COLUMNS} FROM transcripts WHERE user_id = ? AND state = 'queued'"
                               " ORDER BY created, id LIMIT 1", (user_id,)).fetchone()
        if row is None:
            return
        epoch = EPOCHS.pop(row["id"], None) or operations.snapshot(user_id)
        now = clock.NOW()
        if not state.DB.execute("UPDATE transcripts SET state = 'working', detail = 'готовлю запись'"
                                " WHERE id = ? AND state = 'queued'", (row["id"],)).rowcount:
            continue
        source = json.loads(row["mcp_source"]) if row["mcp_source"] else None
        conn = None
        if source is None:
            try:
                # принята до смены правил доступа — доделывается и без доступа к общему подключению
                conn = connections.get(user_id, row["connection_id"], gate=False)
            except HTTPException:                    # подключение удалили, пока запись ждала
                pass
        job = Job(id=row["id"], user_id=user_id, conn=conn, model=row["model"],
                  source_media_id=row["source_media_id"], language=row["language"],
                  listen_media_id=row["listen_media_id"], mcp_source=source, stage_at=now,
                  minutes_kind=MINUTES.pop(row["id"], ""), dubbing=DUBBING.pop(row["id"], None))
        JOBS[job.id] = job
        with operations.restore(epoch):
            job.task = asyncio.create_task(run(job))
        job.task.add_done_callback(lambda _, item=job: _finish_unstarted(item))
        await asyncio.gather(asyncio.shield(job.task), return_exceptions=True)


def _finish_unstarted(job: Job) -> None:
    if JOBS.get(job.id) is job:
        state_, detail_ = ("cancelled", "отменено") if job.by_user else ("error", INTERRUPTED)
        _finish(job.id, state_, detail_)
        JOBS.pop(job.id)


async def _recognize(job: Job, path) -> list:
    waited_from = None
    job.stage, job.stage_at = "распознаю", clock.NOW()
    _store(job)
    while True:
        # release перед каждой попыткой: идущую генерацию картинок он не оборвёт (409), но кончившуюся
        # модель снимет сразу, не дожидаясь конца её аренды
        if model_options.get(job.conn, "transcribe", job.model).get("format") != "asr_lite":
            await speech.free_card(job.conn)
        try:
            return await speech.transcribe(job.conn, job.model, path, "audio/mpeg", job.language)
        except speech.Busy:
            now = clock.NOW()
            waited_from = now if waited_from is None else waited_from
            if now - waited_from >= WAIT_MAX_SEC:
                raise JobError(f"карта занята дольше {WAIT_MAX_SEC // 60} минут — попробуйте позже") from None
            job.stage, job.stage_at = "жду карту", waited_from
            _store(job)
            await clock.SLEEP(RETRY_SEC)
            job.stage, job.stage_at = "распознаю", clock.NOW()
            _store(job)


@asynccontextmanager
async def _recognizer(job: Job):
    if job.mcp_source is None:
        if job.conn is None:
            raise JobError("подключение раздела удалено из профиля")
        yield (await speech.limits(job.conn, job.model)).max_seconds, partial(_recognize, job)
        return
    async with mcp_sections.media_tool(job.user_id, "transcribe", job.mcp_source) as (session, tool, listed):
        step = tool["limits"]["max_seconds"]
        options = mcp_sections.asr_model_options(tool, job.mcp_source["arguments"])
        if type(seconds := options.get("max_seconds")) is int and seconds >= speech.LIMITS_MIN_SEC:
            step = min(step, seconds)
        values = {"language": job.language} if job.language is not None else {}

        async def recognize(path):
            job.stage, job.stage_at = "распознаю", clock.NOW()
            _store(job)
            data = await speech.read_recording(path)
            result = await mcp_sections.run_media(job.user_id, "transcribe", job.mcp_source, session, tool, listed,
                                                  data, "audio/mpeg", "audio.mp3", values)
            segments = await mcp_sections.transcript_segments(session, result)
            async for mid in mcp_sections.transcript_files(session, result):
                job.files.append(mid)
            return segments

        yield step, recognize


def _stamp(sec: float) -> str:
    s = int(sec)
    return f"{s // 3600:02d}:{s % 3600 // 60:02d}:{s % 60:02d}"


def _shift(s: speech.Segment, offset: float) -> speech.Segment:
    return speech.Segment(s.start + offset, s.end + offset, s.speaker, s.text)


async def _in_parts(job: Job, whole, duration: float, step: int, tmp, recognize) -> tuple[list, list]:
    """Длинная запись равными частями не длиннее `step` секунд (п. 8 шапки): равные — чтобы хвост в доли секунды
    не стал отдельной частью (внешний сервис ему откажет, и пропадёт вся расшифровка). Режется `whole` — запись,
    уже сжатая `audio.compress` в CBR mp3: поиск по нему точный и дешёвый, а в webm браузера без индекса и в VBR
    mp3 — приблизительный. Реплики и сегменты до склейки — со сдвигом времени, собеседники каждой части — свои
    (speech.turns по части), перед частью после первой — служебная реплика MARKER. Часть — тот же временный файл
    `tmp`: следующая перезаписывает прежнюю, уборка — у `run`."""
    total = math.ceil(duration / step)
    length = duration / total
    replicas: list = []
    raw: list = []
    for n in range(total):
        start = n * length
        job.part = f"часть {n + 1} из {total}"
        job.stage, job.stage_at = "готовлю запись", clock.NOW()
        _store(job)
        await audio.cut(whole, start, length if n < total - 1 else duration - start, tmp)
        part, part_raw = speech.turns([_shift(s, start) for s in await recognize(tmp)])
        if not part:
            continue
        if replicas:
            replicas.append(speech.Segment(start, start, None, MARKER.format(n + 1, _stamp(start))))
        base = len(replicas)
        replicas += part
        raw += [{**r, "turn": r["turn"] + base} for r in part_raw]
    return replicas, raw


async def _save_playback(uid: int, path, name: str) -> str:
    """Поток MP3. При отмене дождаться читающего локальный файл потока, прежде чем run уберёт путь."""
    stopped = False
    reading = None

    def read(offset):
        with path.open("rb") as f:
            f.seek(offset)
            return f.read(1 << 20)

    async def chunks():
        nonlocal reading
        offset = 0
        while not stopped:
            reading = asyncio.create_task(asyncio.to_thread(read, offset))
            block = await asyncio.shield(reading)
            if not block:
                return
            offset += len(block)
            yield block

    try:
        return await media.save_stream(uid, chunks(), "audio/mpeg", _stem(name) + ".mp3", UPLOAD_MAX)
    finally:
        stopped = True
        while reading is not None and not reading.done():
            try:
                await asyncio.wait({reading})
            except asyncio.CancelledError:
                pass
        if reading is not None and not reading.cancelled():
            reading.exception()


async def run(job: Job) -> None:
    """Итог — в строку последним, после уборки временного файла (п. 5 шапки): «готово», ошибка и
    отмена значат «и чисто»; задание тогда же уходит из JOBS."""
    tmp = audio.temp(".mp3")
    whole = audio.temp(".mp3")                        # длинная запись, сжатая целиком: из неё режутся части
    outcome = ("error", INTERRUPTED, {})              # остановка службы
    new_copy = None
    try:
        try:
            try:
                source = media.path(job.user_id, job.listen_media_id or job.source_media_id)
            except HTTPException:
                raise JobError("запись удалена") from None
            duration = await audio.probe(source)
            state.DB.execute("UPDATE transcripts SET duration = ? WHERE id = ?", (duration, job.id))
            if job.dubbing:
                import video_dub
                if duration > video_dub.MAX_SECONDS:
                    raise JobError("Для озвучки по репликам выберите до 600 секунд")
                await audio._operate("video_check", [source])
                job.conn, job.model = video_dub.connection(job, "transcribe")
            if duration > TOTAL_MAX + TOTAL_SLACK:
                raise JobError(f"запись длиннее {TOTAL_MAX // 3600} ч — разделите её")
            async with _recognizer(job) as (step, recognize):
                compressed = source if job.listen_media_id else (tmp if duration <= step else whole)
                if job.dubbing and job.dubbing["mode"] == "vot":
                    await audio._operate("original_voice", [source], compressed)
                elif not job.listen_media_id:
                    await audio.compress(source, compressed)
                if duration <= step:
                    replicas, raw = speech.turns(await recognize(compressed))
                else:
                    replicas, raw = await _in_parts(job, compressed, duration, step, tmp, recognize)
            if not replicas:
                raise JobError("в записи не распознано ни слова")
            if not job.listen_media_id:
                name = _row(job.user_id, job.id)["name"]
                new_copy = await _save_playback(job.user_id, compressed, name)
            if job.dubbing:
                await video_dub.create(job, source, compressed, raw, duration, _store)
            if job.minutes_kind:
                draft = "\n".join(f"{r.speaker or ''} {r.text}".strip() for r in replicas)
                outputs = await asyncio.to_thread(minutes.build, draft, job.minutes_kind)
                for filename, body in outputs:
                    mime = "text/markdown" if filename.endswith(".md") else exports.TYPES["docx"]
                    job.files.append(await media.save_async(job.user_id, body, mime, filename))
            payload = json.dumps({"segments": [asdict(s) for s in replicas], "raw": raw},
                                 ensure_ascii=False).encode("utf-8")
            result = await media.save_async(job.user_id, payload, "application/json", "transcript.json")
            state.DB.executemany("INSERT INTO transcript_files(transcript_id, user_id, media_id) VALUES (?, ?, ?)",
                                 ((job.id, job.user_id, mid) for mid in job.files))
            outcome = ("done", "готово", {"result_media_id": result,
                                          "listen_media_id": job.listen_media_id or new_copy,
                                          "speakers": len({s.speaker for s in replicas if s.speaker}),
                                          "text": " ".join(s.text for s in replicas)})
            log.info("расшифровка %s: готова", job.id[:8])
        except (JobError, audio.AudioError, speech.SpeechError, media.StorageError) as e:
            outcome = ("error", str(e), {})
            log.info("расшифровка %s: ошибка %s", job.id[:8], type(e).__name__)
        except HTTPException as e:                   # барьер истории (`operations.check`): 409 очистка, 401 учётка
            outcome = ("error", e.detail.get("message", "сбой службы") if isinstance(e.detail, dict) else "сбой службы", {})
            log.info("расшифровка %s: отказ %s", job.id[:8], e.status_code)
        except Exception as e:                       # noqa: BLE001 — задание не должно висеть
            outcome = ("error", f"сбой службы: {type(e).__name__}", {})
            log.warning("расшифровка %s: сбой %s", job.id[:8], type(e).__name__)
    except asyncio.CancelledError:
        if not job.by_user:
            raise
        outcome = ("cancelled", "отменено", {})
        log.info("расшифровка %s: отменена", job.id[:8])
    finally:
        try:
            await audio.remove_temp(tmp, whole)
            if new_copy is not None and outcome[0] != "done":
                await media.delete_async(job.user_id, new_copy)
            if outcome[0] != "done":
                for mid in job.files:
                    await media.delete_async(job.user_id, mid)
        except asyncio.CancelledError:
            pass
        finally:
            state_, detail_, extra = outcome
            _finish(job.id, state_, detail_, **extra)
            JOBS.pop(job.id, None)


def recover() -> None:
    """После перезапуска идущих заданий нет: их строки — ошибка «прервано перезапуском»; ждущие остаются
    в очереди — их продолжит `resume`."""
    count = state.DB.execute("UPDATE transcripts SET state = 'error', detail = ?, finished = ?"
                             " WHERE state NOT IN ('done', 'error', 'cancelled', 'queued')",
                             (INTERRUPTED, clock.NOW())).rowcount
    if count:
        log.warning("расшифровки: %d прервано перезапуском", count)
    import_mcp_history()


def import_mcp_history(rid: "str | None" = None) -> None:
    """Добавить старые завершённые вызовы в историю Studio, используя уже сохранённый итог и файлы."""
    with sections.transaction():
        rows = state.DB.execute(
            "SELECT j.* FROM mcp_section_jobs j WHERE j.section = 'transcribe' AND j.remote_id IS NULL"
            " AND j.status <> 'saving' AND NOT EXISTS (SELECT 1 FROM transcripts t WHERE t.id = j.id)"
            + (" AND j.id = ?" if rid is not None else ""), (rid,) if rid is not None else ())
        for row in rows:
            status = {"completed": "done", "cancelled": "cancelled"}.get(row["status"], "error")
            try:
                saved = json.loads(row["result"] or "{}")
                if not isinstance(saved, dict):
                    raise ValueError("stored result is not an object")
            except ValueError:
                log.warning("расшифровка %s: неверный сохранённый результат", row["id"][:8])
                saved = {}
                status = "error"
            segments = speech._segments({"segments": saved.get("turns"), "text": saved.get("text")})
            result = json.dumps({"segments": [asdict(s) for s in segments]}, ensure_ascii=False)
            files = state.DB.execute(
                "SELECT m.id, m.mime, m.download_name FROM mcp_section_files f JOIN media m"
                " ON m.id = f.media_id AND m.user_id = f.user_id"
                " WHERE f.job_id = ? AND f.user_id = ? ORDER BY f.rowid", (row["id"], row["user_id"])).fetchall()
            playback = next((file for file in files if file["mime"].startswith("audio/")), None)
            name = (playback["download_name"] if playback else None) or f"Расшифровка · {row['server']}"
            # Исторический вызов не хранит политику источника на момент запуска.
            source = json.dumps({"server_id": row["server_id"], "tool": row["tool"], "arguments": {},
                                 "protected": True})
            state.DB.execute(
                "INSERT INTO transcripts(id, user_id, model, name, source_media_id, listen_media_id, speakers,"
                " state, detail, created, finished, text, mcp_source, legacy_result)"
                " VALUES (?, ?, ?, ?, '', ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (row["id"], row["user_id"], row["model"] or row["tool"], _name(name),
                 playback["id"] if playback else None, len({s.speaker for s in segments if s.speaker}) or None,
                 status, row["error"] or {"done": "готово", "cancelled": "отменено", "error": "ошибка"}[status],
                 row["created"], row["created"], " ".join(s.text for s in segments), source, result))
            state.DB.executemany("INSERT INTO transcript_files(transcript_id, user_id, media_id) VALUES (?, ?, ?)",
                                 ((row["id"], row["user_id"], file["id"]) for file in files
                                  if playback is None or file["id"] != playback["id"]))


def resume() -> None:
    """Старт службы (после recover и state.HTTP): очереди с ждущими записями — снова в работу, каждая — с
    эпохой старта (очистка истории после него их сохранение запрещает, как у принятых запросом)."""
    rows = state.DB.execute("SELECT id,user_id FROM transcripts WHERE state='queued' AND deleted IS NULL"
                            " AND user_id IN (SELECT id FROM users WHERE disabled=0)").fetchall()
    for row in rows:
        EPOCHS[row["id"]] = operations.snapshot(row["user_id"])
    for uid in {row["user_id"] for row in rows}:
        kick(uid)


async def _cancel(jobs: list[Job]) -> None:
    for job in jobs:
        if not job.by_user:
            job.by_user = True
            job.task.cancel()
    await asyncio.gather(*(asyncio.shield(j.task) for j in jobs), return_exceptions=True)


def _drop_waiting(user_id: int, tid: "str | None" = None) -> int:
    """Ждущие записи пользователя (или одна) — `cancelled`; итог — сколько."""
    rows = state.DB.execute("SELECT id FROM transcripts WHERE user_id = ? AND state = 'queued'"
                            + (" AND id = ?" if tid else ""), (user_id, tid) if tid else (user_id,)).fetchall()
    for (wid,) in rows:
        _finish(wid, "cancelled", "отменено")
    return len(rows)


async def stop_user(user_id: int) -> None:
    """Стирание истории, удаление и отключение учётки: её расшифровки — и ждущие — останавливаются."""
    _drop_waiting(user_id)
    await _cancel([j for j in JOBS.values() if j.user_id == user_id and j.task is not None and not j.task.done()])


async def stop() -> None:
    """Остановка службы: задания записывают «прервано» и кончаются до закрытия базы; ждущие остаются."""
    runners = list(RUNNERS.values())
    jobs = [j for j in JOBS.values() if j.task is not None and not j.task.done()]
    for task in runners:
        task.cancel()
    for job in jobs:
        if not job.by_user:
            job.task.cancel()
    await asyncio.gather(*runners, *(j.task for j in jobs), return_exceptions=True)
    EPOCHS.clear()                                   # ждущие остаются в базе; эпоху им даст `resume`


async def backfill_text() -> int:
    """Текст для поиска при старте: готовым расшифровкам без него (до шага схемы 13 и сделанным прежним
    кодом после отката) и правленым — прежний код при откате правит edits, а text не трогает (правленых
    мало). Файл итога — по одному, в потоке. Файла или строки media нет — пропуск; шара недоступна —
    конец, остальное дождётся следующего старта. Итог — сколько текстов записано (верный не переписывается)."""
    filled, last = 0, ""
    while True:
        row = state.DB.execute(f"SELECT {COLUMNS} FROM transcripts WHERE state = 'done' AND result_media_id IS NOT NULL"
                               " AND (text IS NULL OR edits IS NOT NULL) AND id > ? ORDER BY id LIMIT 1",
                               (last,)).fetchone()
        if row is None:
            break
        last = row["id"]
        try:
            data = await asyncio.to_thread(media.path(row["user_id"], row["result_media_id"]).read_bytes)
            result = json.loads(data)
        except (HTTPException, FileNotFoundError, ValueError):
            continue
        except OSError:
            log.warning("расшифровки: текст для поиска — хранилище недоступно, дальше при следующем старте")
            break
        fresh = state.DB.execute(f"SELECT {COLUMNS} FROM transcripts WHERE id = ?", (last,)).fetchone()
        if fresh is not None:                        # без await до UPDATE: свежие правки
            text = text_of(fresh, result)
            filled += state.DB.execute("UPDATE transcripts SET text = ? WHERE id = ? AND text IS NOT ?",
                                       (text, last, text)).rowcount
    if filled:
        log.info("расшифровки: текст для поиска — %d", filled)
    return filled


def start_backfill() -> asyncio.Task:
    """Старт службы: фон не держит старт."""
    return asyncio.create_task(backfill_text())


# ---- API -------------------------------------------------------------------

def _name(raw: str) -> str:
    # NFC: имя идёт в поиск (search_transcripts_*), разложенное «й» из архива macOS иначе не находилось бы
    name = documents.nfc(unquote(raw or "")).strip().replace("\x00", "")[:NAME_MAX]
    return name or "запись"


def _int_header(request: Request, key: str) -> "int | None":
    value = request.headers.get(key, "").strip()
    return int(value) if value.isdigit() else None


def _language(value) -> "str | None":
    try:
        return speech.language_of(value)
    except ValueError:
        raise _bad("язык распознавания — Авто, русский или английский") from None


def _source(uid, selection, connection_id=None, model=None):
    if selection is None:
        conn, model = sections.resolve(uid, "transcribe", connection_id, model)
        return conn, model, None
    source = mcp_sections.pin_media_source(uid, "transcribe", selection)
    model = mcp_sections.clean_text(source["arguments"].get("model"), 200) or source["tool"]
    return None, model, source


def _mcp_language(value):
    if len(value or "") > 200:
        raise _bad("слишком длинный код языка распознавания")
    return value or None


@router.post("", status_code=202)
async def upload(request: Request):
    uid = request.state.user.id
    selection = mcp_sections.media_source_header(request)
    raw_language = unquote(request.headers.get("x-studio-language", "")).strip()
    language = (_mcp_language if selection else _language)(raw_language)
    chosen_model = unquote(request.headers.get("x-studio-model-encoded", "")) or request.headers.get("x-studio-model")
    conn, model, mcp_source = _source(uid, selection, _int_header(request, "x-studio-connection"), chosen_model or None)
    if _full_queue(uid):
        raise _busy()
    name = _name(request.headers.get("x-studio-name", ""))
    mime = forms.audio_type(request.headers.get("content-type", ""), name)
    if mime is None:
        raise HTTPException(415, {"code": "format", "message": forms.NOT_AUDIO})
    length = _int_header(request, "content-length")
    kind = request.headers.get("x-studio-minutes", "")
    if kind and (kind not in minutes.FORMS or selection):
        raise HTTPException(422, {"code": "minutes", "message": "Проверьте текст и форму протокола"})
    result = await enqueue_stream(request, request.stream(), name, mime, conn, model, language, length=length,
                                  mcp_source=mcp_source)
    if kind:
        MINUTES[result["id"]] = kind
    return result


async def enqueue_stream(request, stream, name, mime, conn, model, language, *, length=None, mcp_source=None):
    """Queue a recording from a browser upload or an owned server-side media result."""
    uid = request.state.user.id
    if "transcribe" in lock_policy.RESTRICTED.get():
        raise HTTPException(423, {"code": "screen_locked", "message": "студия заперта"})
    if _full_queue(uid):
        raise _busy()
    dub = None
    if mode := request.headers.get("x-studio-dub"):
        import video_dub
        if mcp_source or request.headers.get("x-studio-confirmed") != "1":
            raise _bad("Проверьте параметры озвучки видео")
        try:
            volume = float(request.headers.get("x-studio-volume", "0.3"))
        except ValueError:
            raise _bad("Проверьте параметры озвучки видео") from None
        dub = video_dub.plan(uid, mode, request.headers.get("x-studio-mix", "mix"), volume, submitting=True)
        if (conn.id, model, conn.base_url) != dub["sources"]["transcribe"]:
            raise _bad("Проверьте параметры озвучки видео")
    too_big = {"code": "too_big", "message": "запись больше 1 ГиБ"}
    if length is not None and length > UPLOAD_MAX:
        raise HTTPException(413, too_big)
    try:
        source = await media.save_stream(uid, stream, mime, name, UPLOAD_MAX)
    except media.TooBig:
        raise HTTPException(413, too_big) from None
    except media.StorageError as e:
        raise HTTPException(503, {"code": "storage", "message": str(e)}) from None
    try:
        auth.recheck(request)                                 # сессию закрыли, пока шла загрузка
        if "transcribe" in lock_policy.RESTRICTED.get():
            raise HTTPException(423, {"code": "screen_locked", "message": "студия заперта"})
        if dub and lock_policy.RESTRICTED.get().intersection({"media", "speech", "translate"}):
            raise HTTPException(423, {"code": "screen_locked", "message": "студия заперта"})
    except HTTPException:
        await media.delete_async(uid, source)
        raise
    if _full_queue(uid) or not media.alive(uid, source):    # пока шла загрузка
        await media.delete_async(uid, source)
        raise _busy()
    try:
        operations.check(uid)        # историю стёрли, пока шла загрузка: строки нет, файл — в уборку (как speeches)
    except HTTPException:
        await media.delete_async(uid, source)
        raise
    record = _enqueue(uid, conn, model, name, source, language, mcp_source=mcp_source)
    if dub:
        DUBBING[record["id"]] = dub
    return record


def _enqueue(uid: int, conn, model: str, name: str, source: str, language: "str | None", *, listen=None,
             mcp_source=None) -> dict:
    tid, now = uuid.uuid4().hex, clock.NOW()
    state.DB.execute("INSERT INTO transcripts(id, user_id, connection_id, model, name, source_media_id, state, detail,"
                     " created, language, listen_media_id, mcp_source) VALUES (?, ?, ?, ?, ?, ?, 'queued', ?, ?, ?, ?, ?)",
                     (tid, uid, conn.id if conn else None, model, name, source, QUEUED, now, language, listen,
                      json.dumps(mcp_source) if mcp_source else None))
    return _start_queued(uid, tid)


def _start_queued(uid: int, tid: str) -> dict:
    EPOCHS[tid] = operations.capture(uid)
    kick(uid)
    log.info("расшифровка %s: принята", tid[:8])
    return _out(_row(uid, tid))


class RetryIn(BaseModel):
    connection_id: int | None = None
    model: str | None = Field(default=None, max_length=200)
    language: str | None = Field(default=None, max_length=200)      # None — «Авто»
    mcp: mcp_sections.MediaSource | None = None


@router.post("/{tid}/retry", status_code=202)
async def retry(tid: str, body: RetryIn, request: Request):
    uid = request.state.user.id
    row = _row(uid, tid)
    if row["state"] not in TERMINAL:
        raise HTTPException(409, {"code": "running", "message": "дождитесь завершения расшифровки или отмените её"})
    source, listen = row["source_media_id"], row["listen_media_id"]
    if not source:
        raise HTTPException(404, media.GONE)
    if row["mcp_source"] and not body.model_fields_set.intersection({"mcp", "connection_id", "model"}):
        mcp_source = json.loads(row["mcp_source"])
        mcp_sections.media_source_item(uid, "transcribe", mcp_source)
        conn, model = None, row["model"]
    else:
        conn, model, mcp_source = _source(uid, body.mcp, body.connection_id, body.model)
    language = (_mcp_language(body.language if "language" in body.model_fields_set else row["language"])
                if mcp_source else _language(body.language))
    mcp_sections.require_repeat_target(uid, "transcripts", tid, mcp_source, source, listen)
    if _full_queue(uid):
        raise _busy()
    if not media.alive(uid, listen or source):
        raise HTTPException(404, media.GONE)
    operations.check(uid)
    if row["state"] in ("error", "cancelled"):
        state.DB.execute("UPDATE transcripts SET connection_id = ?, model = ?, language = ?, mcp_source = ?, state = 'queued',"
                         " detail = ?, created = ?, finished = NULL, duration = NULL WHERE id = ? AND user_id = ?",
                         (conn.id if conn else None, model, language, json.dumps(mcp_source) if mcp_source else None,
                          QUEUED, clock.NOW(), tid, uid))
        return _start_queued(uid, tid)
    # Готовый результат остаётся доступен, пока другая попытка с тем же источником выполняется независимо.
    return _enqueue(uid, conn, model, row["name"], source, language, listen=listen, mcp_source=mcp_source)


@router.get("/limits")
async def get_limits(request: Request, connection_id: "int | None" = None,
                     model: "str | None" = Query(None, max_length=200)):
    """Пределы до загрузки (страница сверяет длительность записи): одного запроса источника, записи целиком и
    допуск сверх него (`TOTAL_SLACK`)."""
    conn, model = sections.resolve(request.state.user.id, "transcribe", connection_id, model)
    return {"max_seconds": (await speech.limits(conn, model)).max_seconds, "total_max": TOTAL_MAX,
            "total_slack": TOTAL_SLACK}


@router.get("")
async def list_transcripts(request: Request, before: "float | None" = None,
                           before_id: "str | None" = Query(None, max_length=64), limit: int = Query(60, ge=1, le=100)):
    """Новые сверху; следующая страница — before=<created>&before_id=<id> последней."""
    rows = db.page(state.DB, "transcripts", request.state.user.id, before, before_id, limit, COLUMNS,
                   " AND deleted IS NULL")
    return {"items": [_out(r) for r in rows]}


async def result_of(user_id: int, row) -> dict:
    """Файл итога готовой расшифровки — с шары: `segments` и у новых `raw`; файла нет — 404, шара
    недоступна — 503."""
    if row["legacy"]:
        data = state.DB.execute("SELECT legacy_result FROM transcripts WHERE id = ? AND user_id = ?",
                                (row["id"], user_id)).fetchone()
        if data is None:
            raise HTTPException(404, media.GONE)
        return json.loads(data["legacy_result"])
    try:
        data = await asyncio.to_thread(media.path(user_id, row["result_media_id"]).read_bytes)
    except FileNotFoundError:
        raise HTTPException(404, media.GONE) from None
    except OSError:
        raise HTTPException(503, forms.STORAGE) from None
    return json.loads(data)


def _done(user_id: int, tid: str):
    row = _row(user_id, tid)
    if not _ready(row):
        raise HTTPException(409, {"code": "running", "message": "расшифровка ещё не готова"})
    return row


def _ready(row) -> bool:
    return row["state"] == "done" and (row["result_media_id"] is not None or bool(row["legacy"]))


async def _full(user_id: int, row) -> dict:
    """Ответ GET: готовая — с показываемыми репликами."""
    if not row["legacy"] and not _ready(row):
        return _out(row)
    return _out(row, view(row, await result_of(user_id, row)))


@router.get("/speaker-names")
async def speaker_names(request: Request):
    uid = request.state.user.id
    names = {}
    for row in state.DB.execute("SELECT edits FROM transcripts WHERE user_id = ? AND deleted IS NULL AND edits IS NOT NULL"
                                f" AND NOT {protected_policy.record_sql('transcripts')} ORDER BY created DESC LIMIT 100",
                                (uid,)):
        for name in edits_of(row)["names"].values():
            names.setdefault(name.casefold(), name)
            if len(names) == 100:
                break
        if len(names) == 100:
            break
    return {"items": list(names.values())}


@router.get("/{tid}")
async def get_transcript(tid: str, request: Request):
    uid = request.state.user.id
    return await _full(uid, _row(uid, tid))


class EditIn(BaseModel):
    texts: dict[str, "str | None"] = Field(default_factory=dict)
    names: dict[str, "str | None"] = Field(default_factory=dict)
    speakers: dict[str, "str | None"] = Field(default_factory=dict)
    name: str | None = Field(default=None, max_length=NAME_MAX * 4)   # имя записи; предел — documents.rename


def _bad(message: str) -> HTTPException:
    return HTTPException(422, {"code": "input", "message": message})


def _checked(body: EditIn, segments: list) -> dict:
    """Правки запроса, проверенные по файлу итога; None — снять правку (и значение, равное исходному).
    Текст реплики — одной строкой: управляющие знаки — пробелом, пробелы схлопнуты (пустая строка —
    разделитель реплик TXT и конец субтитра SRT, C0 ломает DOCX); предел — от длины исходной реплики
    (EDIT_TEXT_MAX сверх неё): реплика одного говорящего за 20+ минут длиннее EDIT_TEXT_MAX.
    Имя — без управляющих и разделителей строк; знаки формата (ZWJ эмодзи, мягкий перенос) — можно."""
    def index(key):
        digits = key.lstrip("0") or "0"
        if not (key.isascii() and key.isdigit()) or len(digits) > len(str(len(segments))) or int(digits) >= len(segments):
            raise _bad("такой реплики нет")
        return int(digits)

    texts, names, speakers = {}, {}, {}
    for key, value in body.texts.items():
        n = index(key)
        original = segments[n]["text"]
        if value is not None:
            value = " ".join(exports.CONTROL.sub(" ", value).split())
            limit = len(original) + EDIT_TEXT_MAX
            if not 1 <= len(value) <= limit:
                raise _bad(f"текст реплики — от 1 до {limit} знаков")
        texts[str(n)] = None if value == original else value
    labels = {s.get("speaker") for s in segments} - {None}
    for label, value in body.names.items():
        if label not in labels:
            raise _bad("такого собеседника нет")
        if value is not None:
            value = value.strip()
            if not 1 <= len(value) <= NAME_EDIT_MAX or any(unicodedata.category(c) in NAME_BANNED for c in value):
                raise _bad(f"имя — от 1 до {NAME_EDIT_MAX} знаков, одной строкой")
        names[label] = None if value == label else value
    for key, value in body.speakers.items():
        n = index(key)
        original = segments[n].get("speaker")
        if original is None or (value is not None and value not in labels):
            raise _bad("такого собеседника нет")
        speakers[str(n)] = None if value == original else value
    return {"texts": texts, "names": names, "speakers": speakers}


def _rename(uid: int, tid: str, raw: str) -> None:
    """Имя записи — в любом состоянии (идущая не читает его); поиск подхватывает триггер search_transcripts_au."""
    try:
        name = documents.rename(raw, _row(uid, tid)["name"], NAME_MAX)
    except ValueError as e:
        raise _bad(str(e)) from None
    state.DB.execute("UPDATE transcripts SET name = ? WHERE id = ?", (name, tid))
    log.info("расшифровка %s: переименована", tid[:8])


@router.patch("/{tid}")
async def patch_transcript(tid: str, body: EditIn, request: Request):
    """Правка текстов реплик и имён поверх распознавания и имя записи (`name`); последнее сохранение побеждает."""
    uid = request.state.user.id
    if not (body.texts or body.names or body.speakers):  # только имя: файл итога не нужен
        if body.name is not None:
            _rename(uid, tid, body.name)
        return await _full(uid, _row(uid, tid))
    result = await result_of(uid, _done(uid, tid))
    checked = _checked(body, result["segments"])
    row = _done(uid, tid)                            # после чтения файла: свежие правки, без await до UPDATE
    if body.name is not None:
        _rename(uid, tid, body.name)
    edits = edits_of(row)
    for part, changes in checked.items():
        for key, value in changes.items():
            if value is None:
                edits[part].pop(key, None)
            else:
                edits[part][key] = value
    edited = any(edits[key] for key in checked)
    segments = _edited_segments(result, edits)
    edits["speaker_count"] = len({s["speaker"] for s in segments if s["speaker"]}) if edits["speakers"] or edits["names"] else None
    stored = json.dumps(edits, ensure_ascii=False) if edited else None
    state.DB.execute("UPDATE transcripts SET edits = ?, text = ? WHERE id = ?",
                     (stored, " ".join(s["text"] for s in segments), tid))
    log.info("расшифровка %s: правка", tid[:8])
    return _out(_row(uid, tid), segments)


@router.delete("/{tid}/edits")
async def reset_edits(tid: str, request: Request):
    """«Сбросить правки» — снова исходное распознавание (и текст для поиска — по нему). Файл итога —
    до записи: шара недоступна — 503, а правки и текст прежние; затем то и другое одним UPDATE."""
    uid = request.state.user.id
    row = _row(uid, tid)
    if not _ready(row):
        state.DB.execute("UPDATE transcripts SET edits = NULL WHERE id = ?", (tid,))
        return _out(_row(uid, tid))
    result = await result_of(uid, row)
    _row(uid, tid)                                   # после чтения файла: запись ещё есть, без await до UPDATE
    state.DB.execute("UPDATE transcripts SET edits = NULL, text = ? WHERE id = ?",
                     (text_of({"edits": None}, result), tid))
    log.info("расшифровка %s: правки сброшены", tid[:8])
    row = _row(uid, tid)
    return _out(row, view(row, result))


@router.post("/{tid}/cancel")
async def cancel(tid: str, request: Request):
    uid = request.state.user.id
    _row(uid, tid)
    job = JOBS.get(tid)
    if job is not None and job.task is not None and not job.task.done():
        await _cancel([job])
    elif _drop_waiting(uid, tid):
        log.info("расшифровка %s: снята из очереди", tid[:8])
    return {"state": _row(uid, tid)["state"]}


@router.delete("/{tid}", status_code=204)
async def delete(tid: str, request: Request):
    uid = request.state.user.id
    row = _row(uid, tid)
    if row["state"] not in TERMINAL:
        raise HTTPException(409, {"code": "running", "message": "сначала отмените"})
    state.DB.execute("UPDATE transcripts SET deleted = ? WHERE id = ?", (clock.NOW(), tid))
    log.info("расшифровка %s: в корзине", tid[:8])
    return Response(status_code=204)


@router.delete("/{tid}/source", status_code=204)
async def delete_source(tid: str, request: Request):
    """Снять исходник только с готовой записи, у которой читается MP3-копия."""
    uid = request.state.user.id
    row = _done(uid, tid)
    if not row["source_media_id"]:
        raise HTTPException(404, media.GONE)
    listen = row["listen_media_id"]
    stored = state.DB.execute("SELECT size FROM media WHERE id = ? AND user_id = ? AND mime = 'audio/mpeg'",
                              (listen, uid)).fetchone() if listen else None
    if stored is None:
        raise HTTPException(404, media.GONE)
    try:
        info = await asyncio.to_thread(media.path(uid, listen).stat)
    except FileNotFoundError:
        raise HTTPException(404, media.GONE) from None
    except OSError:
        raise HTTPException(503, {"code": "storage", "message": forms.STORAGE}) from None
    if info.st_size <= 0 or info.st_size != stored["size"]:
        raise HTTPException(404, media.GONE)
    operations.check(uid)
    source = _done(uid, tid)["source_media_id"]
    if source != listen:
        state.DB.execute("UPDATE transcripts SET source_media_id = ? WHERE id = ?", (listen, tid))
        if not media.referenced(uid, source):
            await media.delete_async(uid, source)
    return Response(status_code=204)


async def purge(user_id: int, item_id: str) -> None:
    """Окончательно: строка, запись и итог, если на них больше никто не ссылается. Строки уже нет — ничего."""
    row = state.DB.execute("SELECT source_media_id, result_media_id, listen_media_id, legacy_result IS NOT NULL AS legacy"
                           " FROM transcripts WHERE id = ? AND user_id = ?",
                           (item_id, user_id)).fetchone()
    if row is None:
        return
    extras = state.DB.execute("SELECT media_id FROM transcript_files WHERE transcript_id = ? AND user_id = ?",
                              (item_id, user_id)).fetchall()
    with sections.transaction():
        if row["legacy"]:
            state.DB.execute("DELETE FROM mcp_section_jobs WHERE id = ? AND user_id = ? AND section = 'transcribe'",
                             (item_id, user_id))
        state.DB.execute("DELETE FROM transcripts WHERE id = ?", (item_id,))
    files = {row["source_media_id"], row["result_media_id"], row["listen_media_id"]} | {file["media_id"] for file in extras}
    for media_id in files - {None, ""}:
        if not media.referenced(user_id, media_id):
            await media.delete_async(user_id, media_id)
    log.info("расшифровка %s: удалена", item_id[:8])


def _stem(name: str) -> str:
    return name.rsplit(".", 1)[0] if "." in name else name


@router.post("/{tid}/attachments", status_code=201)
async def to_chat(tid: str, request: Request):
    """Расшифровка с правками — неотправленным документом чата («<имя записи>.txt», свой файл): дальше
    это обычное вложение (крестик, уборка, отправка, предел контекста). Ссылка на запись —
    `source_transcript_id`; к нелокальной модели его ход пускает только с `external_ok` (chat.create_turn)."""
    uid = request.state.user.id
    row = _done(uid, tid)
    mcp_sections.require_media_share(row)
    segments = view(row, await result_of(uid, row))
    head = f"Расшифровка «{row['name']}»" + (f" · {exports.stamp(row['duration'])}" if row["duration"] else "")
    text = f"{head}\n\n{exports.txt(segments)}"
    if len(text) > documents.TEXT_MAX_CHARS:
        raise HTTPException(413, {"code": "too_big", "message": (
            f"расшифровка длиннее {documents.TEXT_MAX_CHARS:,} знаков — в чат её не передать".replace(",", " "))})
    name = f"{_stem(row['name'])}.txt"
    try:
        media_id = await media.save_async(uid, text.encode("utf-8"), "text/plain", name)
    except media.StorageError as e:
        raise HTTPException(503, {"code": "storage", "message": str(e)}) from None
    att_id = uuid.uuid4().hex
    state.DB.execute("INSERT INTO attachments(id, user_id, message_id, kind, name, media_id, text, chars, created,"
                     " source_transcript_id) VALUES (?, ?, NULL, 'document', ?, ?, ?, ?, ?, ?)",
                     (att_id, uid, name, media_id, text, len(text), clock.NOW(), tid))
    log.info("вложение %s: из расшифровки %s, %d знаков", att_id[:8], tid[:8], len(text))
    return {"id": att_id, "kind": "document", "name": name, "chars": len(text), "media_id": media_id, "text": text,
            "tokens": chat.estimate_tokens([{"role": "user", "content": text}])}


@router.get("/{tid}/export")
async def export(tid: str, request: Request, format: str = Query(..., pattern="^(txt|docx|srt)$"),  # noqa: A002
                 lang: exports.Lang = "ru"):
    """Готовая расшифровка файлом: имя — по записи («Звонок.m4a» → «Звонок.docx»); метки «Собеседник N» —
    на языке `lang` (exports.Lang), имена собеседников — как есть."""
    uid = request.state.user.id
    row = _done(uid, tid)
    result = await result_of(uid, row)
    segments = view(row, result)
    stem = _stem(row["name"])
    if format == "docx":
        body = exports.docx(segments, stem, lang)
    else:
        body = (exports.txt(segments, lang) if format == "txt"
                else exports.srt(segments, result.get("raw"), lang)).encode("utf-8")
    return Response(body, media_type=exports.TYPES[format],
                    headers={"Content-Disposition": media.disposition(f"{stem}.{format}"), "Cache-Control": "no-store"})
