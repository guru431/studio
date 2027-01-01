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
import logging
import uuid

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import Response
from pydantic import BaseModel, Field

import audio
import auth
import card
import clock
import connections
import documents
import exports
import forms
import lock_policy
import mcp_sections
import media
import minutes
import operations
import protected_policy
import push
import sections
import speech
import state
from studio_native import core, execute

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
INTERRUPTED = "прервано перезапуском студии"
QUEUE_MAX = 5
QUEUED = "в очереди"
#: столбцы строки для ленты, опроса и ответов — без `text` (весь текст записи, нужен только индексу поиска)
COLUMNS = ("id, user_id, connection_id, model, name, source_media_id, result_media_id, duration, speakers, state,"
           " detail, created, finished, edits, language, listen_media_id, mcp_source,"
           " legacy_result IS NOT NULL AS legacy")
DISPATCH = core.AudioDispatch(COLUMNS, None)

log = logging.getLogger("studio")
router = APIRouter(prefix="/api/transcripts")


class JobError(Exception):
    """Отказ задания словами для человека."""


Job = core.TranscriptJob


JOBS: dict[str, Job] = {}
#: user_id → раннер его очереди (п. 7)
RUNNERS: dict[int, asyncio.Task] = {}
#: id ждущей записи → эпоха создания (`operations.capture` при постановке; раннер исполняет её под ней)
EPOCHS: dict[str, tuple] = {}
MINUTES: dict[str, str] = {}
DUBBING: dict[str, dict] = {}


def detail(job: Job) -> str:
    """Состояние идущего задания словами со временем этапа."""
    return core.transcript_detail(job, clock.NOW())


def waiting(row) -> str:
    """Слова ждущей записи: место в очереди пользователя (п. 7)."""
    return core.audio_waiting_label(state.DB, row, None, QUEUED)


def _row(user_id: int, tid: str):
    """Своя расшифровка не из корзины (`deleted`, trash.py), иначе 404."""
    return core.audio_owned(state.DB, DISPATCH.row(user_id, tid), "такой расшифровки нет", HTTPException)


def edits_of(row) -> dict:
    """Правки строки: тексты, имена и назначения собеседников по номерам реплик."""
    return core.transcript_edits(row["edits"])


def view(row, result: dict) -> list[dict]:
    """Показываемые реплики — распознавание с правками: `{start, end, speaker, label, text, edited}`,
    у правленой ещё `original`. Одна для GET, выгрузок и вложения в чат."""
    return _edited_segments(result, edits_of(row))


def _edited_segments(result: dict, edits: dict) -> list[dict]:
    return core.edited_segments(result["segments"], edits, MARKER_PREFIX, MARKER_SUFFIX)


def text_of(row, result: dict) -> str:
    """Текст для поиска (`transcripts.text`, спека 2026-10-21-studio-history-search): показываемые
    реплики одной строкой."""
    return core.transcript_text(view(row, result))


_out = core.recording_card


def _store(job: Job, label=None) -> None:
    core.audio_store_stage(state.DB, DISPATCH, job, label, clock.NOW)


def _finish(tid: str, state_: str, detail_: str, **extra) -> None:
    core.transcript_finish(state.DB, tid, state_, detail_, clock.NOW(), extra, (EPOCHS, MINUTES, DUBBING),
                           push.job_finished)


def _full_queue(user_id: int) -> bool:
    return core.audio_queue_full(state.DB, DISPATCH, user_id, None, QUEUE_MAX)


def _busy() -> HTTPException:
    return HTTPException(409, {"code": "busy", "message": (
        f"в очереди уже {QUEUE_MAX} записей — дождитесь их или отмените")})


def kick(user_id: int) -> None:
    """Раннер очереди пользователя, если его нет (п. 7)."""
    core.media_start_runner(RUNNERS, user_id, _runner, asyncio.create_task, True)


async def _runner(user_id: int) -> None:
    """Старейшая ждущая запись пользователя — в работу, по одной, пока очередь не пуста. Каждая — под своей
    эпохой (`EPOCHS`), а не под эпохой запроса, запустившего раннер: после очистки истории живой раннер
    берёт и новые записи."""
    await execute(core.audio_run_queue(user_id, True))


async def _recognizer(job: Job, source, duration, tmp, whole):
    return await execute(core.recording_recognize(job, source, duration, tmp, whole))


async def run(job: Job) -> None:
    """Итог — в строку последним, после уборки временного файла (п. 5 шапки): «готово», ошибка и
    отмена значат «и чисто»; задание тогда же уходит из JOBS."""
    await execute(core.audio_run_item(job, True))


def recover() -> None:
    """После перезапуска идущих заданий нет: их строки — ошибка «прервано перезапуском»; ждущие остаются
    в очереди — их продолжит `resume`."""
    core.audio_restart_queue(True)


def import_mcp_history(rid: "str | None" = None) -> None:
    """Добавить старые завершённые вызовы в историю Studio, используя уже сохранённый итог и файлы."""
    def invalid(ident):
        log.warning("расшифровка %s: неверный сохранённый результат", ident[:8])

    with sections.transaction():
        core.transcript_import(state.DB, rid, NAME_MAX, invalid)


def resume() -> None:
    """Старт службы (после recover и state.HTTP): очереди с ждущими записями — снова в работу, каждая — с
    эпохой старта (очистка истории после него их сохранение запрещает, как у принятых запросом)."""
    core.audio_resume_queues(state.DB, DISPATCH, EPOCHS, operations.snapshot, kick)


async def _cancel(jobs: list[Job]) -> None:
    await execute(core.audio_cancel_jobs(jobs))


def _drop_waiting(user_id: int, tid: "str | None" = None) -> int:
    """Ждущие записи пользователя (или одна) — `cancelled`; итог — сколько."""
    return core.audio_cancel_queued(state.DB, False, user_id, tid, None, _finish)


async def stop_user(user_id: int) -> None:
    """Стирание истории, удаление и отключение учётки: её расшифровки — и ждущие — останавливаются."""
    await execute(core.audio_stop_queue(True, user_id))


async def stop() -> None:
    """Остановка службы: задания записывают «прервано» и кончаются до закрытия базы; ждущие остаются."""
    await execute(core.audio_stop_queue(True, None))


async def backfill_text() -> int:
    """Текст для поиска при старте: готовым расшифровкам без него (до шага схемы 13 и сделанным прежним
    кодом после отката) и правленым — прежний код при откате правит edits, а text не трогает (правленых
    мало). Файл итога — по одному, в потоке. Файла или строки media нет — пропуск; шара недоступна —
    конец, остальное дождётся следующего старта. Итог — сколько текстов записано (верный не переписывается)."""
    return await execute(core.transcript_rebuild_index())


def start_backfill() -> asyncio.Task:
    """Старт службы: фон не держит старт."""
    return asyncio.create_task(backfill_text())


# ---- API -------------------------------------------------------------------

def _name(raw: str) -> str:
    # NFC: имя идёт в поиск (search_transcripts_*), разложенное «й» из архива macOS иначе не находилось бы
    return core.transcript_name(raw or "", NAME_MAX)


_language = core.recording_choose_language


def _source(uid, selection, connection_id=None, model=None):
    return core.document_source(uid, "transcribe", selection, connection_id, model, sections.resolve,
                                mcp_sections.pin_media_source)


def _mcp_language(value):
    return core.recording_mcp_language(value, _bad)


@router.post("", status_code=202)
async def upload(request: Request):
    return await execute(core.recording_upload_request(request.state.user.id, request))


async def enqueue_stream(request, stream, name, mime, conn, model, language, *, length=None, mcp_source=None):
    """Queue a recording from a browser upload or an owned server-side media result."""
    return await execute(core.recording_submit_stream(request, stream, (name, mime, length),
                                                      (conn, model, mcp_source), language))


def _enqueue(uid: int, conn, model: str, name: str, source: str, language: "str | None", *, listen=None,
             mcp_source=None) -> dict:
    return core.transcript_new_job(state.DB, uid, (conn, model, mcp_source), (name, source, listen), language,
                                   QUEUED, (uuid.uuid4, clock.NOW, _start_queued))


_start_queued = core.recording_start_queued


class RetryIn(BaseModel):
    connection_id: int | None = None
    model: str | None = Field(default=None, max_length=200)
    language: str | None = Field(default=None, max_length=200)      # None — «Авто»
    mcp: mcp_sections.MediaSource | None = None


@router.post("/{tid}/retry", status_code=202)
async def retry(tid: str, body: RetryIn, request: Request):
    return core.recording_repeat_request(request.state.user.id, tid, body)


@router.get("/limits")
async def get_limits(request: Request, connection_id: "int | None" = None,
                     model: "str | None" = Query(None, max_length=200)):
    """Пределы до загрузки (страница сверяет длительность записи): одного запроса источника, записи целиком и
    допуск сверх него (`TOTAL_SLACK`)."""
    return await execute(core.recording_request_limits(request.state.user.id, connection_id, model))


@router.get("")
async def list_transcripts(request: Request, before: "float | None" = None,
                           before_id: "str | None" = Query(None, max_length=64), limit: int = Query(60, ge=1, le=100)):
    """Новые сверху; следующая страница — before=<created>&before_id=<id> последней."""
    return core.audio_history_page(state.DB, request.state.user.id, (before, before_id, limit), True)


async def result_of(user_id: int, row) -> dict:
    """Файл итога готовой расшифровки — с шары: `segments` и у новых `raw`; файла нет — 404, шара
    недоступна — 503."""
    return await execute(core.recording_result_of(user_id, row))


def _done(user_id: int, tid: str):
    return core.recording_done(_row(user_id, tid), HTTPException)


_ready = core.transcript_ready


async def _full(user_id: int, row) -> dict:
    """Ответ GET: готовая — с показываемыми репликами."""
    return await execute(core.recording_full(user_id, row))


@router.get("/speaker-names")
async def speaker_names(request: Request):
    uid = request.state.user.id
    return core.transcript_suggestions(state.DB, uid, protected_policy.record_sql("transcripts"))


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


@router.patch("/{tid}")
async def patch_transcript(tid: str, body: EditIn, request: Request):
    """Правка текстов реплик и имён поверх распознавания и имя записи (`name`); последнее сохранение побеждает."""
    return await execute(core.recording_update(request.state.user.id, tid, body))


@router.delete("/{tid}/edits")
async def reset_edits(tid: str, request: Request):
    """«Сбросить правки» — снова исходное распознавание (и текст для поиска — по нему). Файл итога —
    до записи: шара недоступна — 503, а правки и текст прежние; затем то и другое одним UPDATE."""
    return await execute(core.recording_update(request.state.user.id, tid, None))


@router.post("/{tid}/cancel")
async def cancel(tid: str, request: Request):
    return await execute(core.audio_cancel_request(request.state.user.id, tid, True))


@router.delete("/{tid}", status_code=204)
async def delete(tid: str, request: Request):
    core.media_trash_request(request.state.user.id, tid, "transcribe")
    return Response(status_code=204)


@router.delete("/{tid}/source", status_code=204)
async def delete_source(tid: str, request: Request):
    """Снять исходник только с готовой записи, у которой читается MP3-копия."""
    await execute(core.recording_delete_source(request.state.user.id, tid))
    return Response(status_code=204)


async def purge(user_id: int, item_id: str) -> None:
    """Окончательно: строка, запись и итог, если на них больше никто не ссылается. Строки уже нет — ничего."""
    await execute(core.document_purge_record(user_id, item_id, True))


@router.post("/{tid}/attachments", status_code=201)
async def to_chat(tid: str, request: Request):
    """Расшифровка с правками — неотправленным документом чата («<имя записи>.txt», свой файл): дальше
    это обычное вложение (крестик, уборка, отправка, предел контекста). Ссылка на запись —
    `source_transcript_id`; к нелокальной модели его ход пускает только с `external_ok` (chat.create_turn)."""
    return await execute(core.document_to_chat(request.state.user.id, tid, True))


@router.get("/{tid}/export")
async def export(tid: str, request: Request, format: str = Query(..., pattern="^(txt|docx|srt)$"),  # noqa: A002
                 lang: exports.Lang = "ru"):
    """Готовая расшифровка файлом: имя — по записи («Звонок.m4a» → «Звонок.docx»); метки «Собеседник N» —
    на языке `lang` (exports.Lang), имена собеседников — как есть."""
    body, mime, headers = await execute(core.recording_export_file(request.state.user.id, tid, format, lang))
    return Response(body, media_type=mime, headers=headers)
