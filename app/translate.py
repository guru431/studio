"""Перевод (спека 2026-10-28-studio-translator-design, 6.3, 6.7, 6.9): записи, задания, API раздела.

1. Запись — строка `translations` (вид `text`, `file`, `photo`), куски — `translation_parts` (n с 1): `waiting`
   ждёт перевода, `done` — с переводом, `failed` — со словами. Куски — `translate_text.split` исходника, у
   снимка — блоки с рамкой (`box`, разделитель `\\n`). `parts` — число кусков, `done_parts` — готовых;
   `text` — склейка готовых кусков подряд (`joined`), пишется итогом задания — по готовности, по остановке и
   по ошибке: переведённое до обрыва видно и ищется.
2. Задания пользователя — двумя полосами (`lane_of`): `text` — текст из поля, `file` — файлы и снимки. В
   полосе одно задание идёт (`RUNNERS` — раннер на пару пользователь и полоса, `kick`), ждущих — не больше
   QUEUE_MAX; полосы друг друга не ждут, разные пользователи — параллельно.
3. Задание (`run`): язык исходника — выбранный, определённый раньше или ответом модели (`translate_text.detect`),
   язык перевода — `redirect` (совпал с целевым — на английский, английский — на русский); у «Продолжить» оба
   уже в строке. Локальная модель — сначала release моделей картинок (иначе ждала бы карту под арендой
   Lustify), один раз на задание. Затем куски `waiting` по порядку потоком (`job.live` — перевод идущего куска
   для страницы); указание куска несёт конец перевода предыдущего готового (`_context`, `translate_text.tail`) —
   кроме Cleaner и блоков снимка. 503 — ждать и повторять раз в RETRY_SEC до WAIT_MAX_SEC («жду карту · м:сс»);
   обрезанный ответ — кусок пополам, половинки по очереди (их обрезка — ошибка); прочий отказ — кусок `failed`,
   запись — ошибка «кусок n из N: …», дальше не идёт.
4. «Остановить» (`request_cancel`): ждущий — сразу «остановлено»; идущий — `cancelling`: запрос к модели шлюза
   (кусок, определение языка) и пауза ожидания карты обрываются сразу (`_abortable`, и до первой дельты: обрыв
   шлюз дальше не передаёт, карту он не держит — модель дочитает сама); путь Cleaner — на следующем тексте; готовые
   куски остаются. Перезапуск службы — недоделанное и ждущее становится ошибкой «прервано» (`recover`).
5. «Продолжить» (`resume`) — та же модель и тот же язык, только непереведённые куски: `failed` снова `waiting`.
6. Файл (спека 6.4) — PDF, DOCX, TXT, MD: текст `documents.extract`, файл — в `media`. PDF со страницами без слоя
   при подключении «Сканов» через сервер (`ocr.plan_pages`) — обычный документ «Сканов» (`origin` section, тот же
   файл) в очереди распознавания пользователя, запись — без исходника, со `scan_id`. Её задание (`_await_scan`)
   ждёт скан раз в POLL_SEC (этап — страницы), берёт его текст (`_scan_source`: без пометок нераспознанных —
   их число итогом записи «не распознано страниц: k из n», `_scan_notice`) в исходник и куски и
   зовёт модель только после `ocr.idle`: карту освобождает раннер «Сканов» (`free_card`, `_settle`), и модель
   перевода иначе ждала бы её под арендой слота ocr. Скан удалён, с ошибкой, отменён или без единой страницы с
   текстом — ошибка записи «скан не распознан: …»; «Остановить» во время ожидания отменяет и скан. PDF со
   страницами-сканами без такого подключения — отказ загрузки, и когда сканы — только часть страниц.
7. Снимок (спека 6.5, 6.6) — PNG, JPEG, WebP при подключении «Сканов» через сервер: на шару — только PNG после
   поворота по EXIF (`ocr_render.photo_png`), его же байты уходят в распознавание и показываются — рамки лягут на
   свои места. Задание (`_spot`) распознаёт его одним запросом `/pages/ocr` с указанием `translate_spot.PROMPT`
   под `ocr.borrowed` (free_card до, release слота ocr после, учёт в `ocr.EXTERNAL`), строки собирает в блоки
   (`translate_spot.group`) — куски с рамкой; текста нет — запись «готово» со словами, без модели; текст без
   координат — ошибка NO_BOXES (повтор может помочь). Модель — после
   `ocr.idle`. Блоки переводятся пачками соседних до CHUNK_CHARS одним нумерованным запросом (`_blocks`); номера
   вернулись не все — каждый блок пачки отдельно.
8. Повтор (спека 6.2) — новая запись из прежней: скан записи готов — его текст сейчас; иначе исходник известен —
   он же (у снимка — блоки с рамками), без нового распознавания; иначе файл с шары проходит путь загрузки заново.
   Выгрузка — txt, md и docx перевода (txt и docx через `md_plain` — только у перевода скана: прочее — не Markdown).
9. Журнал — только id, коды и числа: текст, имя файла, языки исходника туда не пишутся. База — только с цикла
   событий.
10. API раздела — `router` (`/api/translate`, вторая половина файла): языки, глоссарий и тон учётки, перевод
   текста и файла, лента, запись с кусками (`?from=` — только новые), остановка, «Продолжить», повтор, выгрузка,
   удаление.
11. Глоссарий и тон (`preferences`): пары `translate_glossary` и `users.translate_tone` читаются в начале задания
   (`run`) и идут в каждый запрос куска, блоков снимка и прежнего Cleaner — в указание только пары, встретившиеся в
   тексте запроса (`translate_text.terms`). Инструмент MCP получает эти указания, если объявляет строку `instructions`.
   В журнал — только число пар.
"""
import asyncio
import json
import logging
import re
import uuid
from dataclasses import dataclass
from itertools import groupby
from pathlib import PurePosixPath

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import Response
from pydantic import BaseModel, Field

import auth
import chat
import cleaner_route
import card
import clock
import connections
import db
import documents
import document_layout
import office_preview
import exports
import images
import lock_policy
import mcp_sections
import protected_policy
import media
import operations
import ocr
import ocr_render
import push
import search
import sections
import state
import translate_spot
import translate_text

QUEUE_MAX = 5
RUNNING = ("queued", "working", "cancelling")
TERMINAL = ("done", "error", "cancelled")
RETRY_SEC = 15
WAIT_MAX_SEC = 1800
POLL_SEC = 1
#: распознавание снимка короче — модели картинок, отпущенные free_card перед ним, перед переводом не отпускают
#: снова; не короче (хоть одна пауза 503 — карту кто-то держал, холодный старт слота) — за это время мог начаться
#: Lustify, и локальная модель ждала бы карту под его арендой
FREED_FRESH_SEC = 15
QUEUED = "в очереди"
#: этап записи-файла, что ждёт свой скан (`_await_scan`): карту держит распознавание, не перевод (`card`)
SCANNING = "распознаю · стр."
CANCELLING = "останавливаю"
CANCELLED = "остановлено"
DONE = "готово"
INTERRUPTED = "прервано перезапуском студии"
LOST = "задание потеряно — переведите заново"
NO_CONNECTION = "подключение перевода удалено — переведите заново"
SCAN_FAILED = "скан не распознан"
PHOTO_FAILED = "снимок не распознан"
NO_TEXT = "текст на снимке не найден"
NO_BOXES = "распознавание вернуло текст без координат — попробуйте ещё раз"
NAME_CHARS = 60                 # имя текстовой записи — начало первой строки исходника
HEAD_CHARS = 200                 # начало исходника и перевода в ленте
#: полоса → виды записей в ней
LANES = {"text": ("text",), "file": ("file", "photo")}
#: заголовок страницы исходника скана (`ocr.attachment_text`): определению языка — не текст документа; его номер —
#: какие страницы скана в исходнике есть (`_missing`)
_PAGE_HEAD = re.compile(r"^Страница (\d+)\n\n", re.M)
UNREAD = "не распознано страниц: {} из {}"
SCAN_REVIEW = "нужно сверить со сканом: {} из {} стр."

log = logging.getLogger("studio")


class _Cancelled(Exception):
    """Остановка человеком, замеченная между шагами или на дельте потока."""


@dataclass
class Job:
    id: str
    user_id: int
    conn: object
    model: str
    ocr_conn: object = None       # подключение «Сканов» — распознавание скана и снимка
    ocr_model: str | None = None
    stage: str = QUEUED
    stage_at: float = 0.0
    live: str = ""                # перевод идущего куска по мере генерации
    cancel: bool = False          # «Остановить»: бросить идущий кусок, готовые оставить
    stopped: bool = False         # stop_user: раннер оборван, итог — «остановлено»
    freed: bool = False           # модели картинок отпущены перед локальной моделью
    request: "asyncio.Task | None" = None   # идущий запрос к модели шлюза — его обрывает «Остановить» (`_abortable`)
    glossary: tuple = ()          # пары «термин → перевод» учётки на начало задания (`preferences`)
    tone: str = ""                # тон перевода учётки: ключ `translate_text.TONES` или пусто
    subtitle: bool = False
    mcp_source: "dict | None" = None


#: записи в очереди и в работе (снимок подключения — для раннера); кончившееся уходит
JOBS: dict[str, Job] = {}
#: раннер полосы пользователя: (пользователь, полоса) → задача
RUNNERS: dict[tuple[int, str], asyncio.Task] = {}


def lane_of(kind: str) -> str:
    return "text" if kind == "text" else "file"


def _lane_kinds(lane: str) -> str:
    return "(" + ", ".join(f"'{k}'" for k in LANES[lane]) + ")"


# ---- записи ----------------------------------------------------------------------

def _check_queue(user_id: int, lane: str) -> None:
    waiting = state.DB.execute(f"SELECT count(*) FROM translations WHERE user_id = ? AND state = 'queued'"
                               f" AND kind IN {_lane_kinds(lane)}", (user_id,)).fetchone()[0]
    if waiting >= QUEUE_MAX:
        raise HTTPException(409, {"code": "busy", "message": (
            f"в очереди уже {QUEUE_MAX} переводов — дождитесь их или остановите")})


def _chunks(source: str) -> list[tuple]:
    """Строки кусков исходника: (текст, разделитель после, рамки нет)."""
    return [(c, sep, None) for c, sep in translate_text.split(source, translate_text.CHUNK_CHARS)]


def create(user_id: int, conn, model: str, *, kind: str, name: str, source_lang: str, target_lang: str,
           source: "str | None", source_media_id: "str | None" = None, scan_id: "str | None" = None,
           blocks: "list[dict] | None" = None, ocr_conn=None, ocr_model=None, mcp_source=None) -> str:
    """Запись в очередь своей полосы (раннер — `kick`). Куски — `blocks` (`{"source", "box"}`) или нарезка
    `source` (уже `normalize`); исходник ещё не известен (скан) — кусков нет. Ждущих уже QUEUE_MAX — 409 busy."""
    operations.check(user_id)
    _check_queue(user_id, lane_of(kind))
    if blocks is not None:
        rows = [(b["source"], "\n", json.dumps(b["box"])) for b in blocks]
    else:
        rows = _chunks(source) if source else []
    tid, now = uuid.uuid4().hex, clock.NOW()
    state.DB.execute("BEGIN")
    try:
        state.DB.execute("INSERT INTO translations(id, user_id, kind, connection_id, model, source_lang, target_lang,"
                         " name, source_media_id, scan_id, source, parts, state, detail, created, cleaner_used, mcp_source)"
                         " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'queued', ?, ?, ?, ?)",
                         (tid, user_id, kind, conn.id if conn else None, model, source_lang, target_lang, name, source_media_id,
                          scan_id, source, len(rows), QUEUED, now, int(conn is not None and (conn.cleaner or conn.routed)),
                          json.dumps(mcp_source) if mcp_source else None))
        state.DB.executemany("INSERT INTO translation_parts(translation_id, n, source, sep, box, state)"
                             " VALUES (?, ?, ?, ?, ?, 'waiting')",
                             [(tid, n, *row) for n, row in enumerate(rows, 1)])
        state.DB.execute("COMMIT")
    except BaseException:
        state.DB.execute("ROLLBACK")
        raise
    JOBS[tid] = Job(id=tid, user_id=user_id, conn=conn, model=model, ocr_conn=ocr_conn, ocr_model=ocr_model,
                    stage_at=now, mcp_source=mcp_source)
    log.info("перевод %s: в очереди, %d кусков", tid[:8], len(rows))
    return tid


def preferences(user_id: int) -> tuple[tuple, str]:
    """Глоссарий учётки — пары (термин, перевод) по порядку — и тон перевода (`translate_text.TONES` или пусто)."""
    pairs = tuple((r["term"], r["translation"]) for r in state.DB.execute(
        "SELECT term, translation FROM translate_glossary WHERE user_id = ? ORDER BY n", (user_id,)))
    tone = state.DB.execute("SELECT translate_tone FROM users WHERE id = ?", (user_id,)).fetchone()
    return pairs, tone[0] if tone is not None else ""


def kick(user_id: int, lane: str) -> None:
    """Раннер полосы пользователя, если его нет (с цикла событий)."""
    task = RUNNERS.get((user_id, lane))
    if task is None or task.done():
        RUNNERS[(user_id, lane)] = asyncio.create_task(_runner(user_id, lane))


def _clock(sec: float) -> str:
    s = max(0, int(sec))
    return f"{s // 60}:{s % 60:02d}"


def detail(job: Job) -> str:
    """Состояние идущей записи словами: ожидание карты — со временем."""
    if job.stage == "жду карту":
        return f"{job.stage} · {_clock(clock.NOW() - job.stage_at)}"
    return job.stage


def joined(tid: str) -> str:
    """Перевод готовых кусков по порядку до первого неготового, с разделителями между ними."""
    out = []
    for p in state.DB.execute("SELECT state, text, sep FROM translation_parts WHERE translation_id = ? ORDER BY n",
                              (tid,)):
        if p["state"] != "done":
            break
        out += [p["text"], p["sep"]]
    return "".join(out[:-1])


def _store(job: Job) -> None:
    state.DB.execute("UPDATE translations SET detail = ? WHERE id = ? AND state = 'working'", (job.stage, job.id))


def _finish(tid: str, state_: str, detail_: str) -> None:
    """Итог записи одним UPDATE — с переводом готовых кусков (поиск видит и недоделанное)."""
    changed = state.DB.execute("UPDATE translations SET state = ?, detail = ?, finished = ?, text = ?"
                               " WHERE id = ? AND finished IS NULL",
                               (state_, detail_, clock.NOW(), joined(tid) or None, tid)).rowcount
    if changed:
        push.job_finished("translations", tid)


def _check(job: Job) -> None:
    if job.cancel:
        raise _Cancelled


async def _abortable(job: Job, coro):
    """Запрос к модели шлюза и пауза ожидания карты — дочерней задачей: «Остановить» (`request_cancel`) её
    отменяет сразу, не дожидаясь первой дельты (холодный старт локальной модели — минуты). Карту под чат шлюз не
    держит, ждать незачем; у распознавания так нельзя — шлюз досчитывает страницу. Обрыв остановкой — _Cancelled;
    обрыв самого раннера (`stop`, `stop_user`) — CancelledError дальше."""
    if job.cancel:
        coro.close()
        raise _Cancelled
    task = asyncio.ensure_future(coro)
    job.request = task
    try:
        return await task
    except asyncio.CancelledError:
        if job.cancel and task.cancelled() and not asyncio.current_task().cancelling():
            raise _Cancelled from None
        raise
    finally:
        job.request = None


# ---- задание ---------------------------------------------------------------------

async def _busy(job: Job, waited: "tuple[float, float] | None") -> tuple[float, float]:
    """503 шлюза: пауза RETRY_SEC с этапом «жду карту · м:сс» от первого отказа; дольше WAIT_MAX_SEC — ошибка,
    остановка — сразу после паузы. Срок не идёт, пока карту держит своё распознавание пользователя
    (`ocr.holding`: следующий его скан, другой снимок): её освободит его конец, а не «попробуйте позже». Итог —
    (начало ожидания для слов, начало отсчёта срока)."""
    now = clock.NOW()
    shown, counted = waited or (now, now)
    if ocr.holding(job.user_id, job.id):
        counted = now
    if now - counted >= WAIT_MAX_SEC:
        raise translate_text.TranslateError(f"карта занята дольше {WAIT_MAX_SEC // 60} минут — попробуйте позже")
    stage = job.stage
    job.stage, job.stage_at = "жду карту", shown
    _store(job)
    await _abortable(job, clock.SLEEP(RETRY_SEC))
    _check(job)
    job.stage = stage
    _store(job)
    return shown, counted


async def _remote(job: Job) -> "str | None":
    """Контекст Cleaner записи (`cleaner_route.context`): весь перевод — один чат Cleaner, и кусок, и определение
    языка. У подключения не через Cleaner — None. Не настроенный или недоступный Cleaner — отказ словами, запроса нет."""
    if not job.conn.routed:
        return None
    try:
        remote = await cleaner_route.context(job.conn, "translate", job.id)   # короткий запрос: не прерывается
    except HTTPException as e:
        raise translate_text.TranslateError(e.detail["message"]) from None
    _check(job)
    return remote


async def _attempt(job: Job, text: str, origin: str, lang: str, blocks: bool = False, context: str = "") -> str:
    """Перевод текста одним запросом; 503 — ждать и повторять (остановка между попытками — сразу).
    Дельты дописываются к `job.live` после уже готового (половинка обрезанного куска); у нумерованного
    списка блоков (`blocks`) — нет: «[1] …» — не перевод для показа. `context` — конец перевода предыдущего
    куска (`translate_text.tail`); через прежний Cleaner (`conn.cleaner`) — не идёт: это восстановленный им текст,
    а он проверяет только то, что ему прислали как данные хода. Подключение через Cleaner (`conn.routed`) — как
    обычное: кусок идёт в шлюз Cleaner в контексте записи (`_remote`)."""
    head, waited = job.live, None

    def on_delta(piece: str) -> None:
        _check(job)                                   # «Остановить» — поток бросается на следующей дельте
        if not blocks:
            job.live += piece

    while True:
        job.live = head
        try:
            if job.conn.cleaner:
                import cleaner_client as cleaner

                def on_text(value):
                    _check(job)
                    if not blocks:
                        job.live = head + value

                try:
                    system = translate_text.system_prompt(origin, lang, blocks,
                                                          glossary=translate_text.terms(job.glossary, text), tone=job.tone)
                    if job.subtitle and (hint := translate_text.subtitle_instructions(lang)):
                        system += "\n" + hint
                    answer = await cleaner.translate(job.conn, job.id, job.model, system, text, on_text)
                except HTTPException as exc:
                    raise translate_text.TranslateError(exc.detail["message"]) from None
                # как у шлюза (`translate_text.chunk`): без ограды, в NFC (в поиск), пустой — не перевод
                answer = documents.nfc(translate_text.unwrap(answer, text).strip())
                if not answer:
                    raise translate_text.TranslateError(translate_text.EMPTY)
                return answer
            remote = await _remote(job)
            return await _abortable(job, translate_text.chunk(job.conn, job.model, text, origin, lang, on_delta,
                                                              blocks=blocks, context=context, remote=remote,
                                                              subtitle=job.subtitle,
                                                              glossary=job.glossary, tone=job.tone))
        except translate_text.ContextLost:
            cleaner_route.forget(job.conn, "translate", job.id)       # следующий запрос создаст новый контекст
            raise
        except translate_text.Busy:
            waited = await _busy(job, waited)


async def _mcp_chunk(job: Job, text: str, origin: str, lang: str, context: str) -> str:
    source, uid = job.mcp_source, job.user_id
    try:
        async with mcp_sections.media_tool(uid, "translate", source) as (session, tool, listed):
            props = tool["schema"].get("properties", {})
            maximum = props.get("text", {}).get("maxLength")
            pieces = translate_text.split(text, maximum) if type(maximum) is int and 0 < maximum < len(text) else [(text, "")]
            schema = props.get("instructions", {})
            with_instructions = schema.get("type") == "string" and not schema.keys() & {"enum", "const", "pattern"}
            default_instructions = schema.get("default")
            user_instructions = source["arguments"].get(
                "instructions", default_instructions if isinstance(default_instructions, str) else "")
            if schema.get("type") == "string" and not isinstance(user_instructions, str):
                raise translate_text.TranslateError("Значение «instructions» должно быть строкой")
            output = []
            for index, (piece, sep) in enumerate(pieces):
                values = {**source["arguments"], "text": piece, "source_lang": origin, "target_lang": lang,
                          "source_language": origin, "target_language": lang}
                if with_instructions:
                    if index and translate_text.repeats(pieces[index - 1][0], piece):
                        context = ""
                    extra = translate_text.prompt_additions(context=context, tone=job.tone,
                                                            glossary=translate_text.terms(job.glossary, piece))
                    if extra:
                        values["instructions"] = f"{user_instructions}\n\n{extra}" if user_instructions else extra
                args = mcp_sections.media_arguments("translate", tool, values, set())
                result = await mcp_sections.media_result(uid, "translate", source, session, tool, listed, args)
                data = result.get("structuredContent")
                answer = mcp_sections.result_text(data) if isinstance(data, dict) else mcp_sections.first_text(result)
                if not answer.strip():
                    raise translate_text.TranslateError(translate_text.EMPTY)
                answer = documents.nfc(answer.strip())
                if with_instructions:
                    answer = translate_text.without_echo(answer, context)
                    context = translate_text.tail(answer)
                output.append(answer + sep)
            return "".join(output)
    except HTTPException as exc:
        message = exc.detail.get("message") if isinstance(exc.detail, dict) else None
        raise translate_text.TranslateError(message or "сбой MCP") from None


async def _chunk(job: Job, text: str, origin: str, lang: str, context: str = "") -> str:
    """Кусок; обрезанный ответ — пополам, половинки по очереди (их обрезка — ошибка `Cut`): вторая — с концом
    перевода первой как контекстом."""
    if job.mcp_source:
        return await _abortable(job, _mcp_chunk(job, text, origin, lang, context))
    try:
        return await _attempt(job, text, origin, lang, context=context)
    except translate_text.Cut:
        out = job.live = ""
        halves = translate_text.split(text, max(1, len(text) // 2))
        for i, (half, sep) in enumerate(halves):
            done = await _attempt(job, half, origin, lang, context=context)
            following = halves[i + 1][0] if i + 1 < len(halves) else ""
            context = "" if translate_text.repeats(half, following) else translate_text.tail(done)
            out += done + sep
            job.live = out
        return out


async def _languages(job: Job, row) -> tuple[str, str]:
    """(язык исходника для указания, язык перевода): у «Продолжить» оба уже в строке — без нового запроса."""
    origin = row["source_lang"]
    if origin == translate_text.AUTO:
        origin = row["detected_lang"]
        if origin is None and row["result_lang"] is None and job.conn is not None:
            # Cleaner receives every model-bound text through its checked request API, including language detection.
            # The translation prompt already supports AUTO; do not send a separate unreviewed request.
            sample = row["source"] if row["scan_id"] is None else _PAGE_HEAD.sub("", row["source"])
            remote = await _remote(job)
            origin = (None if job.conn.cleaner
                      else await _abortable(job, translate_text.detect(job.conn, job.model, sample, remote)))
            state.DB.execute("UPDATE translations SET detected_lang = ? WHERE id = ?", (origin, job.id))
        origin = origin or translate_text.AUTO
    lang = row["result_lang"]
    if lang is None:
        lang = (row["target_lang"] if origin == translate_text.AUTO
                else translate_text.redirect(origin, row["target_lang"]))
        state.DB.execute("UPDATE translations SET result_lang = ? WHERE id = ?", (lang, job.id))
    return origin, lang


async def _cancel_scan(user_id: int, scan_id: str) -> None:
    try:
        await ocr.request_cancel(user_id, scan_id)
    except HTTPException:                        # документ уже удалён
        pass


async def _await_scan(job: Job, row):
    """Скан записи-файла: ждать документ «Сканов» раз в POLL_SEC (этап — страница в работе), готовый — его текст
    в исходник и куски; затем ждать `ocr.idle` (раннер «Сканов» освобождает слот ocr). Итог — строка записи заново."""
    sid = row["scan_id"]
    while True:
        if job.cancel:                           # «Остановить» — и скан: его ждал только перевод
            await _cancel_scan(job.user_id, sid)
            raise _Cancelled
        scan = state.DB.execute("SELECT state, detail FROM scans WHERE id = ? AND user_id = ?",
                                (sid, job.user_id)).fetchone()
        if scan is None:
            raise translate_text.TranslateError(f"{SCAN_FAILED}: документ удалён")
        if scan["state"] in ("error", "cancelled"):
            raise translate_text.TranslateError(f"{SCAN_FAILED}: {scan['detail']}")
        if scan["state"] == "done":
            break
        done, pages = ocr.progress([sid])
        stage = f"{SCANNING} {min(done + 1, pages)} из {pages}" if pages else "распознаю"
        if stage != job.stage:
            job.stage = stage
            _store(job)
        await clock.SLEEP(POLL_SEC)
    unread = _unread(sid)
    if unread is not None:
        raise translate_text.TranslateError(f"{SCAN_FAILED}: {unread}")
    source = _scan_source(sid)
    if len(source) > translate_text.TEXT_MAX:
        raise translate_text.TranslateError(TOO_LONG)
    rows = _chunks(source)
    _set_source(job, source, rows)
    log.info("перевод %s: скан готов, %d знаков, %d кусков", job.id[:8], len(source), len(rows))
    return await _await_idle(job)


def _scan_source(sid: str) -> str:
    """Исходник из готового скана: страницы с текстом под «Страница N», предупреждения — в `_scan_notice`."""
    return translate_text.normalize(ocr.attachment_text(sid, marks=False))


def _scan_notice(row) -> "str | None":
    """Итог перевода скана: пропущенные страницы и страницы исходника с предупреждением OCR."""
    if row["scan_id"] is None or row["source"] is None:
        return None
    scan = state.DB.execute("SELECT pages FROM scans WHERE id = ?", (row["scan_id"],)).fetchone()
    if scan is None:
        return None
    present = {int(n) for n in _PAGE_HEAD.findall(row["source"])}
    pages = state.DB.execute("SELECT n, state, detail FROM scan_pages WHERE scan_id = ?"
                             " AND state IN ('done', 'layer', 'failed')", (row["scan_id"],)).fetchall()
    missing = sum(p["n"] not in present for p in pages)
    review = sum(p["n"] in present and p["state"] != "failed" and bool(p["detail"]) for p in pages)
    if review:
        return SCAN_REVIEW.format(missing + review, scan["pages"])
    return UNREAD.format(missing, scan["pages"]) if missing else None


def _unread(sid: str) -> "str | None":
    """Готовый скан без единой страницы с текстом (распознанной или слоя) — слова (отказ первой нераспознанной
    или «текст не найден»): переводить нечего, кроме пометок. Есть текст — None."""
    pages = state.DB.execute("SELECT state, detail FROM scan_pages WHERE scan_id = ? ORDER BY n", (sid,)).fetchall()
    if any(p["state"] in ("done", "layer") for p in pages):
        return None
    failed = next((p for p in pages if p["state"] == "failed"), None)
    return failed["detail"] if failed is not None and failed["detail"] else "текст не найден"


def _set_source(job: Job, source: str, rows: list[tuple]) -> None:
    """Распознанный исходник и его куски — одной транзакцией."""
    state.DB.execute("BEGIN")
    try:
        state.DB.execute("UPDATE translations SET source = ?, parts = ? WHERE id = ?", (source, len(rows), job.id))
        state.DB.executemany("INSERT INTO translation_parts(translation_id, n, source, sep, box, state)"
                             " VALUES (?, ?, ?, ?, ?, 'waiting')", [(job.id, n, *r) for n, r in enumerate(rows, 1)])
        state.DB.execute("COMMIT")
    except BaseException:
        state.DB.execute("ROLLBACK")
        raise


async def _await_idle(job: Job):
    """Модель — только после `ocr.idle`: иначе локальная ждала бы карту под арендой слота ocr. Итог — строка
    записи заново."""
    job.stage = "готовлю"
    _store(job)
    while not ocr.idle(job.user_id):
        _check(job)
        await clock.SLEEP(POLL_SEC)
    return state.DB.execute("SELECT * FROM translations WHERE id = ?", (job.id,)).fetchone()


async def _read_source(job: Job, media_id: str) -> bytes:
    """Файл записи; нет или шара не отвечает — отказ словами."""
    try:
        return await _read_media(job.user_id, media_id)
    except HTTPException as e:
        raise translate_text.TranslateError(e.detail["message"]) from None


async def _spotted(job: Job, png: bytes) -> str:
    """Ответ распознавания снимка с координатами; 503 — ждать и повторять, как кусок."""
    waited = None
    while True:
        try:
            protected = job.conn is not None and (job.conn.routed or cleaner_route.dialog_routed(job.user_id, job.conn.id))
            cleaner_route.refuse_ocr(job.ocr_conn, protected)
            return await ocr.recognize(job.ocr_conn, png, translate_spot.PROMPT, model=job.ocr_model)
        except HTTPException as e:
            raise ocr.OcrError(e.detail["message"]) from None
        except ocr.Busy:
            waited = await _busy(job, waited)


async def _spot(job: Job, row):
    """Снимок без исходника: распознать под учётом карты (`ocr.borrowed`), блоки — в исходник и куски с рамкой.
    Текста нет — None (запись «готово» без модели); иначе — строка записи после `ocr.idle`."""
    job.stage = "распознаю снимок"
    _store(job)
    png = await _read_source(job, row["source_media_id"])
    _check(job)
    freed_at = clock.NOW()                           # free_card — в начале borrowed
    try:
        async with ocr.borrowed(job.id, job.user_id, job.ocr_conn):
            content = await _spotted(job, png)
            _check(job)                              # ответ остановленного — выбросить
    except ocr.PageFailed as e:
        if str(e) != ocr.EMPTY:
            raise translate_text.TranslateError(f"{PHOTO_FAILED}: {e}") from None
        content = ""
    except ocr.OcrError as e:
        raise translate_text.TranslateError(f"{PHOTO_FAILED}: {e}") from None
    if (job.conn is not None and job.ocr_conn.kind == "srvllm" and job.ocr_conn.base_url == job.conn.base_url
            and clock.NOW() - freed_at < FREED_FRESH_SEC):
        job.freed = True                             # free_card того же шлюза только что отпустил модели картинок
    blocks = translate_spot.group(translate_spot.parse(content))
    log.info("перевод %s: снимок, %d блоков", job.id[:8], len(blocks))
    if not blocks:
        if content.strip():                          # текст есть, координат нет — повтор может помочь
            raise translate_text.TranslateError(NO_BOXES)
        return None
    source = "\n".join(b["source"] for b in blocks)
    _set_source(job, source, [(b["source"], "\n", json.dumps(b["box"])) for b in blocks])
    return await _await_idle(job)


def _done(job: Job, n: int, text: str) -> None:
    state.DB.execute("UPDATE translation_parts SET state = 'done', text = ?, detail = NULL"
                     " WHERE translation_id = ? AND n = ?", (text, job.id, n))
    state.DB.execute("UPDATE translations SET done_parts = done_parts + 1 WHERE id = ?", (job.id,))


def _failed(job: Job, n: int, parts: int, e: Exception) -> translate_text.TranslateError:
    state.DB.execute("UPDATE translation_parts SET state = 'failed', detail = ? WHERE translation_id = ? AND n = ?",
                     (str(e), job.id, n))
    return translate_text.TranslateError(f"кусок {n} из {parts}: {e}")


def _context(job: Job, n: int, source: str) -> str:
    """Контекст куска n: конец перевода куска n − 1, если он готов (и у «Продолжить» — из базы). Пусто — через
    Cleaner (`_attempt`) и у куска, чей исходник начат последним предложением прежнего (`translate_text.repeats`)."""
    if n < 2 or (job.conn is not None and job.conn.cleaner):
        return ""
    row = state.DB.execute("SELECT source, text FROM translation_parts WHERE translation_id = ? AND n = ?"
                           " AND state = 'done'", (job.id, n - 1)).fetchone()
    if row is None or translate_text.repeats(row["source"], source):
        return ""
    return translate_text.tail(row["text"] or "")


async def _part(job: Job, n: int, source: str, parts: int, origin: str, lang: str, context: str = "") -> None:
    """Один кусок (или блок снимка) — своим запросом; отказ — кусок `failed`, ошибка записи с его номером."""
    _check(job)
    job.stage, job.live = f"перевожу · {n} из {parts}", ""
    _store(job)
    try:
        text = await _chunk(job, source, origin, lang, context)
    except translate_text.TranslateError as e:
        raise _failed(job, n, parts, e) from e
    _check(job)                                  # ответ остановленного — выбросить
    _done(job, n, text)
    job.live = ""


def _batches(waiting: list) -> list[list]:
    """Соседние блоки пачками суммой не длиннее CHUNK_CHARS (длинный блок — пачка сам)."""
    out: list[list] = []
    for part in waiting:
        if out and out[-1][-1]["n"] + 1 == part["n"] and sum(len(p["source"]) for p in out[-1]) + len(
                part["source"]) <= translate_text.CHUNK_CHARS:
            out[-1].append(part)
        else:
            out.append([part])
    return out


async def _blocks(job: Job, waiting: list, parts: int, origin: str, lang: str) -> None:
    """Блоки снимка: пачка — одним нумерованным запросом; номера вернулись не все или ответ обрезан — каждый
    блок пачки отдельно. Каждый блок — свой кусок `done`."""
    for batch in _batches(waiting):
        if len(batch) == 1:
            await _part(job, batch[0]["n"], batch[0]["source"], parts, origin, lang)
            continue
        _check(job)
        first, last = batch[0]["n"], batch[-1]["n"]
        job.stage, job.live = f"перевожу · {first}–{last} из {parts}", ""
        _store(job)
        try:
            answer = await _attempt(job, translate_text.numbered([p["source"] for p in batch]), origin, lang,
                                    blocks=True)
            texts = translate_text.parse_numbered(answer, len(batch))
        except translate_text.Cut:
            texts = None
        except translate_text.TranslateError as e:
            raise _failed(job, first, parts, e) from e
        _check(job)                              # ответ остановленного — выбросить
        if texts is None:
            log.info("перевод %s: номера блоков %d–%d не сошлись — по одному", job.id[:8], first, last)
            for p in batch:
                await _part(job, p["n"], p["source"], parts, origin, lang)
            continue
        for p, text in zip(batch, texts):
            _done(job, p["n"], text)


async def _subtitles(job, waiting, parts, origin, lang):
    # Reuse translations only inside this document. The timing budget belongs to each occurrence.
    unique = {}
    for part in waiting:
        unique.setdefault(part["source"], part)
    await _blocks(job, list(unique.values()), parts, origin, lang)
    cached = {p["n"]: p["text"] for p in state.DB.execute(
        "SELECT n,text FROM translation_parts WHERE translation_id=? AND state='done'", (job.id,))}
    for part in waiting:
        first = unique[part["source"]]["n"]
        value = cached[first]
        budget = json.loads(part["box"]).get("budget")
        if lang == "ru" and budget and len(value) > budget:
            for verbose, compact in (("в настоящее время", "сейчас"), ("в связи с тем, что", "потому что"),
                                     ("для того чтобы", "чтобы"), ("в том случае, если", "если")):
                if len(value) <= budget:
                    break
                value = re.sub(r"\b" + verbose + r"\b", lambda m: compact.capitalize() if m[0][0].isupper() else compact,
                               value, flags=re.I)
        if part["n"] != first:
            _done(job, part["n"], value)
        elif value != cached[first]:
            state.DB.execute("UPDATE translation_parts SET text=? WHERE translation_id=? AND n=?",
                             (value, job.id, first))


async def _translate(job: Job, row) -> "str | None":
    """Куски `waiting` по порядку; отказ куска — ошибка записи с его номером. Итог — слова «готово» иные, чем
    DONE (снимок без текста, нераспознанные страницы скана — `_missing`), или None."""
    if row["source"] is None:
        row = await (_await_scan(job, row) if row["scan_id"] is not None else _spot(job, row))
        if row is None:
            return NO_TEXT
    elif row["scan_id"] is not None and job.conn is not None and sections.is_local(job.conn, job.model, "translate"):
        row = await _await_idle(job)
    if (job.conn is not None and job.conn.kind == "srvllm"
            and sections.is_local(job.conn, job.model, "translate") and not job.freed):
        job.freed = True
        await images.free_models(job.conn)       # и до определения языка: оно — запрос к той же модели
    _check(job)                                  # «Остановить» до определения языка — без запроса к модели
    origin, lang = await _languages(job, row)
    waiting = state.DB.execute("SELECT n, source, box FROM translation_parts WHERE translation_id = ? AND state = 'waiting'"
                               " ORDER BY n", (job.id,)).fetchall()
    if (row["kind"] == "photo" or _layout(job.id)) and not job.mcp_source:
        if row["name"].lower().endswith(".srt") and waiting and json.loads(waiting[0]["box"]).get("layout") == ".srt":
            job.subtitle = True
            await _subtitles(job, waiting, row["parts"], origin, lang)
        else:
            await _blocks(job, waiting, row["parts"], origin, lang)
        return None
    for part in waiting:                         # у снимка контекста нет: блоки — отдельные надписи
        context = "" if row["kind"] == "photo" else _context(job, part["n"], part["source"])
        await _part(job, part["n"], part["source"], row["parts"], origin, lang, context)
    return _scan_notice(row)


async def run(job: Job) -> None:
    """Одна запись. Итог — в строку последним: перевод готовых кусков остаётся при любом исходе."""
    if JOBS.get(job.id) is not job:
        return
    job.stage, job.stage_at = "готовлю", clock.NOW()
    row = state.DB.execute("UPDATE translations SET state = 'working', detail = ?,"
                           " cleaner_used = CASE WHEN ? THEN 1 ELSE cleaner_used END"
                           " WHERE id = ? AND state = 'queued' AND finished IS NULL RETURNING *",
                           (job.stage, job.conn is not None and (job.conn.cleaner or job.conn.routed), job.id)).fetchone()
    if row is None:
        JOBS.pop(job.id)
        return
    outcome = ("error", INTERRUPTED)
    try:
        try:
            job.glossary, job.tone = preferences(job.user_id)
            outcome = ("done", await _translate(job, row) or DONE)
            log.info("перевод %s: готово", job.id[:8])
        except _Cancelled:
            outcome = ("cancelled", CANCELLED)
        except translate_text.TranslateError as e:
            outcome = ("error", str(e))
            log.info("перевод %s: ошибка %s", job.id[:8], type(e.__cause__ or e).__name__)
        except Exception as e:                       # noqa: BLE001 — запись не должна висеть
            outcome = ("error", f"сбой службы: {type(e).__name__}")
            log.warning("перевод %s: ошибка %s", job.id[:8], type(e).__name__)
    except asyncio.CancelledError:
        if job.stopped:
            outcome = ("cancelled", CANCELLED)
        raise
    finally:
        _finish(job.id, *outcome)
        if JOBS.get(job.id) is job:
            JOBS.pop(job.id)


async def _runner(user_id: int, lane: str) -> None:
    lock_policy.RESTRICTED.set(frozenset())          # закрытые разделы запроса, создавшего раннер, ему чужие
    try:
        while True:
            row = state.DB.execute(f"SELECT id FROM translations WHERE user_id = ? AND state = 'queued'"
                                   f" AND kind IN {_lane_kinds(lane)} ORDER BY created, rowid LIMIT 1",
                                   (user_id,)).fetchone()
            if row is None:
                return
            job = JOBS.get(row["id"])
            if job is None:                          # снимка подключения нет — такого быть не должно
                _finish(row["id"], "error", LOST)
                continue
            await run(job)
    finally:
        if RUNNERS.get((user_id, lane)) is asyncio.current_task():
            del RUNNERS[(user_id, lane)]


async def request_cancel(user_id: int, tid: str) -> str:
    """«Остановить»: ждущая — сразу `cancelled`; идущая — `cancelling` (раннер бросит кусок). Итог — state."""
    row = _row(user_id, tid)
    if row["state"] == "queued":
        _finish(tid, "cancelled", CANCELLED)
        JOBS.pop(tid, None)
        if row["scan_id"] is not None and not row["has_source"]:
            await _cancel_scan(user_id, row["scan_id"])
        return "cancelled"
    job = JOBS.get(tid)
    if row["state"] == "working" and job is not None:
        job.cancel = True
        state.DB.execute("UPDATE translations SET state = 'cancelling', detail = ? WHERE id = ?", (CANCELLING, tid))
        if job.request is not None:              # запрос к модели — оборвать сразу (`_abortable`)
            job.request.cancel()
        return "cancelling"
    return row["state"]


def _can_continue(row) -> bool:
    return row["state"] in ("error", "cancelled") and bool(row["has_source"]) and row["done_parts"] < row["parts"]


async def resume(user_id: int, tid: str) -> None:
    """«Продолжить»: той же моделью и на тот же язык — только непереведённые куски. Модели больше нет среди
    отмеченных, подключение удалено или убрано из списка — отказ `sections.resolve` словами (повтор — новая запись)."""
    operations.check(user_id)
    row = _row(user_id, tid)
    if not _can_continue(row):
        raise HTTPException(409, {"code": "nothing", "message": "нечего продолжать — переведите заново"})
    conn, model, source = _saved_source(user_id, row)
    _check_queue(user_id, lane_of(row["kind"]))
    state.DB.execute("BEGIN")
    try:
        state.DB.execute("UPDATE translation_parts SET state = 'waiting', detail = NULL"
                         " WHERE translation_id = ? AND state = 'failed'", (tid,))
        state.DB.execute("UPDATE translations SET state = 'queued', detail = ?, finished = NULL WHERE id = ?",
                         (QUEUED, tid))
        state.DB.execute("COMMIT")
    except BaseException:
        state.DB.execute("ROLLBACK")
        raise
    JOBS[tid] = Job(id=tid, user_id=user_id, conn=conn, model=model, stage_at=clock.NOW(), mcp_source=source)
    kick(user_id, lane_of(row["kind"]))


def recover() -> None:
    """После перезапуска раннеров нет: идущие — ошибка «прервано» (готовые куски — в тексте); ждущие остаются в
    очереди — их продолжит `resume_queued`. Снимок, прерванный аварией до исходника, мог держать слот ocr — его
    шлюз (`_photo_reader`) — в `ocr.lease_lost` (остановку службы сохраняет `ocr.stop`)."""
    rows = state.DB.execute("SELECT id, user_id, kind = 'photo' AND source IS NULL AS spotting FROM translations"
                            " WHERE state IN ('working', 'cancelling')").fetchall()
    for row in rows:
        _finish(row["id"], "error", INTERRUPTED)
        if row["spotting"]:
            try:
                ocr.lease_lost(row["user_id"], _photo_reader(row["user_id"], gate=False)[0].id)
            except HTTPException:
                pass
    if rows:
        log.warning("переводы: %d прервано перезапуском", len(rows))


def resume_queued() -> None:
    """Старт службы (после recover и state.HTTP): ждущие записи — снова в очередь своей полосы с подключением и
    моделью записи (`sections.resolve`, как у «Продолжить»), снимок без исходника — ещё с подключением «Сканов»;
    отказ — ошибка записи его словами. Раннер — с поколением истории старта (`operations.snapshot`)."""
    rows = state.DB.execute("SELECT id, user_id, kind, connection_id, model, mcp_source, source IS NOT NULL AS has_source"
                            " FROM translations WHERE state='queued' AND deleted IS NULL"
                            " AND user_id IN (SELECT id FROM users WHERE disabled=0) ORDER BY created,rowid").fetchall()
    lanes = set()
    for row in rows:
        uid = row["user_id"]
        try:
            conn, model, source = _saved_source(uid, row, gate=False)
            reader = _photo_reader(uid, gate=False) if row["kind"] == "photo" and not row["has_source"] else (None, None)
        except HTTPException as e:
            _finish(row["id"], "error", e.detail["message"])
            continue
        JOBS[row["id"]] = Job(id=row["id"], user_id=uid, conn=conn, model=model, ocr_conn=reader[0], ocr_model=reader[1],
                              stage_at=clock.NOW(), mcp_source=source)
        lanes.add((uid, lane_of(row["kind"])))
    for uid, lane in lanes:
        with operations.restore(operations.snapshot(uid)):
            kick(uid, lane)
    if lanes:
        log.info("переводы: продолжены ждущие в %d очередях", len(lanes))


async def stop_user(user_id: int) -> None:
    """Стирание истории, удаление и отключение учётки: ждущие остановлены, идущие обеих полос оборваны сразу."""
    for row in state.DB.execute("SELECT id FROM translations WHERE user_id = ? AND state = 'queued'",
                                (user_id,)).fetchall():
        _finish(row["id"], "cancelled", CANCELLED)
        JOBS.pop(row["id"], None)
    tasks = [t for (uid, _), t in RUNNERS.items() if uid == user_id and not t.done()]
    if tasks:
        for job in JOBS.values():
            if job.user_id == user_id:
                job.stopped = True
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        ocr.settle_later()                       # оборванный снимок карту не освободил (`ocr.borrowed`)


async def stop() -> None:
    """Остановка службы: идущие пишут «прервано» и кончаются до закрытия базы."""
    tasks = [t for t in RUNNERS.values() if not t.done()]
    for task in tasks:
        task.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)


# ---- API раздела (спека 6.2, 6.3) --------------------------------------------------
# Ответы — «item» (`_out`); у GET одной записи ещё куски (`?from=k` — только n > k: страница опрашивает идущую
# и дописывает новое) и, при k = 0, весь исходник.

router = APIRouter(prefix="/api/translate")
#: столбцы ленты и ответов — без исходника и перевода целиком (до 300 000 знаков): признак исходника и начала —
#: из первого куска (`substr` записи SQLite читал бы весь текст строки — страница ленты из больших документов —
#: десятки МБ на цикле событий; кусок — до CHUNK_CHARS)
_HEAD = ("(SELECT substr({0}, 1, %d) FROM translation_parts WHERE translation_id = translations.id AND n = 1)"
         % HEAD_CHARS)
MCP_SHARE_BLOCKED = protected_policy.record_sql("translations")
COLUMNS = ("id, user_id, kind, connection_id, model, source_lang, target_lang, detected_lang, result_lang, name,"
           " source_media_id, scan_id, parts, done_parts, state, detail, created, finished, cleaner_used, mcp_source,"
           f" {MCP_SHARE_BLOCKED} AS mcp_share_blocked,"
           f" source IS NOT NULL AS has_source, {_HEAD.format('source')} AS source_head,"
           f" {_HEAD.format('text')} AS text_head,"
           " kind = 'file' AND EXISTS (SELECT 1 FROM translation_parts WHERE translation_id = translations.id"
           " AND n = 1 AND instr(box, '\"layout\"') > 0) AS has_layout,"
           # скан записи нужен и другой живой (повтор берёт тот же скан): удаление этой его не уносит (`purge`)
           " scan_id IS NOT NULL AND EXISTS (SELECT 1 FROM translations AS o WHERE o.user_id = translations.user_id"
           " AND o.scan_id = translations.scan_id AND o.id != translations.id AND o.deleted IS NULL) AS scan_shared")
TOO_LONG = f"текст длиннее {translate_text.TEXT_MAX:,} знаков — разделите его".replace(",", " ")
FORMAT = "нужен PDF, DOCX, текстовый файл, файл кода или снимок PNG, JPEG, WebP"
SOME_SCANS = "страниц-сканов в PDF — {} из {}, без распознавания перевод вышел бы без них"
FILE_GONE = "исходный файл удалён"
NO_OCR_PHOTO = "чтобы переводить снимки, подключите «Сканы» в настройках"
NO_HUNYUAN = "для снимков нужен HunyuanOCR шлюза srvllm — добавьте его в «Сканы»"
#: имя выгрузки текстовой записи: «Перевод.ru.txt»
TEXT_STEM = "Перевод"


class TextIn(BaseModel):
    # до нормализации: переносы Windows (`\r\n`) — два знака на один, предел TEXT_MAX сверяется после
    text: str = Field(max_length=2 * translate_text.TEXT_MAX)
    source_lang: str = Field(max_length=8)
    target_lang: str = Field(max_length=8)
    connection_id: "int | None" = None
    model: "str | None" = Field(None, max_length=sections.MODEL_MAX)


class RepeatIn(BaseModel):
    source_lang: str = Field(max_length=8)
    target_lang: str = Field(max_length=8)
    connection_id: "int | None" = None
    model: "str | None" = Field(None, max_length=sections.MODEL_MAX)


def _row(user_id: int, tid: str):
    """Своя запись не из корзины (`deleted`, trash.py), иначе 404."""
    row = state.DB.execute(f"SELECT {COLUMNS} FROM translations WHERE id = ? AND user_id = ? AND deleted IS NULL",
                           (tid, user_id)).fetchone()
    if row is None:
        raise HTTPException(404, {"code": "gone", "message": "такого перевода нет"})
    return row


def _photo_heads(parts) -> "tuple[str | None, str | None]":
    """Начала снимка: кусок — один блок вывески, начало первого куска — лишь первая надпись. Блоков мало и они
    короткие — читаются целиком: исходник — все блоки, перевод — готовые до первого неготового (как `joined`)."""
    src, txt, ready = [], [], True
    for p in parts:
        src += [p["source"] or "", p["sep"]]
        ready = ready and p["state"] == "done"
        if ready:
            txt += [p["text"], p["sep"]]
    return "".join(src[:-1])[:HEAD_CHARS] or None, "".join(txt[:-1])[:HEAD_CHARS] or None


def _photo_previews(ids):
    if not ids:
        return {}
    parts = state.DB.execute("SELECT translation_id, state, source, text, sep FROM translation_parts"
                             " WHERE translation_id IN (SELECT value FROM json_each(?)) ORDER BY translation_id, n",
                             (json.dumps(ids),))
    return {tid: _photo_heads(group) for tid, group in groupby(parts, lambda p: p["translation_id"])}


def _layout(tid):
    part = state.DB.execute("SELECT box FROM translation_parts WHERE translation_id=? AND n=1", (tid,)).fetchone()
    return bool(part and part[0] and '"layout"' in part[0])


def _out(row, previews=None) -> dict:
    job = JOBS.get(row["id"])
    heads = row["source_head"], row["text_head"]
    if row["kind"] == "photo":
        if previews is None:
            previews = _photo_previews([row["id"]])
        heads = previews.get(row["id"], (None, None))
    return card.mark({"id": row["id"], "kind": row["kind"], "name": row["name"], "state": row["state"],
            "detail": detail(job) if job is not None and row["state"] == "working" else row["detail"],
            "model": row["model"], "source_lang": row["source_lang"], "target_lang": row["target_lang"],
            "detected_lang": row["detected_lang"], "result_lang": row["result_lang"], "parts": row["parts"],
            "done_parts": row["done_parts"], "created": row["created"], "finished": row["finished"],
            "source_head": heads[0], "text_head": heads[1], "can_continue": _can_continue(row),
            "scan_id": row["scan_id"], "scan_shared": bool(row["scan_shared"]),
            **({"layout": True} if row["has_layout"] else {}),
            "scan_owned": row["scan_id"] is not None and row["source_media_id"] is not None,
            **({"mcp": mcp_sections.public_media_source(row["mcp_source"])} if row["mcp_source"] else {}),
            # «готово» с предупреждением: страницы скана (UNREAD, SCAN_REVIEW), снимок без текста (NO_TEXT)
            "notice": row["detail"] if row["state"] == "done" and row["detail"] != DONE else None,
            **({"mcp_share_blocked": True} if row["mcp_share_blocked"] else {})}, "translate", row)


def _name(text: str) -> str:
    first = text.split("\n", 1)[0].strip()
    return first if len(first) <= NAME_CHARS else first[:NAME_CHARS].rstrip() + "…"


def _langs(source: str, target: str) -> None:
    if source != translate_text.AUTO and source not in translate_text.LANGS or target not in translate_text.LANGS:
        raise HTTPException(422, {"code": "lang", "message": "такого языка нет в списке"})


def mcp_metadata(args: dict, sid: int) -> "dict | None":
    """Keep the submitted source and the language choices declared by the MCP tool."""
    text = args.get("text")
    source = args.get("source_lang", args.get("source_language", translate_text.AUTO))
    target = args.get("target_lang", args.get("target_language"))
    if not isinstance(text, str) or len(text) > 2 * translate_text.TEXT_MAX:
        return None
    value = translate_text.normalize(text)
    if not value or len(value) > translate_text.TEXT_MAX or not isinstance(source, str) or not isinstance(target, str):
        return None
    if (source != translate_text.AUTO and source not in translate_text.LANGS) or target not in translate_text.LANGS:
        return None
    if not state.DB.execute("SELECT 1 FROM mcp_servers WHERE id = ? AND protected = 0", (sid,)).fetchone():
        return None
    return {"source": value, "source_lang": source, "target_lang": target}


def store_mcp_translation(user_id: int, rid: str, meta: dict, text: str) -> bool:
    """Add a finished MCP text translation within the same transaction as the job result."""
    row = state.DB.execute("SELECT j.created, j.model, j.server FROM mcp_section_jobs j JOIN mcp_servers s"
                           " ON s.id = j.server_id AND s.protected = 0 WHERE j.user_id = ? AND j.id = ?",
                           (user_id, rid)).fetchone()
    if row is None:
        return False
    source = meta["source"]
    state.DB.execute("INSERT INTO translations(id, user_id, kind, model, source_lang, target_lang, name,"
                     " source, text, parts, done_parts, state, detail, created, finished)"
                     " VALUES (?, ?, 'text', ?, ?, ?, ?, ?, ?, 1, 1, 'done', ?, ?, ?)",
                     (rid, user_id, row["model"] or row["server"], meta["source_lang"], meta["target_lang"],
                      _name(source), source, text, DONE, row["created"], clock.NOW()))
    state.DB.execute("INSERT INTO translation_parts(translation_id, n, source, text, state)"
                     " VALUES (?, 1, ?, ?, 'done')", (rid, source, text))
    return True


@router.get("/languages")
async def get_languages():
    return {"items": translate_text.languages(), "auto": translate_text.AUTO,
            "default_target": translate_text.DEFAULT_TARGET}


class PairIn(BaseModel):
    term: str = Field(max_length=translate_text.TERM_CHARS)
    translation: str = Field(max_length=translate_text.TERM_CHARS)


class GlossaryIn(BaseModel):
    tone: str = Field("", pattern="^(|formal|plain)$")
    glossary: list[PairIn] = Field(default_factory=list, max_length=translate_text.GLOSSARY_MAX)


def _glossary_out(user_id: int) -> dict:
    pairs, tone = preferences(user_id)
    return {"tone": tone, "glossary": [{"term": t, "translation": v} for t, v in pairs],
            "max": translate_text.GLOSSARY_MAX}


@router.get("/glossary")
async def get_glossary(request: Request):
    return _glossary_out(request.state.user.id)


@router.put("/glossary")
async def put_glossary(body: GlossaryIn, request: Request):
    """Глоссарий и тон учётки целиком. Пробельные внутри — одним пробелом; пустая пара пропускается, половина
    пары — 422. Действует с начала следующего задания (и «Продолжить»)."""
    uid = request.state.user.id
    pairs = []
    for p in body.glossary:
        term, translation = " ".join(p.term.split()), " ".join(p.translation.split())
        if not term and not translation:
            continue
        if not term or not translation:
            raise HTTPException(422, {"code": "glossary", "message": "у каждого термина нужен перевод"})
        pairs.append((term, translation))
    state.DB.execute("BEGIN")
    try:
        state.DB.execute("DELETE FROM translate_glossary WHERE user_id = ?", (uid,))
        state.DB.executemany("INSERT INTO translate_glossary(user_id, n, term, translation) VALUES (?, ?, ?, ?)",
                             [(uid, n, *pair) for n, pair in enumerate(pairs, 1)])
        state.DB.execute("UPDATE users SET translate_tone = ? WHERE id = ?", (body.tone, uid))
        state.DB.execute("COMMIT")
    except BaseException:
        state.DB.execute("ROLLBACK")
        raise
    log.info("перевод: глоссарий учётки %d — %d пар", uid, len(pairs))
    return _glossary_out(uid)


@router.post("", status_code=202)
async def translate_field(body: TextIn, request: Request):
    """Текст из поля — запись в полосу `text`. Отказы — до записи: пустой, длиннее TEXT_MAX, язык, модель."""
    uid = request.state.user.id
    text = translate_text.normalize(body.text)
    if not text:
        raise HTTPException(422, {"code": "empty", "message": "введите текст"})
    if len(text) > translate_text.TEXT_MAX:
        raise HTTPException(422, {"code": "too_long", "message": TOO_LONG})
    _langs(body.source_lang, body.target_lang)
    conn, model, source = _source(uid, request, body.connection_id, body.model)
    tid = create(uid, conn, model, kind="text", name=_name(text), source_lang=body.source_lang,
                 target_lang=body.target_lang, source=text, mcp_source=source)
    kick(uid, "text")
    return _out(_row(uid, tid))


@router.post("/scans/{sid}", status_code=202)
async def translate_scan(sid: str, body: RepeatIn, request: Request):
    """Готовый документ «Сканов» — новый перевод из распознанного текста, без повторной загрузки."""
    uid = request.state.user.id
    scan = ocr._readable(uid, sid)
    mcp_sections.require_media_share(scan)
    if scan["state"] != "done":
        raise HTTPException(409, {"code": "scan", "message": "сначала завершите распознавание"})
    _langs(body.source_lang, body.target_lang)
    conn, model, mcp_source = _source(uid, request, body.connection_id, body.model)
    _require_scan_route(uid, sid, conn, mcp_source)
    source = _scan_source(sid)
    if len(source) > translate_text.TEXT_MAX:
        raise HTTPException(422, {"code": "too_long", "message": TOO_LONG})
    tid = create(uid, conn, model, kind="file", name=scan["name"], source_lang=body.source_lang,
                 target_lang=body.target_lang, source=source, scan_id=sid, mcp_source=mcp_source)
    kick(uid, "file")
    return _out(_row(uid, tid))


def _require_scan_route(uid, sid, conn, mcp_source):
    if sid and ocr._private_scan(sid):
        if mcp_source:
            external = cleaner_route.is_external_url(mcp_sections.media_source_item(uid, "translate", mcp_source)["url"])
        else:
            external = cleaner_route.is_external(conn) and not (conn.cleaner or conn.routed)
        if external:
            raise HTTPException(409, {"code": "cleaner_ocr", "message": cleaner_route.OCR_PRIVATE})


def _int_header(request: Request, key: str) -> "int | None":
    value = request.headers.get(key, "").strip()
    return int(value) if value.isdigit() else None


def _source(uid, request, connection_id=None, model=None):
    selection = mcp_sections.media_source_header(request)
    if selection is None:
        conn, model = sections.resolve(uid, "translate", connection_id, model)
        return conn, model, None
    source = mcp_sections.pin_media_source(uid, "translate", selection)
    model = mcp_sections.clean_text(source["arguments"].get("model"), 200) or source["tool"]
    return None, model, source


def _saved_source(uid, row, *, gate=True):
    if row["mcp_source"]:
        source = json.loads(row["mcp_source"])
        mcp_sections.media_source_item(uid, "translate", source)
        return None, row["model"], source
    try:
        connections.get(uid, row["connection_id"], gate=gate)
    except HTTPException:
        raise HTTPException(409, {"code": "no_connection", "message": NO_CONNECTION}) from None
    conn, model = sections.resolve(uid, "translate", row["connection_id"], row["model"], gate=gate)
    return conn, model, None


def _stem(name: str) -> str:
    return name.rsplit(".", 1)[0] if "." in name else name


async def _read_file(user_id: int, name: str, data: bytes) -> "tuple[str | None, list[dict] | None, object]":
    """(текст, None, _) документа или (None, страницы, (подключение, модель) «Сканов») скана — до записи на шару.
    Скан — PDF со страницами без слоя (`ocr.plan_pages`), только при подключении «Сканов» через сервер; без него —
    отказ `scan` словами, и когда сканы — только часть страниц (`ocr_render.is_scan`: пустая страница без картинки —
    не скан, перевод — из слоя прочих). Отказы — HTTPException."""
    suffix = PurePosixPath(name.lower()).suffix
    if suffix == ".xlsm":
        name = _stem(name) + ".xlsx"
    elif suffix not in documents.SUFFIXES:
        raise HTTPException(415, {"code": "format", "message": FORMAT})
    reader = sections.default(user_id, "ocr") if suffix == ".pdf" else None
    try:
        if suffix == ".pdf" and reader is not None and reader[0].proxied:
            text, pages = ocr.plan_pages(await asyncio.to_thread(ocr_render.pdf_scan_pages, data))
        elif suffix == ".pdf":
            layer = await asyncio.to_thread(ocr_render.pdf_layer_pages, data)
            wanted = sum(scan for _, scan in layer)
            if wanted:
                # и часть страниц-сканов — отказ: иначе перевод молча вышел бы без них
                if wanted == len(layer):
                    words = chat.NO_OCR if reader is None else sections.unlisted(reader[0])
                else:
                    words = SOME_SCANS.format(wanted, len(layer)) + (
                        " — подключите «Сканы» в настройках" if reader is None
                        else f"; {sections.unlisted(reader[0])}")
                raise HTTPException(422, {"code": "scan", "message": words})
            text, pages = "\n\n".join(t for t, _ in layer if t), None
        else:
            text, pages = await asyncio.to_thread(documents.extract, name, data), None
    except documents.DocumentError as e:
        if str(e) == documents.TOO_LONG:             # предел перевода меньше, его слова — свои
            raise HTTPException(422, {"code": "too_long", "message": TOO_LONG}) from None
        raise HTTPException(e.status, {"code": "document", "message": str(e)}) from None
    if pages is not None:
        return None, pages, reader
    text = translate_text.normalize(text)
    if not text:
        raise HTTPException(422, {"code": "empty", "message": "в файле нет текста"})
    if len(text) > translate_text.TEXT_MAX:
        raise HTTPException(422, {"code": "too_long", "message": TOO_LONG})
    return text, None, reader


def _is_photo(data: bytes) -> bool:
    """Снимок PNG, JPEG, WebP (в потоке: заголовок Pillow); слишком большой — отказ 413, не снимок — False."""
    try:
        ocr_render.check_photo(data)
    except ocr_render.ScanError as e:
        if e.status == 415:
            return False
        raise HTTPException(e.status, {"code": "photo", "message": str(e)}) from None
    return True


def _photo_reader(user_id: int, *, gate: bool = True):
    """(подключение, модель) «Сканов» для снимка: умолчание раздела, а если оно s06 (координат не даёт) — первая
    связь «Сканов» с HunyuanOCR (не s06; через сервер — первой); такой нет — 409 no_ocr NO_HUNYUAN. Только через
    сервер, иначе 409 no_ocr словами."""
    links = sections.links(user_id, "ocr", gate=gate)
    reader = sections.default(user_id, "ocr", links)
    if reader is not None and reader[0].s06:
        found = sorted(((l.connection, l.models[0]) for l in links
                        if not l.connection.s06 and l.models), key=lambda r: not r[0].proxied)
        if not found:
            raise HTTPException(409, {"code": "no_ocr", "message": NO_HUNYUAN})
        reader = found[0]
    if reader is None or not reader[0].proxied:
        raise HTTPException(409, {"code": "no_ocr", "message": (
            NO_OCR_PHOTO if reader is None else sections.unlisted(reader[0]))})
    return reader


def _start_file(user_id: int, conn, model: str, *, name: str, source_lang: str, target_lang: str, media_id: str,
                text: "str | None", pages: "list[dict] | None", reader, kind: str = "file", mcp_source=None,
                blocks=None) -> str:
    """Запись-файл или снимок (`kind`, исходник распознает задание) в полосу `file`; скан — сначала документ
    «Сканов» с тем же файлом. Без await: между проверкой очереди и записью она не изменится, отказ (409 busy любой
    из двух очередей) не оставит половины."""
    scan_id = None
    if pages is not None:
        _check_queue(user_id, "file")
        scan_id = ocr.create(user_id, reader[0], reader[1], name, origin="section", source_media_id=media_id,
                             pages=pages)
    tid = create(user_id, conn, model, kind=kind, name=name, source_lang=source_lang, target_lang=target_lang,
                 source=text, source_media_id=media_id, scan_id=scan_id, blocks=blocks,
                 ocr_conn=reader[0] if kind == "photo" else None,
                 ocr_model=reader[1] if kind == "photo" else None, mcp_source=mcp_source)
    if scan_id is not None:
        ocr.kick(user_id)
        log.info("перевод %s: скан %s, %d стр. на распознавание", tid[:8], scan_id[:8],
                 sum(p["state"] == "waiting" for p in pages))
    kick(user_id, "file")
    return tid


def _layout_mime(suffix):
    return "application/vnd.ms-excel.sheet.macroEnabled.12" if suffix == ".xlsm" else chat.DOC_MIME[suffix]


@router.post("/files", status_code=202)
async def translate_file(request: Request):
    """Файл — multipart, одно поле `file` (имя — из части, не из строки запроса: её пишет журнал Apache); языки,
    подключение и модель — заголовками `X-Studio-*`. Отказы — до записи на шару; после неё — файл удаляется.
    Снимок (`ocr_render.check_photo` его принял) — нужно подключение «Сканов» через сервер; на шару — только PNG
    после поворота по EXIF: его байты и распознаются, и показываются."""
    uid = request.state.user.id
    source_lang = request.headers.get("x-studio-source-lang", "")
    target_lang = request.headers.get("x-studio-target-lang", "")
    _langs(source_lang, target_lang)
    conn, model, source = _source(uid, request, _int_header(request, "x-studio-connection"), ocr.model_header(request))
    try:
        name, data = await documents.read_upload(request)
    except documents.DocumentError as e:
        raise HTTPException(e.status, {"code": "upload", "message": str(e)}) from None
    if await asyncio.to_thread(_is_photo, data):
        kind, text, pages, reader = "photo", None, None, _photo_reader(uid)
        try:
            data = await asyncio.to_thread(ocr_render.photo_png, data)
        except ocr_render.ScanError as e:
            raise HTTPException(e.status, {"code": "format", "message": str(e)}) from None
        mime, stored = "image/png", f"{_stem(name)}.png"
    else:
        ext = PurePosixPath(name.lower()).suffix
        try:
            if ext in (".doc", ".rtf", ".odt"):
                data = await office_preview.convert(data, ext, ".docx")
                name = _stem(name) + ".docx"
            elif ext == ".vtt":
                data = (await asyncio.to_thread(document_layout.from_vtt, documents._plain(data))).encode()
                name = _stem(name) + ".srt"
        except (office_preview.PreviewError, documents.DocumentError):
            raise HTTPException(422, {"code": "convert", "message": "не удалось преобразовать документ"}) from None
        kind, (text, pages, reader) = "file", await _read_file(uid, name, data)
        stored = name
        mime = _layout_mime(PurePosixPath(name.lower()).suffix)
    blocks = None
    suffix = PurePosixPath(name.lower()).suffix
    if kind == "file" and pages is None and (suffix in (".srt", ".xlsx", ".xlsm", ".pptx") or (
            suffix in (".pdf", ".docx") and request.headers.get("x-studio-layout") == "1")):
        try:
            blocks = await asyncio.to_thread(document_layout.layout, suffix, data)
        except documents.DocumentError as e:
            raise HTTPException(422, {"code": "layout", "message": str(e)}) from None
        except Exception:
            raise HTTPException(422, {"code": "layout", "message": documents.BROKEN}) from None
        text = "\n".join(b["source"] for b in blocks)
        if len(text) > translate_text.TEXT_MAX:
            raise HTTPException(422, {"code": "too_long", "message": TOO_LONG})
    needs_ocr = pages is not None or kind == "photo"
    if needs_ocr and conn is not None:
        cleaner_route.refuse_ocr(reader[0], conn.routed)
    _check_queue(uid, "file")                        # полная полоса — до записи на шару
    try:
        media_id = await media.save_async(uid, data, mime, stored)
    except media.StorageError as e:
        raise HTTPException(503, {"code": "storage", "message": str(e)}) from None
    if not media.alive(uid, media_id):               # история стёрта, пока шла запись
        await media.delete_async(uid, media_id)
        raise HTTPException(409, {"code": "gone", "message": "файл удалён во время загрузки"})
    try:
        if needs_ocr and conn is not None:
            cleaner_route.refuse_ocr(reader[0], conn.routed or cleaner_route.dialog_routed(uid, conn.id))
        tid = _start_file(uid, conn, model, name=name, source_lang=source_lang, target_lang=target_lang,
                          media_id=media_id, text=text, pages=pages, reader=reader, kind=kind, mcp_source=source, blocks=blocks)
    except HTTPException:                            # очередь заполнилась, пока шла запись
        await media.delete_async(uid, media_id)
        raise
    return _out(_row(uid, tid))


async def _read_media(user_id: int, media_id: str) -> bytes:
    """Исходный файл записи: путь — с цикла событий (база), чтение — в потоке; нет — 409 gone, шара не
    отвечает — 503; заперт (423) — как есть."""
    try:
        file = media.path(user_id, media_id)
    except HTTPException as e:
        if e.status_code != 404:
            raise
        raise HTTPException(409, {"code": "gone", "message": FILE_GONE}) from None
    try:
        return await asyncio.to_thread(file.read_bytes)
    except FileNotFoundError:
        raise HTTPException(409, {"code": "gone", "message": FILE_GONE}) from None
    except OSError:
        raise HTTPException(503, {"code": "storage", "message": "хранилище недоступно"}) from None


@router.get("")
async def list_translations(request: Request, before: "float | None" = None,
                            before_id: "str | None" = Query(None, max_length=64), limit: int = Query(60, ge=1, le=100)):
    """Новые сверху; следующая страница — before=<created>&before_id=<id> последней."""
    rows = db.page(state.DB, "translations", request.state.user.id, before, before_id, limit, COLUMNS,
                   " AND deleted IS NULL").fetchall()
    previews = _photo_previews([r["id"] for r in rows if r["kind"] == "photo"])
    return {"items": [_out(r, previews) for r in rows]}


@router.get("/{tid}")
async def get_translation(tid: str, request: Request, start: int = Query(0, alias="from", ge=0)):
    """Запись и её куски с n > `from`; при `from=0` — ещё весь исходник. `live` — перевод идущего куска. Опрос
    (`from` > 0) не шлёт исходник ждущих кусков — он у страницы с первого ответа (раз в секунду это были бы сотни
    КБ), кроме снимка: его блоки короткие, а рамки и исходник нужны слою."""
    row = _row(request.state.user.id, tid)
    job = JOBS.get(tid)
    full = start == 0 or row["kind"] == "photo"
    parts = [{"n": p["n"], "sep": p["sep"], "box": json.loads(p["box"]) if p["box"] else None,
              "text": p["text"], "state": p["state"], "detail": p["detail"]}
             | ({"source": p["source"]} if p["source"] is not None else {})
             for p in state.DB.execute("SELECT n, CASE WHEN ? OR state != 'waiting' THEN source END AS source, sep,"
                                       " box, text, state, detail FROM translation_parts"
                                       " WHERE translation_id = ? AND n > ? ORDER BY n", (full, tid, start))]
    out = _out(row) | {"connection_id": row["connection_id"], "media_id": row["source_media_id"],
                       "scan_id": row["scan_id"], "live": job.live if job is not None and row["state"] == "working" else "",
                       "parts": parts}
    if start == 0:
        out["source"] = state.DB.execute("SELECT source FROM translations WHERE id = ?", (tid,)).fetchone()[0]
    return out


@router.post("/{tid}/cancel")
async def cancel(tid: str, request: Request):
    return {"state": await request_cancel(request.state.user.id, tid)}


@router.post("/{tid}/continue")
async def continue_(tid: str, request: Request):
    uid = request.state.user.id
    await resume(uid, tid)
    return _out(_row(uid, tid))


@router.post("/{tid}/repeat", status_code=202)
async def repeat(tid: str, body: RepeatIn, request: Request):
    """Новая запись из прежней — тот же вид, имя и файл, свои языки и модель; прежняя не меняется. Скан записи
    готов — его текст сейчас (страницы могли дораспознать), без распознавания; нет — известный исходник (у снимка —
    блоки с рамками); иначе (скан не распознан) — файл с шары проходит путь загрузки, скан — новым документом
    «Сканов». Файла нет — 409 gone."""
    uid = request.state.user.id
    row = _row(uid, tid)
    _langs(body.source_lang, body.target_lang)
    conn, model, mcp_source = _source(uid, request, body.connection_id, body.model)
    langs = {"source_lang": body.source_lang, "target_lang": body.target_lang}
    media_id = row["source_media_id"]
    mcp_sections.require_repeat_target(uid, "translations", tid, mcp_source, media_id)
    _require_scan_route(uid, row["scan_id"], conn, mcp_source)
    if _scan_done(uid, row["scan_id"]):
        # скан готов — его текст сейчас, без распознавания: страницы могли дораспознать («Повторить страницу»), а
        # перевод — не дойти до кусков
        source = _scan_source(row["scan_id"])
        if len(source) > translate_text.TEXT_MAX:
            raise HTTPException(422, {"code": "too_long", "message": TOO_LONG})
        new = create(uid, conn, model, kind=row["kind"], name=row["name"], source=source, source_media_id=media_id,
                     scan_id=row["scan_id"], mcp_source=mcp_source, **langs)
        kick(uid, lane_of(row["kind"]))
    elif row["has_source"]:
        source = state.DB.execute("SELECT source FROM translations WHERE id = ?", (tid,)).fetchone()[0]
        blocks = [{"source": p["source"], "box": json.loads(p["box"])} for p in state.DB.execute(
            "SELECT source, box FROM translation_parts WHERE translation_id = ? AND box IS NOT NULL ORDER BY n", (tid,))]
        new = create(uid, conn, model, kind=row["kind"], name=row["name"], source=source, source_media_id=media_id,
                     scan_id=row["scan_id"], blocks=blocks or None, mcp_source=mcp_source, **langs)
        kick(uid, lane_of(row["kind"]))
    else:
        if media_id is None or not media.alive(uid, media_id):
            raise HTTPException(409, {"code": "gone", "message": FILE_GONE})
        if row["kind"] == "photo":                   # PNG на шаре уже повёрнут — распознает задание
            text, pages, reader = None, None, _photo_reader(uid)
        else:
            data = await _read_media(uid, media_id)
            text, pages, reader = await _read_file(uid, row["name"], data)
            # Только чтение файла выше отдаёт управление. В остальных ветках между guard и create нет await.
            auth.recheck(request)
            mcp_sections.require_repeat_target(uid, "translations", tid, mcp_source, media_id)
            _require_scan_route(uid, row["scan_id"], conn, mcp_source)
            if not media.alive(uid, media_id):       # удалён, пока читали
                raise HTTPException(409, {"code": "gone", "message": FILE_GONE})
        if pages is not None or row["kind"] == "photo":
            trusted_reader = protected_policy.api_model_trusted(reader[0])
            if not trusted_reader and protected_policy.record("translations", uid, tid):
                raise HTTPException(409, {"code": "protected", "message": "Защищённый источник MCP"})
            protected_policy.require_media(uid, trusted_reader, media_id)
            routed = conn is not None and (conn.routed or cleaner_route.dialog_routed(uid, conn.id))
            cleaner_route.refuse_ocr(reader[0], bool(row["cleaner_used"]) or routed)
        new = _start_file(uid, conn, model, name=row["name"], media_id=media_id, text=text, pages=pages,
                          reader=reader, kind=row["kind"], mcp_source=mcp_source, **langs)
    log.info("перевод %s: повтор %s", new[:8], tid[:8])
    return _out(_row(uid, new))


def _scan_done(user_id: int, sid: "str | None") -> bool:
    """Скан записи готов и есть что переводить (`_unread`) — повтор берёт его текст, не распознавая заново."""
    if sid is None:
        return False
    scan = state.DB.execute("SELECT state FROM scans WHERE id = ? AND user_id = ? AND deleted IS NULL",
                            (sid, user_id)).fetchone()
    return scan is not None and scan["state"] == "done" and _unread(sid) is None


@router.get("/{tid}/export")
async def export(tid: str, request: Request,
                 format: str = Query(..., pattern="^(txt|md|docx|bilingual|layout|bilingual_srt)$"),  # noqa: A002
                 lang: exports.Lang = "ru"):
    """Перевод файлом — у кончившейся записи с переведённым: «<имя без расширения>.<язык перевода>.<формат>»,
    у текста — «Перевод.ru.txt» (по-английски, `lang` — «Translation.ru.txt»). md — перевод как есть.
    `bilingual` — двуязычный docx (`exports.pairs_docx`: готовые куски подряд, исходник и перевод строкой)
    «<имя>.<язык исходника>-<язык перевода>.docx»."""
    row = _row(request.state.user.id, tid)
    text = joined(tid) if row["state"] in TERMINAL else ""
    if not text:
        raise HTTPException(409, {"code": "running", "message": "перевода ещё нет"})
    stem = exports.word(TEXT_STEM, lang) if row["kind"] == "text" else _stem(row["name"])
    # Markdown — только у перевода распознанного скана: txt и docx — через md_plain; текст поля и документа — как есть
    markdown = row["scan_id"] is not None
    target = row["result_lang"] or row["target_lang"]
    name = f"{stem}.{target}.{format}"
    if format in ("layout", "bilingual_srt"):
        if not _layout(tid) or row["state"] != "done" or not row["source_media_id"]:
            raise HTTPException(409, {"code": "layout", "message": "нет готового перевода с макетом"})
        suffix = PurePosixPath(row["name"].lower()).suffix
        bilingual = format == "bilingual_srt"
        if bilingual and suffix != ".srt":
            raise HTTPException(422, {"code": "layout", "message": "ожидаются субтитры SRT"})
        data = await _read_media(request.state.user.id, row["source_media_id"])
        pairs = state.DB.execute("SELECT source, text FROM translation_parts WHERE translation_id=? ORDER BY n",
                                 (tid,)).fetchall()
        try:
            body = await asyncio.to_thread(document_layout.layout, suffix, data, pairs, bilingual=bilingual)
        except Exception:
            raise HTTPException(422, {"code": "layout", "message": "не удалось восстановить макет"}) from None
        auth.recheck(request)
        if bilingual:
            target = f"dual-{target}"
        return Response(body, media_type=_layout_mime(suffix),
                        headers={"Content-Disposition": media.disposition(f"{stem}.{target}{suffix}"), "Cache-Control": "no-store"})
    if format == "bilingual":
        pairs = []
        for p in state.DB.execute("SELECT state, source, text FROM translation_parts WHERE translation_id = ?"
                                  " ORDER BY n", (tid,)):
            if p["state"] != "done":
                break
            pairs.append((p["source"] or "", p["text"] or ""))
        origin = row["detected_lang"] or row["source_lang"]
        if origin == translate_text.AUTO:
            origin = "und"
        body = await asyncio.to_thread(exports.pairs_docx, pairs, stem, (exports.word("Исходник", lang), exports.word("Перевод", lang)),
                                  markdown=markdown, rtl=(origin in translate_text.RTL, target in translate_text.RTL))
        format, name = "docx", f"{stem}.{origin}-{target}.docx"
    elif format == "docx":
        body = await asyncio.to_thread(exports.text_docx, text, stem, markdown=markdown, rtl=target in translate_text.RTL)
    else:
        body = ((await asyncio.to_thread(exports.md_plain, text)) if markdown and format == "txt" else text).encode("utf-8")
    return Response(body, media_type=exports.TYPES[format],
                    headers={"Content-Disposition": media.disposition(name), "Cache-Control": "no-store"})


@router.delete("/{tid}", status_code=204)
async def delete(tid: str, request: Request):
    """Кончившаяся запись — в корзину (`deleted`, trash.py); куски, скан и исходный файл — до `purge`. Свой скан
    записи (`scan_owned`: документ «Сканов», что завёл перевод PDF), если он не нужен другой живой записи
    (`scan_shared`), уходит в корзину с ней — той же отметкой (`SCAN_WITH`); скан, удалённый раньше сам, не трогается."""
    uid = request.state.user.id
    row = _row(uid, tid)
    if row["state"] not in TERMINAL:
        raise HTTPException(409, {"code": "running", "message": "сначала остановите"})
    now = clock.NOW()
    state.DB.execute("UPDATE translations SET deleted = ? WHERE id = ?", (now, tid))
    if row["scan_id"] is not None and row["source_media_id"] is not None and not row["scan_shared"]:
        state.DB.execute("UPDATE scans SET deleted = ?, trashed_with_translation = 1"
                         " WHERE id = ? AND user_id = ? AND deleted IS NULL",
                         (now, row["scan_id"], uid))
    log.info("перевод %s: в корзине", tid[:8])
    return Response(status_code=204)


#: условие SQL на строку `scans`: скан ушёл в корзину вместе со своим переводом — у записи перевода с этим сканом и
#: своим исходником та же отметка `deleted`. Такой скан — часть строки перевода в корзине (trash.py `Kind.part`)
SCAN_WITH = ("scans.trashed_with_translation = 1 AND EXISTS"
             " (SELECT 1 FROM translations x WHERE x.scan_id = scans.id AND x.user_id = scans.user_id)")


def restoring(user_id: int, ids: "list[str]") -> None:
    """Перед «Вернуть» записей (trash.py): их свой скан, ушедший в корзину с переводом (`SCAN_WITH`, отметка любой
    записи с ним), возвращается тоже — с поиском."""
    for (sid,) in state.DB.execute(
            f"SELECT id FROM scans WHERE user_id = ? AND deleted IS NOT NULL AND {SCAN_WITH} AND id IN"
            " (SELECT scan_id FROM translations WHERE id IN (SELECT value FROM json_each(?)))",
            (user_id, json.dumps(ids))).fetchall():
        state.DB.execute("UPDATE scans SET deleted = NULL, trashed_with_translation = 0 WHERE id = ?", (sid,))
        search.reindex_item("ocr", sid)
        log.info("перевод: скан %s возвращён с записью", sid[:8])


async def purge(user_id: int, item_id: str, *, expires_before: float | None = None) -> None:
    """Окончательно: строка (куски — каскадом), с ней — её скан (документ «Сканов», что завёл перевод PDF), если на
    него не ссылается другая запись, и в корзине тоже (повтор берёт тот же скан): удалённый в «Переводе» договор не
    остаётся в «Сканах». Запись, созданная из готового скана, не владеет его исходным файлом и не удаляет скан.
    Скан ещё останавливается — 409, запись остаётся (уборка повторит через сутки). Затем
    исходный файл, если на него больше ничто не ссылается. Строки уже нет — ничего. Скан, ушедший в корзину с
    записью (`SCAN_WITH`), уборка и очистка корзины сами не трогают — его удаляет только эта функция."""
    row = state.DB.execute("SELECT scan_id, source_media_id FROM translations WHERE id = ? AND user_id = ?",
                           (item_id, user_id)).fetchone()
    if row is None:
        return
    scan = None
    if row["scan_id"] is not None and state.DB.execute(
            "SELECT 1 FROM translations WHERE user_id = ? AND scan_id = ? AND id != ? LIMIT 1",
            (user_id, row["scan_id"], item_id)).fetchone() is None:
        scan = state.DB.execute("SELECT id, source_media_id, state, deleted FROM scans"
                                " WHERE id = ? AND user_id = ? AND deleted IS NOT NULL AND trashed_with_translation = 1",
                                (row["scan_id"], user_id)).fetchone()
        if scan is not None and expires_before is not None and scan["deleted"] >= expires_before:
            scan = None
        if scan is not None and scan["state"] not in ocr.TERMINAL:
            raise HTTPException(409, {"code": "running", "message": (
                "распознавание ещё останавливается — удалите чуть позже")})
    state.DB.execute("BEGIN")
    try:
        state.DB.execute("DELETE FROM translations WHERE id = ?", (item_id,))
        state.DB.execute("DELETE FROM mcp_section_jobs WHERE user_id = ? AND section = 'translate' AND id = ?"
                         " AND json_extract(result, '$.translation_id') = id", (user_id, item_id))
        state.DB.execute("COMMIT")
    except BaseException:
        state.DB.execute("ROLLBACK")
        raise
    if scan is not None:
        await ocr.remove(user_id, scan)
    media_id = row["source_media_id"]
    if media_id is not None and not media.referenced(user_id, media_id):
        await media.delete_async(user_id, media_id)
    log.info("перевод %s: удалён", item_id[:8])
