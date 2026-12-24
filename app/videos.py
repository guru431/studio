"""Ролики (спека 2026-10-19-studio-pwa): задания у шлюза srvllm (`/slot/videos`) через
видео-подключение пользователя; строка `videos` — запись ленты. Перенос роликов прежнего server.py,
где студия была прокси списка шлюза; теперь задания свои:

1. Создание: фото с устройства (сохраняется в media с превью) или фото истории (`source_media_id`),
   нормализованное normalize_image, уходит шлюзу формой с именем файла `input.png` — имя с
   устройства дальше студии не идёт. Seed студии — строка `queued` без id шлюза (SENDING) встаёт до
   запроса и получает id из ответа; seed пользователя — строка только после ответа. Seed выбирает студия (пусто — случайный): ответ на создание потерялся (таймаут, обрыв, 502/504
   перед шлюзом), а шлюз задание мог принять. Список шлюза (`GET /slot/videos`) общий для всех
   ключей, поэтому признак своего — только seed, который выбрала сама студия (случайный 32-битный,
   чужой его не повторит): по нему, длительности, качеству, дорисовке, промпту и времени студия
   ищет задание (`_adopt`) и берёт, только если такое ровно одно и его нет у другой строки. Seed
   задал пользователь (скрипты и другие учётки ставят те же 42) — список не читается, ответ —
   неопределённый исход словами (`LOST_MANUAL`). Остановка службы посреди запроса оставляет строку
   SENDING: наблюдатель после перезапуска (`recover`, BOOT) или через SEND_STALE_SEC ищет её задание тем же
   способом (`_resume`). Больше список шлюза студия не читает.
2. Наблюдатель службы (`start_watcher`) раз в POLL_SEC начинает проход (`start_pass`): ролики
   каждого подключения — своей задачей, по очереди, не больше POLL_MAX подключений сразу; у
   подключения, чья задача ещё идёт, проход ничего не начинает. Вкладка не нужна, после
   перезапуска опрос продолжается. Готовый mp4 (до VIDEO_CONTENT_MAX, целиком за FETCH_SEC) идёт
   потоком со шлюза на шару (`media.save_stream`) и снимается у шлюза. Шлюз или шара недоступны —
   строка не меняется до следующего прохода; шлюз не ответил по сети — его подключение ждёт
   PAUSE_SEC и не держит ни свои остальные ролики, ни чужие; 401 — `failed` со словами о ключе подключения,
   сессия студии жива. Остановка наблюдателя гасит и его задачи.
3. Отмена и удаление идущего ролика сначала снимают его у шлюза. Строки меняются условием
   «ещё идёт»: отмена посреди скачивания выбрасывает скачанное.
4. База — только с цикла событий. Журнал — только id и коды: промпт, токен, картинки, ролики и
   имена файлов туда не пишутся.
"""
import asyncio
import itertools
import json
import logging
import re
import secrets
import uuid
from typing import AsyncIterator, Literal

import httpx
from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import Response
from pydantic import BaseModel, Field, ValidationError

import auth
import audio
import chains
import card
import clock
import connections
import db
import forms
import protected_policy
import prompt_catalog
import media
import mcp_sections
import model_options
import operations
import push
import sections
import state
import upstream
from connections import Connection
from image_upload import MAX_BODY, MAX_UPLOAD, VIDEO_PIXELS, VIDEO_UPLOAD, UploadError

log = logging.getLogger("studio")
router = APIRouter(prefix="/api/videos")

# Each playable file is an entry. The tool names in the SQL are from the Studio allowlist.
MCP_VIDEOS = f"""
SELECT COALESCE(f.media_id, j.id) AS id, j.user_id, j.id AS mcp_job_id, j.server_id, j.server, j.tool, j.stamp,
       j.status, j.error, COALESCE(NULLIF(j.model, ''), CASE
           WHEN instr(substr(json_extract(j.result, '$.text'), 1, 256), '. Запрос для Wan:') > 0 THEN 'wan' ELSE '' END
       ) AS model, j.model AS requested_model, j.prompt, j.created, j.finished, f.media_id,
       json_extract(j.result, '$.video') AS video, substr(json_extract(j.result, '$.text'), 1, 256) AS report,
       source.id AS source_media_id
FROM mcp_section_jobs j
LEFT JOIN (
    SELECT f.job_id, f.user_id, f.media_id FROM mcp_section_files f JOIN media m ON m.id = f.media_id
    WHERE m.user_id = f.user_id AND m.mime LIKE 'video/%'
) f ON f.job_id = j.id AND f.user_id = j.user_id
LEFT JOIN media source ON source.id = json_extract(j.result, '$.video.source_media_id') AND source.user_id = j.user_id
WHERE j.section = 'video' AND j.tool IN {tuple(sorted(mcp_sections.VIDEO_TOOLS))}
  AND (f.media_id IS NOT NULL OR j.status <> 'completed')
  AND NOT EXISTS (SELECT 1 FROM mcp_gallery_trash g WHERE g.id = COALESCE(f.media_id, j.id) AND g.user_id = j.user_id)
"""
MCP_VIDEO_STATES = {"queued": ("queued", "В очереди"), "waiting_gpu": ("queued", "Ожидает GPU"),
                    "running": ("in_progress", "Генерирую"), "saving": ("in_progress", "Сохраняю"),
                    "cancelled": ("cancelled", "Отменено")}
MCP_VIDEO_REPORT = re.compile(
    r"^([1-9][0-9]{0,4}[×x][1-9][0-9]{0,4}), ([0-9]{1,3}(?:\.[0-9]{1,3})?) с(?: \([^)]{1,40}\))?,"
    r" seed ([0-9]{1,16})\."
)
VIDEO_ID_RE = re.compile(r"video_[0-9a-f]{24}")
# загрузка картинки и ответ `queued` — ролик шлюз не ждёт; чтение mp4 — тот же срок на кусок
VIDEO_TIMEOUT_SEC = 120
# поиск задания, ответ на создание которого потерялся: список шлюза — один короткий запрос
ADOPT_TIMEOUT_SEC = 20
# часы шлюза и студии разные: задание считается созданным этим запросом с таким запасом
ADOPT_SKEW_SEC = 300
VIDEO_CONTENT_MAX = 300 * 1024 * 1024
# mp4 целиком: срок на кусок (VIDEO_TIMEOUT_SEC) медленную передачу не ограничивает
FETCH_SEC = 600
POLL_SEC = 5
POLL_MAX = 8                  # подключений наблюдается сразу
PAUSE_SEC = 60                # подключение, не ответившее по сети, столько не опрашивается
BODY_MAX = VIDEO_UPLOAD + (MAX_BODY - MAX_UPLOAD)
ACTIVE = ("queued", "in_progress")
WHERE_ACTIVE = "state IN ('queued', 'in_progress')"
FORGOTTEN = "шлюз забыл задание"
RETRYING = "не удалось сохранить файл — повторяю"
UNSAVED = "не удалось сохранить файл: хранилище недоступно"
EMPTY_RETRYING = "шлюз вернул пустой файл — скачиваю снова"
EMPTY_UNSAVED = "шлюз не выдал файл до конца срока хранения"
LOST_MANUAL = ("ролик мог начаться у шлюза, но в ленту не попадёт: с seed, заданным вручную, его не отличить "
               "от чужого в общей очереди шлюза. Шлюз сам снимет его по сроку; повторите — без seed студия "
               "находит такой ролик сама")
LOST_UNFOUND = "ролик мог начаться у шлюза, но в его очереди не найден; шлюз сам снимет его по сроку"
SENDING = "отправляю шлюзу"
INTERRUPTED = "служба перезапускалась, пока ролик уходил шлюзу"
#: строка SENDING моложе этого — её запрос ещё может идти (загрузка, ответ, поиск в списке шлюза)
SEND_STALE_SEC = 900
#: строку SENDING, которую шлюз не дал сверить (недоступен), наблюдатель бросает через столько
RESUME_GIVEUP_SEC = 3600
#: начало работы службы (recover): строка SENDING старше — её запрос оборвала остановка
BOOT = 0.0
TRANSFERS: dict[str, dict] = {}
#: «Ещё варианты» ролика — не больше стольких сразу
REPEAT_MAX = 4

#: задачи наблюдателя: id подключения → задача его роликов (одна на подключение)
WATCHING: "dict[int | None, asyncio.Task]" = {}
#: id подключения → до какого clock.NOW() его не опрашивать (шлюз не ответил по сети)
PAUSED: "dict[int, float]" = {}
#: номер прохода — сдвиг очереди подключений (start_pass)
_TURNS = itertools.count()


class VideoIn(BaseModel):
    connection_id: "int | None" = None
    model: "str | None" = Field(default=None, max_length=200)
    prompt: str = Field(default="", max_length=4000)
    orientation: Literal["source", "portrait", "landscape", "square"] = "source"
    refine_motion: bool = False
    seconds: int = Field(default=5, ge=1, le=30)
    sequence_seconds: int | None = Field(default=None, ge=6, le=600)
    quality: Literal["fast", "standard", "high", "native"] = "standard"
    smooth: bool = True
    seed: "int | None" = Field(default=None, ge=0, le=2**32 - 1)


class TooBig(Exception):
    """mp4 у шлюза больше VIDEO_CONTENT_MAX."""


class EmptyContent(Exception):
    """Шлюз не выдал ни одного байта ролика."""


def _profile(conn: Connection, body: VideoIn) -> None:
    option = model_options.get(conn, "video", body.model)
    fixed = option.get("fixed_seconds")
    if fixed is not None and body.seconds != fixed:
        raise HTTPException(422, {"code": "seconds", "message": f"длительность для модели — {fixed} с"})
    if option.get("format") == "video_native":
        body.quality, body.smooth = "native", False
    elif body.quality == "native":
        raise HTTPException(422, {"code": "quality", "message": "для модели не задан нативный профиль видео"})


# ---- строки ------------------------------------------------------------------

def _row(user_id: int, video_id: str):
    """Свой ролик не из корзины (`deleted`, trash.py), иначе 404."""
    row = state.DB.execute("SELECT * FROM videos WHERE id = ? AND user_id = ? AND deleted IS NULL",
                           (video_id, user_id)).fetchone()
    if row is None:
        raise HTTPException(404, {"code": "gone", "message": "такого ролика нет"})
    return row


def _out(row, with_chain=True, steps=None) -> dict:
    """Запись ленты; цепочка промптов — только у одной записи, в ленте — число шагов (как у картинок)."""
    end = row["finished"] if row["finished"] is not None else clock.NOW()
    chain = chains.of_video(row["user_id"], row) if with_chain else None
    out = {"id": row["id"], "state": row["state"], "progress": row["progress"], "detail": row["detail"],
           "prompt": row["prompt"], "prompt_source": row["prompt_source"], "seconds": row["seconds"],
           "quality": row["quality"], "smooth": bool(row["smooth"]), "seed": row["seed"], "model": row["model"],
           "source_media_id": row["source_media_id"], "media_id": row["media_id"], "created": row["created"],
           "elapsed": int(max(0, end - row["created"])), "steps": len(chain) if with_chain else steps}
    if with_chain:
        out["chain"] = chains.annotate(row["user_id"], chain)
    if row["sequence_seconds"]:
        out["sequence_seconds"] = row["sequence_seconds"]
        out["assembled_seconds"] = row["assembled_seconds"]
        if row["state"] in ACTIVE:
            out["media_id"] = None
            out["seconds"] = row["sequence_seconds"]
            out["progress"] = min(99, (100*row["assembled_seconds"] + row["progress"]*row["seconds"]) // out["seconds"])
    out.update(transfer_status(row["id"]))
    return card.mark(out, "video", row)


def _mcp_video(uid, video_id, *, job=False):
    query = " AND j.user_id = ? AND COALESCE(f.media_id, j.id) = ?"
    args = (uid, video_id)
    if job:
        query = " AND j.user_id = ? AND (COALESCE(f.media_id, j.id) = ? OR j.id = ?) ORDER BY f.media_id LIMIT 1"
        args += (video_id,)
    return state.DB.execute(MCP_VIDEOS + query, args).fetchone()


def _mcp_video_out(row, *, with_chain=True):
    metadata = json.loads(row["video"]) if row["video"] else {}
    arguments = metadata.get("arguments", {})
    seconds = arguments.get("seconds")
    seed, size = metadata.get("seed", arguments.get("seed")), None
    if type(seed) is not int or not 0 <= seed <= 2**53 - 1:
        seed = None
    # Spark's older jobs have a report and saved files, with no structured video metadata.
    if match := MCP_VIDEO_REPORT.match(row["report"] or ""):
        size = match[1].replace("x", "×")
        seconds = float(match[2])
        if int(match[3]) <= 2**53 - 1:
            seed = int(match[3])
    source, result = row["source_media_id"], row["media_id"]
    status, detail = ("done", "Готово") if result else MCP_VIDEO_STATES.get(row["status"], ("failed", "Ошибка"))
    finished = metadata.get("finished")
    if status in ACTIVE:
        finished = clock.NOW()
    source_chain = chains.of_source(row["user_id"], source)
    out = {"id": row["id"], "mcp_job_id": row["mcp_job_id"], "mcp_server_id": row["server_id"],
           "mcp_server": row["server"], "mcp_tool": row["tool"],
           "state": status, "detail": row["error"] or detail, "progress": None, "prompt": row["prompt"],
           "prompt_source": "given" if row["prompt"] else None, "seconds": seconds, "quality": arguments.get("quality"),
           "smooth": arguments.get("smooth"), "seed": seed, "model": row["model"], "size": size, "source_media_id": source,
           "media_id": result, "created": row["created"],
           "elapsed": int(max(0, finished - row["created"])) if finished is not None else None,
           "steps": len(source_chain) + 1}
    if with_chain:
        out["mcp_arguments"] = arguments
        step = chains.video_step(video_id=row["id"], prompt=out["prompt"], prompt_source=out["prompt_source"],
                                 seconds=seconds, quality=out["quality"], created=out["created"])
        if result:
            step["media_id"] = result
        out["chain"] = chains.annotate(row["user_id"], source_chain) + [step]
    return out


def _settle(video_id: str, state_: str, detail: str, media_id: "str | None" = None) -> bool:
    """Конец ролика, если он ещё идёт; False — его уже отменили или удалили."""
    if state_ in ("failed", "cancelled"):
        partial = state.DB.execute(f"SELECT media_id FROM videos WHERE id=? AND {WHERE_ACTIVE}"
                                   " AND assembled_seconds>0 AND media_id IS NOT NULL", (video_id,)).fetchone()
        if partial:
            state_, detail_, media_id = "done", "Сохранена готовая часть ролика", partial[0]
    progress = ", progress = 100, seconds = coalesce(nullif(assembled_seconds,0), seconds)" if state_ == "done" else ""
    changed = state.DB.execute(f"UPDATE videos SET state = ?, detail = ?, media_id = ?, finished = ?{progress}"
                               f" WHERE id = ? AND {WHERE_ACTIVE}",
                               (state_, detail, media_id, clock.NOW(), video_id)).rowcount == 1
    if changed:
        push.job_finished("videos", video_id)
    return changed


def _int(value, default):
    return value if isinstance(value, int) and not isinstance(value, bool) else default


def _text(value, default):
    return value if isinstance(value, str) and value.strip() else default


def _connection(row, *, gate: bool = False) -> "Connection | None":
    try:
        # ролик принят до смены правил доступа — наблюдатель доводит его и без доступа к общему подключению
        return connections.get(row["user_id"], row["connection_id"], gate=gate)
    except HTTPException:                         # подключение удалили из профиля
        return None


# ---- шлюз ------------------------------------------------------------------

def _url(conn: Connection, gateway_id: str, tail: str = "") -> str:
    return connections.slot_url(conn, f"/videos/{gateway_id}{tail}")


def _unreachable(e: Exception, conn: Connection) -> HTTPException:
    if isinstance(e, upstream.UpstreamRefused):
        return HTTPException(409, {"code": "refused", "message": upstream.refused_words(e, conn)})
    if isinstance(e, httpx.TimeoutException):
        return HTTPException(504, {"code": "timeout", "message": f"шлюз не ответил за {VIDEO_TIMEOUT_SEC} с"})
    return HTTPException(502, {"code": "gateway", "message": f"шлюз недоступен: {type(e).__name__}"})


def _refusal(r: httpx.Response, conn: Connection) -> HTTPException:
    """Отказ шлюза — с его кодом и понятными словами; 401 — 502 со словами о ключе подключения: сессия
    студии ни при чём, страница не должна уводить на вход."""
    code = r.status_code
    if code == 429:
        message = "очередь роликов полна — дождитесь готовых: " + (upstream.message(r) or "код 429")
    else:
        message = upstream.gateway_error(r, conn)
    return HTTPException(code if code in (400, 409, 429, 503, 504) else 502, {"code": "gateway", "message": message})


async def _gateway_delete(conn: Connection, gateway_id: str) -> httpx.Response:
    return await upstream.request(conn, "DELETE", _url(conn, gateway_id), timeout=VIDEO_TIMEOUT_SEC)


async def _drop(row) -> "str | None":
    """Снять ролик у шлюза: None — снят или снимать нечем, иначе — слова отказа."""
    conn = _connection(row)
    if conn is None or not row["gateway_id"]:
        return None
    try:
        r = await _gateway_delete(conn, row["gateway_id"])
    except upstream.UpstreamRefused:
        return None                               # адрес убран из списка — снять нельзя
    except httpx.HTTPError as e:
        return f"шлюз недоступен: {type(e).__name__}"
    if r.is_success or r.status_code == 404:
        return None
    return upstream.gateway_error(r, conn)


async def _drop_quietly(conn: Connection, gateway_id: str, video_id: str) -> None:
    try:
        r = await _gateway_delete(conn, gateway_id)
    except Exception as e:                        # noqa: BLE001 — шлюз сам забудет ролик по сроку
        log.warning("ролик %s: у шлюза не снят (%s)", video_id[:8], type(e).__name__)
        return
    if not (r.is_success or r.status_code == 404):
        log.warning("ролик %s: у шлюза не снят — код %s", video_id[:8], r.status_code)


async def cancel_user(user_id: int) -> None:
    """Все идущие ролики пользователя — снять у шлюза и пометить отменёнными (стирание истории,
    удаление и отключение учётки); отказ шлюза не мешает — забытое он снимет сам по сроку. Строка отправки
    (SENDING, без id шлюза) отменяется сразу: живой запрос снимет принятое сам (`_attach` не встанет), а у
    оборванного остановкой службы (как в `start_pass`) принятое ищется в списке шлюза по seed студии (`_pick`,
    как в `_resume`) — иначе строка отключённой учётки вечно ждала бы наблюдателя, а он — её учётку."""
    rows = state.DB.execute(f"SELECT * FROM videos WHERE user_id = ? AND {WHERE_ACTIVE}", (user_id,)).fetchall()
    for row in rows:
        conn, gateway_id = _connection(row), row["gateway_id"]
        if gateway_id is None:
            _settle(row["id"], "cancelled", "отменено")
            if conn is not None and (row["created"] < BOOT or row["created"] < clock.NOW() - SEND_STALE_SEC):
                found = _pick(await _listing(conn) or [], _form_of(row, conn), row["created"])
                gateway_id = found["id"] if found is not None else None
        if conn is not None and gateway_id is not None:
            await _drop_quietly(conn, gateway_id, row["id"])
        _settle(row["id"], "cancelled", "отменено")


# ---- ввод ------------------------------------------------------------------

def _video_connection(user_id: int, connection_id: "int | None" = None, model: "str | None" = None) -> Connection:
    """Подключение раздела «Видео» (sections.resolve): модель — только `wan` шлюза srvllm."""
    conn, _model = sections.resolve(user_id, "video", connection_id, model)
    return conn


async def _listing(conn: Connection) -> "list | None":
    """Список заданий шлюза (только для своего seed, п. 1 шапки); None — шлюз его не дал."""
    try:
        r = await upstream.request(conn, "GET", connections.slot_url(conn, "/videos"), timeout=ADOPT_TIMEOUT_SEC)
    except (httpx.HTTPError, upstream.UpstreamRefused):
        return None
    data = upstream.json_body(r).get("data") if r.is_success else None
    return data if isinstance(data, list) else None


async def _adopt(conn: Connection, form: dict, since: float) -> "dict | None":
    """Задание этого запроса в списке шлюза (п. 1 шапки; seed — только выбранный студией): тот же
    seed, длительность, качество, дорисовка и промпт (свой — `given`, пустой — не `given`), создано
    не раньше запроса и не принадлежит другой строке. Не ровно одно — None."""
    return _pick(await _listing(conn) or [], form, since)


def _pick(data: list, form: dict, since: float) -> "dict | None":
    found = [v for v in data
             if isinstance(v, dict) and isinstance(v.get("id"), str) and VIDEO_ID_RE.fullmatch(v["id"])
             and str(v.get("seed")) == form["seed"] and str(v.get("seconds")) == form["seconds"]
              and v.get("model", form.get("model")) == form.get("model")
             and v.get("quality") == form["quality"] and v.get("smooth") is (form["smooth"] == "true")
             and ((v.get("prompt"), v.get("prompt_source")) == (form["prompt"], "given") if "prompt" in form
                  else v.get("prompt_source") != "given")
             and _int(v.get("created_at"), 0) >= since - ADOPT_SKEW_SEC
             and state.DB.execute("SELECT 1 FROM videos WHERE gateway_id = ?", (v["id"],)).fetchone() is None]
    return found[0] if len(found) == 1 else None


async def _forget(user_id: int, media_id: str) -> None:
    await media.delete_async(user_id, media_id)


# ---- API -------------------------------------------------------------------

def prepare_frame(data, body):
    """Adapt the first frame locally with no additional upload to a model."""
    from io import BytesIO
    from PIL import Image, ImageFilter, ImageOps

    with Image.open(BytesIO(data), formats=("PNG", "JPEG", "WEBP")) as img:
        source = img.convert("RGB")
    if body.orientation != "source":
        size = {"portrait": (720, 1280), "landscape": (1280, 720), "square": (1024, 1024)}[body.orientation]
        frame = ImageOps.fit(source, size).filter(ImageFilter.GaussianBlur(radius=26))
        fitted = ImageOps.contain(source, size)
        frame.paste(fitted, ((size[0]-fitted.width)//2, (size[1]-fitted.height)//2))
        stream = BytesIO()
        frame.save(stream, format="PNG")
        data = stream.getvalue()
    else:
        frame = source
    prompt = body.prompt.strip()
    if body.refine_motion:
        light = frame.convert("L").resize((1, 1)).getpixel((0, 0))
        mood = "low-key" if light < 80 else "bright" if light > 175 else "balanced"
        framing = "wide" if frame.width > frame.height else "vertical" if frame.height > frame.width else "square"
        extra = prompt_catalog.render("video_prompt", framing=framing, light=mood, seconds=body.seconds)
        if extra is None:
            extra = (f"Keep the reference composition in a {framing} frame with consistent {mood} lighting. "
                 f"Use continuous motion over {body.seconds} seconds, stable perspective and natural acceleration.")
        prompt = (prompt + "\n" + extra).strip()
        if len(prompt) > 4000:
            raise UploadError("Сократите описание движения перед дополнением")
    return data, prompt


@router.post("", status_code=201)
async def create_video(request: Request):
    uid = request.state.user.id
    _video_connection(uid)                       # раздел без модели — отказ до чтения тела
    try:
        # разбор формы до 20 МиБ — доли секунды: в потоке (базы он не касается)
        fields, upload, _ = await asyncio.to_thread(forms.decode, await forms.read_body(request, BODY_MAX),
                                                    request.headers.get("content-type", ""), max_upload=VIDEO_UPLOAD)
        source_id = fields.pop("source_media_id", None)
        # Браузерная multipart-форма превращает LF в CRLF. Предел промпта и снимок цепочки
        # должны считать тот же текст, который пользователь редактировал в textarea.
        if "prompt" in fields:
            fields["prompt"] = fields["prompt"].replace("\r\n", "\n").replace("\r", "\n")
        # пустое поле — «по умолчанию»: seed случайный, длительность 5 с
        body = VideoIn.model_validate({k: v for k, v in fields.items() if v != ""})
        conn, body.model = sections.resolve(uid, "video", body.connection_id, body.model)
        if body.sequence_seconds:
            body.seconds = 5
            fixed = model_options.get(conn, "video", body.model).get("fixed_seconds")
            if fixed and (fixed != 5 or body.sequence_seconds % 5):
                raise UploadError("Модель не поддерживает выбранную длину серии")
        _profile(conn, body)
        image = await forms.photo(uid, upload, source_id, VIDEO_PIXELS)
        if body.orientation != "source" or body.refine_motion:
            if source_id and body.orientation != "source" and protected_policy.media_is_protected(uid, source_id):
                raise UploadError("Нельзя менять ориентацию защищённого источника")
            image, body.prompt = await asyncio.to_thread(prepare_frame, image, body)
            if body.orientation != "source":
                upload = image
    except UploadError as e:
        raise HTTPException(e.status, {"code": "image", "message": str(e)}) from None
    except ValidationError:
        raise HTTPException(422, {"code": "input", "message": "проверьте промпт (до 4000 знаков), длительность "
                                  "(целые 1–30 с), качество, дорисовку и seed"}) from None
    auth.recheck(request)
    operations.check(uid)
    if upload is not None:
        try:
            source_id = await media.save_async(uid, image, "image/png", "studio-video-source.png", thumb=True)
        except media.StorageError as e:
            raise HTTPException(503, {"code": "storage", "message": str(e)}) from None
    return _out(_row(uid, await _send(uid, conn, image, source_id, body, owned=upload is not None)))


async def _send(uid: int, conn: Connection, image: bytes, source_id: str, body: VideoIn, *, owned: bool) -> str:
    """Задание шлюзу и строка ленты; итог — id строки. owned — исходник записан этим запросом: отказ его убирает.

    Seed выбрала студия — строка `queued` без gateway_id встаёт ДО запроса (SENDING): остановка службы
    посреди запроса (выкладка) оставляет её, и наблюдатель после перезапуска находит принятое шлюзом
    задание по этому seed (`_resume`), а не оставляет ролик на карте без учёта. Seed пользователя ничего не
    доказывает (п. 1 шапки) — строка, как прежде, только после ответа."""
    _profile(conn, body)
    protected_policy.require_media(uid, protected_policy.api_model_trusted(conn), source_id)
    chosen = body.seed is None                   # seed выбрала студия — по нему можно найти своё задание
    seed = secrets.randbelow(2**32) if chosen else body.seed
    model = body.model
    form = {"model": model_options.api_id(conn, "video", model), "seconds": str(body.seconds), "quality": body.quality,
            "smooth": "true" if body.smooth else "false", "seed": str(seed)}
    prompt = body.prompt.strip()
    if prompt:
        form["prompt"] = prompt
    video_id, started = uuid.uuid4().hex, clock.NOW()

    def insert(gateway_id: "str | None", answer: dict) -> None:
        status = answer.get("status")
        prompt_source = _text(answer.get("prompt_source"), None)
        chain = chains.of_source(uid, source_id) + [chains.video_step(
            video_id=video_id, prompt=prompt, prompt_source=prompt_source, seconds=body.sequence_seconds or body.seconds,
            quality=body.quality, created=started)]
        state.DB.execute(
            "INSERT INTO videos(id, user_id, connection_id, gateway_id, source_media_id, prompt, prompt_source,"
            " seconds, quality, smooth, seed, state, progress, detail, created, chain, model, sequence_seconds)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (video_id, uid, conn.id, gateway_id, source_id, prompt, prompt_source, body.seconds, body.quality,
             int(body.smooth), _int(answer.get("seed"), seed), status if status in ACTIVE else "queued",
             min(100, max(0, _int(answer.get("progress"), 0))), _text(answer.get("detail"), "в очереди"), started,
             json.dumps(chain, ensure_ascii=False), model, body.sequence_seconds))

    if chosen:
        insert(None, {"detail": SENDING})
    answer, failure = await _submit(uid, conn, form, image, started, chosen)
    if failure is not None:
        log.warning("ролик пользователя %d не создан: %s", uid, failure.status_code)
        if owned:
            await media.delete_async(uid, source_id, video_attempt=video_id)
        else:
            state.DB.execute(f"DELETE FROM videos WHERE id = ? AND gateway_id IS NULL AND {WHERE_ACTIVE}", (video_id,))
        raise failure
    try:
        operations.check(uid)
    except HTTPException:
        await _drop_quietly(conn, answer["id"], video_id)
        state.DB.execute("DELETE FROM videos WHERE id = ? AND gateway_id IS NULL", (video_id,))
        if owned:
            await media.delete_async(uid, source_id, video_attempt=video_id)
        raise
    if not media.alive(uid, source_id):           # фото удалили, пока шлюз принимал ролик
        await _drop_quietly(conn, answer["id"], video_id)
        state.DB.execute(f"DELETE FROM videos WHERE id = ? AND gateway_id IS NULL AND {WHERE_ACTIVE}", (video_id,))
        raise HTTPException(404, media.GONE)
    if not chosen:
        insert(answer["id"], answer)
    elif not _attach(video_id, answer["id"], answer):
        # пока шлюз принимал ролик, его отменили или удалили: принятое — снять, строка — как есть
        await _drop_quietly(conn, answer["id"], video_id)
        _row(uid, video_id)                       # удалили — 404 gone
        return video_id
    log.info("ролик %s: создан, %d с, %s", video_id[:8], body.seconds, body.quality)
    return video_id


async def _submit(uid, conn, form, image, started, chosen):
    failure, answer, lost = None, {}, False
    try:
        r = await upstream.request(conn, "POST", connections.slot_url(conn, "/videos"), timeout=VIDEO_TIMEOUT_SEC,
                                   data=form, files={"input_reference": ("input.png", image, "image/png")})
    except (httpx.HTTPError, upstream.UpstreamRefused) as e:
        failure = _unreachable(e, conn)
        # соединения не было — задания у шлюза нет; иначе запрос мог дойти, а ответ — потеряться
        lost = isinstance(e, httpx.HTTPError) and not isinstance(e, (httpx.ConnectError, httpx.ConnectTimeout,
                                                                      httpx.PoolTimeout))
    else:
        answer = upstream.json_body(r)
        if not r.is_success:
            failure = _refusal(r, conn)
            lost = r.status_code in (502, 504)          # отказ прокси перед переводчиком
        elif not isinstance(answer.get("id"), str) or not VIDEO_ID_RE.fullmatch(answer["id"]):
            failure = HTTPException(502, {"code": "gateway", "message": "шлюз вернул ролик без id"})
    if lost:
        # seed пользователя в общем списке шлюза ничего не доказывает: ищем только по seed студии
        if chosen and (found := await _adopt(conn, form, started)) is not None:
            log.warning("ролик пользователя %d: ответ шлюза потерялся — задание найдено в его списке", uid)
            failure, answer = None, found
        else:
            failure = HTTPException(failure.status_code, {"code": failure.detail["code"], "message":
                                    f"{failure.detail['message']} — {LOST_UNFOUND if chosen else LOST_MANUAL}"})
    return answer, failure


def _attach(video_id: str, gateway_id: str, answer: dict) -> bool:
    """Строке, ушедшей шлюзу (SENDING), — id его задания и ход; False — её уже отменили или удалили."""
    status = answer.get("status")
    return state.DB.execute(
        "UPDATE videos SET gateway_id = ?, state = ?, progress = ?, detail = ?,"
        " prompt_source = COALESCE(?, prompt_source), seed = COALESCE(?, seed)"
        f" WHERE id = ? AND gateway_id IS NULL AND {WHERE_ACTIVE}",
        (gateway_id, status if status in ACTIVE else "queued", min(100, max(0, _int(answer.get("progress"), 0))),
         _text(answer.get("detail"), "в очереди"), _text(answer.get("prompt_source"), None),
         _int(answer.get("seed"), None), video_id)).rowcount == 1


def _asked_prompt(row) -> str:
    """Промпт запроса ролика: свой шаг цепочки (снимок запроса; столбец prompt шлюз заменяет придуманным),
    у строк без цепочки — столбец, если промпт не придумал шлюз."""
    if row["chain"]:
        steps = json.loads(row["chain"])
        if steps and steps[-1].get("kind") == "video":
            return steps[-1].get("prompt") or ""
    return row["prompt"] if row["prompt_source"] in (None, "given") else ""


class RepeatIn(BaseModel):
    count: int = Field(default=1, ge=1, le=REPEAT_MAX)
    source: mcp_sections.FileIn | None = None


@router.post("/{video_id}/repeat", status_code=201)
async def repeat_video(video_id: str, request: Request):
    """«Повторить» (count 1) и «Ещё варианты» (2–REPEAT_MAX): тот же исходник, промпт, длительность, качество и
    дорисовка, подключение ролика (удалённое — связь раздела с моделью ролика) и новый seed студии у каждого. Промпт — тот, что был в запросе: свой
    (`given`) повторяется, придуманный шлюзом — снова на усмотрение шлюза. Задания уходят шлюзу по одному
    (очередь — у шлюза); отказ после первого — уже принятые остаются, в ответе `message` словами."""
    uid = request.state.user.id
    remote = _mcp_video(uid, video_id)
    needs_source = remote is not None and not remote["source_media_id"]
    limit = (mcp_sections.UPLOAD_MAX + 2) // 3 * 4 + 4096 if needs_source else 1024
    try:
        body = RepeatIn.model_validate_json(await forms.read_body(request, limit) or b"{}")
    except ValidationError:
        raise HTTPException(422, {"code": "input", "message": f"вариантов — от 1 до {REPEAT_MAX}"}) from None
    if remote is not None:
        return await _repeat_mcp(uid, remote, body)
    row = _row(uid, video_id)
    # Если прежнее подключение недоступно, берём доступную связь раздела с моделью ролика.
    conn_id = row["connection_id"] if _connection(row, gate=True) is not None else None
    conn = _video_connection(uid, conn_id, row["model"])
    try:
        image = await forms.photo(uid, None, row["source_media_id"], VIDEO_PIXELS)
    except UploadError as e:
        raise HTTPException(e.status, {"code": "image", "message": str(e)}) from None
    operations.check(uid)
    sequence = row["seconds"] if row["sequence_seconds"] and row["seconds"] > 5 else None
    clip = VideoIn(prompt=_asked_prompt(row), seconds=5 if sequence else row["seconds"], sequence_seconds=sequence,
                   quality=row["quality"],
                   smooth=bool(row["smooth"]), model=row["model"])
    made, message = [], None
    for _ in range(body.count):
        try:
            made.append(await _send(uid, conn, image, row["source_media_id"], clip, owned=False))
        except HTTPException as e:
            if not made:
                raise
            message = e.detail.get("message") if isinstance(e.detail, dict) else str(e.detail)
            break
    log.info("ролик %s: повтор — %d из %d", video_id[:8], len(made), body.count)
    rows = [state.DB.execute("SELECT * FROM videos WHERE id = ?", (v,)).fetchone() for v in made]
    return {"items": [_out(r) for r in rows if r is not None], "message": message}


async def _repeat_mcp(uid, row, repeat):
    source = mcp_sections.FileIn(media_id=row["source_media_id"]) if row["source_media_id"] else repeat.source
    if row["status"] in mcp_sections.GALLERY_ACTIVE or source is None:
        raise HTTPException(409, {"code": "source", "message": "Для повтора выберите исходное фото"})
    if row["video"]:
        arguments = {key: value for key, value in json.loads(row["video"])["arguments"].items() if key != "seed"}
    else:
        stored = _mcp_video_out(row, with_chain=False)
        arguments = {}
        if stored["seconds"] is not None:
            arguments["seconds"] = stored["seconds"]
        if row["requested_model"]:
            arguments["model"] = row["requested_model"]
    if row["prompt"]:
        arguments["prompt"] = row["prompt"]
    body = mcp_sections.RunIn(tool=row["tool"], arguments=arguments, record=True,
                             files={"artifact_id": source})
    items, message = [], None
    for _ in range(repeat.count):
        try:
            reply = await mcp_sections.run_tool("video", row["server_id"], uid, body, stamp=row["stamp"])
        except HTTPException as exc:
            if not items:
                raise
            message = exc.detail.get("message") if isinstance(exc.detail, dict) else str(exc.detail)
            break
        saved = reply["history"]
        job_id = saved["id"]
        source_id = ((saved["result"] or {}).get("video") or {}).get("source_media_id")
        if source_id:
            body.files["artifact_id"] = mcp_sections.FileIn(media_id=source_id)
        entries = state.DB.execute(MCP_VIDEOS + " AND j.user_id = ? AND j.id = ? ORDER BY f.media_id", (uid, job_id))
        items.extend(_mcp_video_out(entry, with_chain=False) for entry in entries)
    return {"items": items, "message": message}


@router.get("")
async def list_videos(request: Request, before: "float | None" = None,
                      before_id: "str | None" = Query(None, max_length=64), after: "float | None" = None,
                      after_id: "str | None" = Query(None, max_length=64), limit: int = Query(60, ge=1, le=100),
                      model: "str | None" = Query(None, max_length=200)):
    """Лента: новые сверху, вместе с идущими; следующая страница — before=<created>&before_id=<id> последней;
    after=<created>&after_id=<id> записи — ближайшие более новые (просмотр записи вне загруженной ленты);
    model — только ролики этой модели (чип модели в шапке ленты)."""
    if (after is None) != (after_id is None):
        raise HTTPException(422, {"code": "after", "message": "after и after_id — только вместе"})
    uid = request.state.user.id
    extra, args = (" AND deleted IS NULL AND model = ?", (model,)) if model else (" AND deleted IS NULL", ())
    newer = None if after is None else (after, after_id)
    native = db.page(state.DB, "videos", uid, before, before_id, limit, extra=extra, extra_args=args, after=newer).fetchall()
    remote = db.page(state.DB, "(" + MCP_VIDEOS + ")", uid, before, before_id, limit,
                     extra=" AND model = ?" if model else "", extra_args=args, after=newer)
    steps = chains.video_counts(uid, native)
    items = [_out(row, with_chain=False, steps=steps[row["id"]]) for row in native]
    items.extend(_mcp_video_out(row, with_chain=False) for row in remote)
    items.sort(key=lambda item: (item["created"], item["id"]), reverse=True)
    return {"items": items[-limit:] if newer else items[:limit]}


@router.get("/{video_id}")
async def video_status(video_id: str, request: Request):
    uid = request.state.user.id
    remote = _mcp_video(uid, video_id, job=True)
    return _mcp_video_out(remote) if remote is not None else _out(_row(uid, video_id))


def share_row(uid, video_id):
    remote = _mcp_video(uid, video_id)
    return _mcp_video_out(remote, with_chain=False) if remote is not None else _row(uid, video_id)


@router.post("/{video_id}/cancel")
async def cancel_video(video_id: str, request: Request):
    """Снять у шлюза и пометить отменённым; шлюз недоступен — 502, ролик идёт дальше."""
    uid = request.state.user.id
    if remote := _mcp_video(uid, video_id, job=True):
        await mcp_sections.cancel_gallery(uid, "video", remote["mcp_job_id"])
        return _mcp_video_out(_mcp_video(uid, video_id, job=True))
    row = _row(uid, video_id)
    if row["state"] in ACTIVE:
        words = await _drop(row)
        if words is not None:
            raise HTTPException(502, {"code": "gateway", "message": words})
        if _settle(video_id, "cancelled", "отменено"):
            log.info("ролик %s: отменён", video_id[:8])
    return _out(_row(uid, video_id))


@router.delete("/{video_id}", status_code=204)
async def delete_video(video_id: str, request: Request):
    """Идущий — сначала снять у шлюза (отказ — 502, ролик идёт дальше); затем в корзину (`deleted`, trash.py),
    идущий — ещё и отменённым: наблюдатель его больше не ждёт. Строка и файлы — до `purge`."""
    uid = request.state.user.id
    remote = _mcp_video(uid, video_id)
    if remote is not None:
        await mcp_sections.cancel_gallery(uid, "video", remote["mcp_job_id"])
        remote = _mcp_video(uid, video_id)
        if remote is not None:
            mcp_sections.trash_gallery(remote, "video", source_id=remote["source_media_id"])
        return Response(status_code=204)
    row = _row(uid, video_id)
    if row["state"] in ACTIVE:
        words = await _drop(row)
        if words is not None:
            raise HTTPException(502, {"code": "gateway", "message": words})
    _row(uid, video_id)                           # пока снимали, ролик могли убрать в корзину
    state.DB.execute("UPDATE videos SET deleted = ? WHERE id = ?", (clock.NOW(), video_id))
    _settle(video_id, "cancelled", "отменено")    # кончившийся (и положенный наблюдателем) — как есть
    log.info("ролик %s: в корзине", video_id[:8])
    return Response(status_code=204)


async def purge(user_id: int, item_id: str) -> None:
    """Окончательно: строка и её файлы (кроме тех, на что ссылается другая запись). Строки уже нет — ничего."""
    row = state.DB.execute("SELECT * FROM videos WHERE id = ? AND user_id = ?", (item_id, user_id)).fetchone()
    if row is None:
        return
    state.DB.execute("DELETE FROM videos WHERE id = ?", (item_id,))
    for media_id in {row["media_id"], row["source_media_id"]} - {None}:
        if not media.referenced(user_id, media_id):
            await media.delete_async(user_id, media_id)
    log.info("ролик %s: удалён", item_id[:8])


# ---- наблюдатель -------------------------------------------------------------

def transfer_status(video_id):
    transfer = TRANSFERS.get(video_id)
    return {"transfer": dict(transfer), "detail": "Сохраняю в Studio", "progress": None} if transfer is not None else {}


async def _limited(chunks: AsyncIterator[bytes], transfer: dict) -> AsyncIterator[bytes]:
    size = 0
    async for chunk in chunks:
        size += len(chunk)
        if size > VIDEO_CONTENT_MAX:
            raise TooBig()
        transfer["received"] = size
        yield chunk
    if size == 0:
        raise EmptyContent()


async def _fail(row, detail: str, conn: "Connection | None" = None) -> None:
    """Ролик не получился; шлюз, который его ещё помнит (conn), снимает его — не держит в очереди."""
    if _settle(row["id"], "failed", detail):
        log.info("ролик %s: не получился", row["id"][:8])
    if conn is not None:
        await _drop_quietly(conn, row["gateway_id"], row["id"])


def _update(row, body: dict) -> "tuple[bool, int | None]":
    """Ход ролика по ответу шлюза; итог — строка ещё активна и её seed."""
    status = body.get("status")
    seed = _int(body.get("seed"), row["seed"])
    progress = _int(body.get("progress"), row["progress"])
    limit = 99 if status == "completed" else 100
    changed = state.DB.execute(f"UPDATE videos SET state = ?, progress = ?, detail = ?, prompt = ?, prompt_source = ?, seed = ?"
                     f" WHERE id = ? AND {WHERE_ACTIVE}",
                     (status if status in ACTIVE else row["state"],
                      min(limit, max(0, progress)),
                      _text(body.get("detail"), row["detail"]), _text(body.get("prompt"), row["prompt"]),
                      _text(body.get("prompt_source"), row["prompt_source"]), seed, row["id"])).rowcount == 1
    return changed, seed


def _failure_words(body: dict) -> str:
    error = body.get("error")
    text = error.get("message") if isinstance(error, dict) else error
    text = text or body.get("detail")
    return f"ролик не получился: {str(text)[:300]}" if text else "ролик не получился"


def _forgotten(row) -> str:
    """Шлюз ролика не знает: забыл сам — или готовый ролик не лёг на шару, пока шлюз его держал."""
    return {RETRYING: UNSAVED, EMPTY_RETRYING: EMPTY_UNSAVED}.get(row["detail"], FORGOTTEN)


async def _fetch(row, conn: Connection, seed: "int | None") -> None:
    """Готовый mp4 — потоком со шлюза на шару, затем снять у шлюза и пометить готовым."""
    uid, gateway_id = row["user_id"], row["gateway_id"]
    name = f"studio-video-{seed if seed is not None else gateway_id}.mp4"
    try:
        async with clock.TIMEOUT(FETCH_SEC), upstream.stream(conn, "GET", _url(conn, gateway_id, "/content"),
                                                               timeout=VIDEO_TIMEOUT_SEC) as r:
            if r.status_code != 200:
                await r.aread()
                if r.status_code == 404:
                    await _fail(row, _forgotten(row))
                elif r.status_code in (401, 403):
                    await _fail(row, upstream.gateway_error(r, conn))
                else:
                    log.warning("ролик %s: mp4 не отдан — код %s", row["id"][:8], r.status_code)
                return
            length = r.headers.get("content-length", "")
            total = int(length) if length.isascii() and length.isdecimal() and len(length) <= 10 else None
            if r.headers.get("content-encoding", "identity") != "identity" or not total:
                total = None
            transfer = TRANSFERS[row["id"]] = {"received": 0, "total": total}
            try:
                media_id = await media.save_stream(uid, _limited(r.aiter_bytes(), transfer), "video/mp4", name,
                                                   max_bytes=VIDEO_CONTENT_MAX)
            finally:
                if TRANSFERS.get(row["id"]) is transfer:
                    TRANSFERS.pop(row["id"], None)
    except upstream.UpstreamRefused as e:        # адрес убран или подключение сменили после опроса
        await _fail(row, upstream.refused_words(e, conn))
        return
    except TimeoutError:                          # save_stream уже убрал недописанный файл
        log.info("ролик %s: mp4 не скачан за %d с — следующий проход", row["id"][:8], FETCH_SEC)
        return
    except TooBig:
        log.warning("ролик %s: mp4 больше %d МиБ", row["id"][:8], VIDEO_CONTENT_MAX >> 20)
        await _fail(row, f"ролик больше {VIDEO_CONTENT_MAX >> 20} МиБ — в историю не взят", conn)
        return
    except (media.StorageError, EmptyContent) as e:
        detail = EMPTY_RETRYING if isinstance(e, EmptyContent) else RETRYING
        log.warning("ролик %s: %s", row["id"][:8], detail)
        state.DB.execute(f"UPDATE videos SET detail = ? WHERE id = ? AND {WHERE_ACTIVE}", (detail, row["id"]))
        return
    except httpx.HTTPError as e:
        log.info("ролик %s: mp4 не скачан (%s) — следующий проход", row["id"][:8], type(e).__name__)
        return
    except HTTPException:
        # Очистка/отключение во время скачивания: media уже убрал файл.
        await _drop_quietly(conn, gateway_id, row["id"])
        return
    if row["sequence_seconds"]:
        try:
            await _advance(row, conn, media_id)
        except (HTTPException, audio.AudioError, media.StorageError, OSError, ValueError):
            await _fail(row, "Не удалось продолжить ролик")
        finally:
            await _drop_quietly(conn, gateway_id, row["id"])
        return
    # сначала «готово» в базе, потом снять у шлюза: обрыв между ними не теряет скачанный ролик
    if not _settle(row["id"], "done", "готово", media_id):
        await _forget(uid, media_id)       # пока качали, ролик отменили или удалили
    else:
        log.info("ролик %s: готов, в истории", row["id"][:8])
    await _drop_quietly(conn, gateway_id, row["id"])


async def _video_chunks(path):
    from async_file import reading, file_io
    async with reading(path) as stream:
        while chunk := await file_io(stream.read, 1 << 20):
            yield chunk


async def _advance(row, conn, current):
    """Checkpoint a playable prefix before scheduling the next five seconds on the same connection."""
    uid, vid = row["user_id"], row["id"]
    previous = row["media_id"]
    assembled = row["assembled_seconds"] + row["seconds"]
    remaining = row["sequence_seconds"] - assembled
    joined, image = audio.temp(".mp4"), audio.temp(".png")
    owned = {current}
    try:
        combined = current
        if previous:
            sources = [media.path(uid, key) for key in (previous, current)]
            await audio._operate("concat_video", sources, joined)
            combined = await media.save_stream(uid, _video_chunks(joined), "video/mp4", "sequence.mp4", VIDEO_CONTENT_MAX)
            owned.add(combined)
        seed = secrets.randbelow(2**32)
        changed = state.DB.execute(
            "UPDATE videos SET media_id=?, assembled_seconds=?, seconds=?, gateway_id=NULL, seed=?,"
            " state='queued', progress=0, detail=?"
            f" WHERE id=? AND gateway_id=? AND {WHERE_ACTIVE} AND deleted IS NULL",
            (combined, assembled, min(5, remaining) or assembled, seed, SENDING, vid, row["gateway_id"])).rowcount
        if not changed:
            return
        owned.remove(combined)
        if previous:
            owned.add(previous)
        if not remaining:
            _settle(vid, "done", "готово", combined)
            return
        await audio._operate("last_frame", [media.path(uid, current)], image)
        if image.stat().st_size > VIDEO_UPLOAD:
            raise ValueError()
        frame = await asyncio.to_thread(image.read_bytes)
        if not frame.startswith(b"\x89PNG"):
            raise ValueError()
        live = _row(uid, vid)
        if live["state"] not in ACTIVE or live["media_id"] != combined:
            return
        operations.check(uid)
        active = _video_connection(uid, row["connection_id"], row["model"])
        if active.base_url != conn.base_url:
            raise ValueError()
        protected_policy.require_media(uid, protected_policy.api_model_trusted(active), row["source_media_id"])
        form = _form_of(live, active)
        answer, failure = await _submit(uid, active, form, frame, clock.NOW(), True)
        if failure is not None:
            raise failure
        if not _attach(vid, answer["id"], answer):
            await _drop_quietly(active, answer["id"], vid)
    finally:
        await audio.remove_temp(joined, image)
        for mid in owned:
            if not media.referenced(uid, mid):
                await _forget(uid, mid)


def recover() -> None:
    """Старт службы: строки SENDING старше этой отметки — оборванные остановкой, их сверяет наблюдатель."""
    global BOOT
    BOOT = clock.NOW()


def _form_of(row, conn) -> dict:
    form = {"model": model_options.api_id(conn, "video", row["model"]), "seconds": str(row["seconds"]),
            "quality": row["quality"], "smooth": "true" if row["smooth"] else "false",
            "seed": str(row["seed"])}
    if row["prompt"]:
        form["prompt"] = row["prompt"]
    return form


async def _resume(row, conn: Connection) -> None:
    """Строка SENDING, чей запрос оборвался (остановка службы посреди отправки): задание, принятое шлюзом,
    ищется по seed студии (`_pick`, как у потерянного ответа) и берётся строкой — дальше его ведёт обычный
    опрос; не найдено — `failed` словами. Шлюз списка не дал — следующий проход, до RESUME_GIVEUP_SEC."""
    data = await _listing(conn)
    if data is None:
        if row["created"] < clock.NOW() - RESUME_GIVEUP_SEC:
            await _fail(row, f"{INTERRUPTED} — {LOST_UNFOUND}")
        return
    found = _pick(data, _form_of(row, conn), row["created"])
    if found is None:
        await _fail(row, f"{INTERRUPTED} — {LOST_UNFOUND}")
    elif _attach(row["id"], found["id"], found):
        log.warning("ролик %s: отправка оборвалась — задание найдено в списке шлюза", row["id"][:8])
    elif not state.DB.execute("SELECT 1 FROM videos WHERE gateway_id=?", (found["id"],)).fetchone():
        await _drop_quietly(conn, found["id"], row["id"])


async def _poll(row) -> None:
    conn = _connection(row)
    if conn is None:
        await _fail(row, "подключение шлюза удалено из профиля")
        return
    if row["gateway_id"] is None:
        await _resume(row, conn)
        return
    try:
        r = await upstream.request(conn, "GET", _url(conn, row["gateway_id"]), timeout=VIDEO_TIMEOUT_SEC)
    except upstream.UpstreamRefused as e:
        await _fail(row, upstream.refused_words(e, conn))
        return
    except httpx.HTTPError as e:
        PAUSED[conn.id] = clock.NOW() + PAUSE_SEC
        log.info("ролик %s: шлюз недоступен (%s) — подключение %d ждёт %d с", row["id"][:8], type(e).__name__,
                 conn.id, PAUSE_SEC)
        return
    if r.status_code == 404:
        await _fail(row, _forgotten(row))
        return
    if r.status_code in (401, 403):
        await _fail(row, upstream.gateway_error(r, conn))
        return
    if not r.is_success:
        log.warning("ролик %s: статус не получен — код %s", row["id"][:8], r.status_code)
        return
    body = upstream.json_body(r)
    active, seed = _update(row, body)
    if not active:
        return
    if body.get("status") == "completed":
        await _fetch(row, conn, seed)
    elif body.get("status") == "failed":
        await _fail(row, _failure_words(body), conn)


def _paused(conn_id: "int | None") -> bool:
    return PAUSED.get(conn_id, 0) > clock.NOW()


async def _poll_rows(rows) -> None:
    """Ролики одного подключения — по очереди; сбой одного не мешает остальным, а шлюз, не
    ответивший по сети, не ждёт таймаута на каждом."""
    for row in rows:
        if _paused(row["connection_id"]):
            return
        try:
            with operations.bind(row["user_id"]):
                operations.check(row["user_id"])
                await _poll(row)
        except Exception as e:                    # noqa: BLE001 — наблюдатель не должен вставать
            log.warning("ролик %s: сбой прохода (%s)", row["id"][:8], type(e).__name__)


def start_pass() -> "list[asyncio.Task]":
    """Проход (п. 2 шапки): ролики каждого подключения — своей задачей, не больше POLL_MAX сразу;
    подключение в работе или на паузе пропускается. Итог — начатые задачи. Места заняты — подключения
    берутся по кругу (сдвиг на проход), иначе свободное место снова доставалось бы самому старому."""
    now = clock.NOW()
    for conn_id in [c for c, until in PAUSED.items() if until <= now]:
        del PAUSED[conn_id]                       # пауза кончилась — запись не копится до перезапуска
    # строка без id шлюза — отправка (SENDING): чужая забота, пока её запрос может идти
    rows = state.DB.execute(f"SELECT * FROM videos WHERE {WHERE_ACTIVE} AND (gateway_id IS NOT NULL"
                            " OR created < ? OR created < ?) ORDER BY created",
                            (BOOT, now - SEND_STALE_SEC)).fetchall()
    by_conn: "dict[int | None, list]" = {}
    for row in rows:
        by_conn.setdefault(row["connection_id"], []).append(row)
    order = list(by_conn)
    if order:
        shift = next(_TURNS) % len(order)
        order = order[shift:] + order[:shift]
    started = []
    for conn_id in order:
        group = by_conn[conn_id]
        if len(WATCHING) >= POLL_MAX:
            break
        if conn_id in WATCHING or _paused(conn_id):
            continue
        task = WATCHING[conn_id] = asyncio.create_task(_poll_rows(group))
        task.add_done_callback(lambda t, key=conn_id: WATCHING.pop(key) if WATCHING.get(key) is t else None)
        started.append(task)
    return started


async def poll_once() -> None:
    """Один проход до конца его задач (тесты; наблюдатель их не ждёт)."""
    await asyncio.gather(*start_pass())


async def _watch() -> None:
    try:
        while True:
            try:
                start_pass()
            except Exception as e:                # noqa: BLE001 — наблюдатель не должен вставать
                log.warning("наблюдатель роликов: сбой прохода (%s)", type(e).__name__)
            await clock.SLEEP(POLL_SEC)
    finally:                                      # остановка службы: опросы и скачивания — тоже
        tasks = list(WATCHING.values())
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


def start_watcher() -> asyncio.Task:
    return asyncio.create_task(_watch())
