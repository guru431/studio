"""Распознавание и озвучка: шлюз srvllm и внешний сервис OpenAI-стиля (спека 2026-10-20-studio-
sections-voice-design, 6.1 и 6.3–6.5; контракт шлюза сверен с llm_routers 2026-10-20).

- srvllm: расшифровка — `/speech/asr` WhisperX с собеседниками (запрос — ASR_QUERY, поле файла
  `audio_file`; текст собирается из сегментов, `speaker` может не быть); голосовой ввод — GigaAM
  `/speech/lite/transcriptions` или WhisperX `/speech/transcriptions` (`file`); озвучка — Qwen3-TTS
  `/speech/tts-qwen` и F5-TTS `/speech/tts-f5` (`text`, `language`, `ref_text`, `ref_audio`; ответ — WAV).
- Внешний сервис: `/audio/transcriptions` (расшифровка — `verbose_json` с временем сегментов, без собеседников;
  на 400 — повтор с `json`, текст одной репликой; модели `*-diarize*` — `diarized_json`, реплики по `speaker`;
  ввод — `json`) и `/audio/speech` (JSON с голосом по имени; ответ — mp3).
- Расшифровка, пришедшая текстом (результат MCP): `segments_from_labeled` — строки «Говорящий N:», «Speaker N:»,
  «Собеседник N:»; `segments_from_srt` — субтитры SRT.
- 503 (карта занята, `busy` Qwen) — Busy: ждать и повторять решает вызывающий; прочие отказы —
  SpeechError словами. Освобождения слотов `asr` и `tts-qwen` у шлюза нет: перед речью студия
  освобождает модели картинок и gemma-abl (`free_card`), чтобы карта досталась речи.
- Язык распознавания (`LANGUAGES`, None — «Авто»): srvllm — `language=` в запросе `/speech/asr` (поле формы у
  `/speech/transcriptions`), s06 и внешний сервис — поле `language`; «Авто» — поля нет. GigaAM — только русский, без поля.
- Пределы (`limits`): srvllm и s06 — `GET <адрес>/speech/limits` (`max_seconds`), кэш LIMITS_TTL_SEC; нет маршрута или
  внешний сервис — `transcripts.DURATION_MAX`. Инструмент MCP — пометка `studio/limits` (`tool_limits`).
- Звук, текст и имена в журнал не пишутся.
"""
import asyncio
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlencode

import httpx

import clock
import images
import model_options
import upstream
from studio_native import core

ASR_QUERY = {"diarize": "true", "word_timestamps": "true", "output_format": "json"}
LANGUAGES = ("ru", "en")         # язык распознавания; None — «Авто»
LIMITS_TTL_SEC = 600
LIMITS_TIMEOUT_SEC = 10
LIMITS_MIN_SEC = 60              # предел короче — неверный ответ: части по секунде не режем
#: (id подключения, адрес) → (когда спросили, Limits)
LIMITS: dict = {}
ASR_TIMEOUT_SEC = 2460          # таймаут LiteLLM маршрута /speech/asr и /speech/transcriptions
LITE_TIMEOUT_SEC = 180
TTS_TIMEOUT_SEC = 720
EXTERNAL_TIMEOUT_SEC = 600
TTS_LANGUAGE = "Russian"
#: язык озвучки шлюза: код Studio (`speeches.language`) → значение поля `language` Qwen3-TTS и F5-TTS
TTS_LANGUAGES = {"ru": "Russian", "en": "English"}
SILERO_PHRASE_MAX = 400
LABEL = "Собеседник {}"          # метка собеседника по порядку первого появления (с 1)


class Busy(Exception):
    """Карта занята (503 шлюза) или Qwen озвучивает другое: повторить позже."""


class SpeechError(Exception):
    """Отказ службы речи — словами для человека."""


class BadRequest(SpeechError):
    """400 службы: запрос не принят (у внешнего сервиса — в том числе формат ответа)."""


@dataclass(frozen=True)
class Segment:
    start: float
    end: float
    speaker: "str | None"
    text: str


@dataclass(frozen=True)
class Limits:
    max_seconds: int


def _max_seconds(value) -> "int | None":
    return value if type(value) is int and value >= LIMITS_MIN_SEC else None


async def limits(conn, model: str) -> Limits:
    """Самая длинная запись, которую источник распознаёт за один запрос. srvllm и s06 — их маршрут пределов (кэш
    LIMITS_TTL_SEC и на «нет маршрута»); внешний сервис, нет маршрута, неверный ответ — `transcripts.DURATION_MAX`.
    Сбой сети не кэшируется."""
    import transcripts                       # transcripts импортирует speech
    fallback = Limits(transcripts.DURATION_MAX)
    configured = model_options.get(conn, "transcribe", model).get("max_audio_seconds")
    if configured is not None:
        return Limits(configured)
    if not (conn.s06 or conn.kind == "srvllm"):
        return fallback
    key = (conn.id, conn.base_url)
    cached = LIMITS.get(key)
    if cached is not None and clock.NOW() - cached[0] < LIMITS_TTL_SEC:
        return cached[1]
    try:
        r = await upstream.request(conn, "GET", f"{conn.base_url}/speech/limits", timeout=LIMITS_TIMEOUT_SEC)
    except (httpx.HTTPError, upstream.UpstreamRefused):
        return fallback
    if r.status_code not in (200, 404):
        return fallback
    seconds = _max_seconds(upstream.json_body(r).get("max_seconds")) if r.status_code == 200 else None
    found = Limits(seconds) if seconds else fallback
    LIMITS[key] = (clock.NOW(), found)
    return found


def tool_limits(tool: dict) -> "Limits | None":
    """Предел инструмента MCP из `_meta["studio/limits"].max_seconds`; нет или неверный — None."""
    meta = tool.get("_meta") if isinstance(tool, dict) else None
    raw = meta.get("studio/limits") if isinstance(meta, dict) else None
    seconds = raw.get("max_seconds") if isinstance(raw, dict) else None
    return Limits(seconds) if type(seconds) is int and seconds > 0 else None


def language_of(value) -> "str | None":
    """Язык запроса: «ru»/«en», пусто — «Авто» (None); другое — ValueError."""
    if value in (None, "", "auto"):
        return None
    if value not in LANGUAGES:
        raise ValueError(value)
    return value


async def _post(conn, url: str, timeout: float, **kw) -> httpx.Response:
    try:
        r = await upstream.request(conn, "POST", url, timeout=timeout, **kw)
    except httpx.TimeoutException:
        raise SpeechError("служба речи не ответила вовремя") from None
    except httpx.HTTPError as e:
        raise SpeechError(f"служба речи недоступна: {type(e).__name__}") from None
    except upstream.UpstreamRefused as e:
        raise SpeechError(upstream.refused_words(e, conn)) from None
    if r.status_code == 503:
        raise Busy(upstream.message(r) or "карта занята")
    if r.status_code != 200:
        raise (BadRequest if r.status_code == 400 else SpeechError)(upstream.gateway_error(r, conn))
    return r


def _segments(body: dict) -> list[Segment]:
    return [Segment(*s) for s in core.speech_segments(body)]


def segments_from_labeled(text: str) -> list[Segment]:
    return [Segment(*s) for s in core.labeled_segments(text)]


def segments_from_srt(text: str) -> list[Segment]:
    return [Segment(*s) for s in core.srt_segments(text)]


def _text(r: httpx.Response) -> str:
    text = upstream.json_body(r).get("text")
    return text.strip() if isinstance(text, str) else ""


async def read_recording(audio: Path) -> bytes:
    """Дочитать временную запись перед её уборкой даже при отмене задания."""
    reading = asyncio.create_task(asyncio.to_thread(audio.read_bytes))
    try:
        return await asyncio.shield(reading)
    finally:
        # Отмена ожидания не закрывает файл в потоке. Уборка MP3 должна дождаться close,
        # иначе Windows откажет в unlink; повторная отмена тоже не обрывает ожидание.
        while not reading.done():
            try:
                await asyncio.shield(reading)
            except asyncio.CancelledError:
                pass


def separates_speakers(conn, model: str) -> bool:
    return core.diarizes(conn.kind, conn.s06, model, model_options.get(conn, "transcribe", model))


async def _recognize(conn, model, data, mime, name, language, *, dictation):
    option = model_options.get(conn, "dictation" if dictation else "transcribe", model)
    try:
        path, fields, retry = core.asr_plan(conn.kind, conn.s06, model, option, language, dictation, ASR_QUERY)
    except ValueError as exc:
        raise SpeechError(str(exc)) from None
    url = f"{conn.base_url}{path}"
    audio = (name, data, mime)
    if path == "/speech/asr":
        r = await _post(conn, f"{url}?{urlencode(fields)}", ASR_TIMEOUT_SEC, files={"audio_file": audio})
        return _segments(upstream.json_body(r))
    timeout = {"/speech/lite/transcriptions": LITE_TIMEOUT_SEC,
               "/audio/transcriptions": EXTERNAL_TIMEOUT_SEC}.get(path, ASR_TIMEOUT_SEC)
    try:
        r = await _post(conn, url, timeout, data=fields, files={"file": audio})
    except BadRequest:
        # Некоторые совместимые модели не принимают verbose_json.
        if retry is None:
            raise
        r = await _post(conn, url, timeout, data=retry, files={"file": audio})
    if dictation:
        return _text(r)
    return _segments({"text": _text(r)} if path == "/speech/lite/transcriptions" else upstream.json_body(r))


async def transcribe(conn, model: str, audio: Path, mime: str, language: "str | None" = None) -> list[Segment]:
    """Расшифровка сжатой записи (audio.compress) — сегменты по порядку; `language` — из LANGUAGES, None — «Авто»."""
    data = await read_recording(audio)
    return await _recognize(conn, model, data, mime, "audio.mp3", language, dictation=False)


async def dictate(conn, model: str, data: bytes, mime: str, name: str, language: "str | None" = None) -> str:
    """Голосовой ввод: запись как есть (m4a iPhone, webm Chrome) — текст; `language` — как у `transcribe`."""
    return await _recognize(conn, model, data, mime, name, language, dictation=True)


def preset_voices(conn, model: str) -> dict[str, str]:
    return model_options.get(conn, "speech", model).get("voices", {}) if conn.kind == "openai" and not conn.s06 else {}


async def say(conn, model: str, text: str, voice, language: "str | None" = None) -> tuple[bytes, str]:
    """Одна фраза: srvllm — `voice` = (WAV образца, его текст), ответ WAV; совместимый API — имя голоса.
    Silero возвращает WAV, остальные совместимые сервисы — MP3. Язык передаётся только шлюзу."""
    option = model_options.get(conn, "speech", model)
    sample = conn.kind == "srvllm"
    try:
        route, fields, mime = core.tts_plan(sample, model, option, text, voice, TTS_LANGUAGES.get(language, TTS_LANGUAGE))
    except ValueError as exc:
        raise SpeechError(str(exc)) from None
    url = f"{conn.base_url}{route}"
    if sample:
        r = await _post(conn, url, TTS_TIMEOUT_SEC, data=fields,
                        files={"ref_audio": ("voice.wav", voice[0], "audio/wav")})
    else:
        r = await _post(conn, url, EXTERNAL_TIMEOUT_SEC, json=fields)
    if not r.content or r.headers.get("content-type", "").startswith("application/json"):
        raise SpeechError("служба озвучки не вернула звук")
    return r.content, mime


async def free_card(conn) -> None:
    """Release моделей картинок и gemma-abl перед речью srvllm; итог не важен (занятую дождётся шлюз)."""
    if conn.kind != "srvllm" or not await images.free_models(conn):
        return
    for model, option in model_options.for_section(conn, "photo").items():
        if option.get("format") == "description":
            try:
                await images.release_description(conn, model)
            except (httpx.HTTPError, upstream.UpstreamRefused):
                continue


def turns(segments: list[Segment]) -> tuple[list[Segment], list[dict]]:
    """`SPEAKER_xx` → «Собеседник N» по первому появлению; соседние реплики одного собеседника —
    одна. Без собеседников сегменты остаются как есть. Второе — сегменты до склейки
    `{start, end, speaker, text, turn}` (`turn` — номер реплики): по ним SRT."""
    rows, raw = core.speech_turns([(s.start, s.end, s.speaker, s.text) for s in segments])
    return [Segment(*s) for s in rows], raw


def speakers(segments: list[Segment]) -> list[Segment]:
    """Реплики по собеседникам (turns без сегментов до склейки)."""
    return turns(segments)[0]
