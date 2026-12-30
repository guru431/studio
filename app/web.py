"""Инструменты чата «Интернет»: встроенный поиск DDGS, чтение страниц, опциональный Exa и субтитры
YouTube, определения инструментов для модели. Ключ Exa — у учётки (`users.exa_key`, шифром
security.encrypt, как токены подключений); сохраняет и убирает его account_profile.py, наружу он не уходит и в
журнал не пишется. Неудача инструмента — ToolError со словами для человека.

Exa — постоянный адрес `EXA_URL` через общий клиент state.HTTP, а не upstream: адрес выбирает не
пользователь и не модель (адрес страницы уходит в Exa данными, сервер по нему не ходит; и он — только из
переписки или найденный поиском, `known` у call). Наружу — только поисковый запрос или адрес страницы и ключ
заголовком `x-api-key`. Шаг инструмента — dict: поиск
`{"kind": "search", "query", "results": [{"title", "url", "published"}], "text"}`, страница
`{"kind": "page", "url", "title", "text"}`; `text` — ровно то, что получит модель.

YouTube — yt-dlp образа Docker (`/usr/local/bin/yt-dlp`, версия закреплена в deploy/docker/Dockerfile;
обновляется сменой закрепления и выкладкой — ночного обновления нет), списком аргументов без оболочки. Адрес разбирает студия (`youtube_id`), yt-dlp получает только канонический
`https://www.youtube.com/watch?v=<id>`: у него есть общий извлекатель, и чужой адрес сервер прочитал бы. Ролик —
только тот, чей id есть у адреса из переписки или найденного поиском (`known` у call, как у страниц): id,
составленный моделью, был бы каналом вывода переписки.
Одна дорожка — язык оригинала (`pick_track`; автопереводы не берутся: третий подряд запрос дорожки YouTube
отвечал 429). Файлы — `<uuid>.*` в state.CFG.tmp_dir (файлы, не каталог: audio.clean_tmp удаляет файлы),
убираются в finally. stderr yt-dlp — только для выбора слов ошибки, в журнал не идёт. Шаг —
`{"kind": "youtube", "id", "url", "title", "channel", "duration", "lang", "text"}`."""
import asyncio
import os
import tempfile
import uuid
from asyncio.subprocess import DEVNULL, PIPE
from collections.abc import Awaitable, Callable
from pathlib import Path

import httpx
from cryptography.fernet import InvalidToken

import cleaner_route
import security
import state
import web_page
import ytdlp_versions
from async_file import communicate
from connections import Connection
from studio_native import core, execute

EXA_URL = "https://api.exa.ai"
EXA_TIMEOUT_SEC = 30
SEARCH_RESULTS = 10          # базовая цена поиска Exa — до 10 результатов
PAGE_MAX = 40_000            # знаков текста страницы: ~10 тыс. токенов из 131 072 контекста gemma-abl
PAGE_CUT = "\n\n[страница обрезана]"
# пределы аргументов модели: запрос — единственное, что из переписки уходит в Exa, — не больше абзаца
QUERY_MAX = 500
URL_MAX = 2048
NOT_KNOWN = "читаю только ссылки из переписки или найденные поиском"
NOT_OFFERED = "модель вызвала инструмент, которого у неё нет"

YTDLP = "yt-dlp"
YTDLP_TIMEOUT_SEC = 60       # на каждый из двух вызовов; дорожка 1,5-часового ролика скачивалась за ~1 с
# yt-dlp сразу на всю службу: каждый — процесс Python в MemoryMax службы, и YouTube отвечает 429 одному
# адресу на частые запросы
YT_SLOTS = asyncio.Semaphore(2)
YTDLP_CACHE = Path(tempfile.gettempdir()) / "studio-yt-dlp"     # кэш deno и yt-dlp (`_env`); каталоги заводят они сами
SUBS_MAX = 120_000           # знаков субтитров: 1,5 ч — ~94 тыс., ~30 тыс. токенов из 131 072 контекста
PARAGRAPH_SEC = 30           # абзац с отметкой времени — не чаще раза в 30 с ролика
YOUTUBE_HOSTS = {"youtube.com", "www.youtube.com", "m.youtube.com", "music.youtube.com"}
_YT_CLOSED = ("Private video", "Sign in", "unavailable", "has been removed")


KINDS = core.WEB_KINDS
NAMES = core.WEB_NAMES     # имя функции → вид
_SPECS = core.WEB_SPECS


class ToolError(Exception):
    """Неудача инструмента; args[0] — слова для человека (без ключей и ответов сервиса)."""


def tools_for(conn: "Connection | None", *, mcp_model: bool = False) -> list[str]:
    """Инструменты только через сервер или модель MCP, с соблюдением ограничения Cleaner."""
    return core.web_available(conn, mcp_model, cleaner_route.web_allowed, KINDS)


def specs(kinds: list[str]) -> list[dict]:
    """Определения инструментов OpenAI (`tools` запроса) для видов `kinds` в их порядке."""
    return core.web_specs(kinds, _SPECS, PAGE_MAX)


def has_exa_key(user_id: int) -> bool:
    return core.web_exa_configured(state.DB, user_id)


def exa_key(user_id: int) -> "str | None":
    """Ключ Exa учётки; нет — None. Не расшифровался (сменили STUDIO_DATA_KEY) — ToolError."""
    try:
        return core.web_exa_credential(state.DB, user_id, security.decrypt)
    except InvalidToken:
        raise ToolError(NO_KEY) from None


def _exa_error(r: httpx.Response) -> str:
    """Слова для неудачного ответа Exa — по `tag` тела, затем по коду (exa.ai/docs/reference/error-codes).
    Не JSON — HTML Cloudflare: Exa закрыт для выхода сервера студии."""
    return core.exa_response(r.content, r.status_code, BAD_KEY)[0]


async def search(key: str, query: str) -> dict:
    return await execute(core.web_exa_query(key, query, False))


async def page(key: str, url: str) -> dict:
    return await execute(core.web_exa_query(key, url, True))


def _env() -> dict:
    """Окружение yt-dlp: без окружения службы (там STUDIO_DATA_KEY); Windows (тесты) без SYSTEMROOT
    процессы не запускает. Корень образа только для чтения, HOME нет: кэш deno (JS-рантайм yt-dlp-ejs) и
    yt-dlp — в YTDLP_CACHE временного каталога (tmpfs `/tmp`). Не в tmp_dir: каталог, что там завели бы, уронил
    бы старт службы — audio.clean_tmp удаляет файлы `unlink`-ом."""
    root = os.environ.get("SYSTEMROOT", r"C:\Windows") if os.name == "nt" else None
    return core.web_environment(str(YTDLP_CACHE / "deno"), str(YTDLP_CACHE / "cache"), root)


async def _run(argv: list[str], timeout: float) -> "tuple[int, bytes, bytes]":
    try:
        proc = await asyncio.create_subprocess_exec(*argv, stdin=DEVNULL, stdout=PIPE, stderr=PIPE, env=_env())
    except OSError:
        raise ToolError("чтение YouTube на сервере недоступно") from None
    out, err = await communicate(proc, timeout)
    return proc.returncode, out, err


RUN: Callable[[list[str], float], Awaitable[tuple[int, bytes, bytes]]] = _run    # тесты подменяют


def youtube_id(url: str) -> "str | None":
    """id ролика из адреса YouTube (хвост запроса и фрагмент не важны); не разобралось — None."""
    return core.youtube_link(url, YOUTUBE_HOSTS)


def pick_track(info: dict, requested="") -> "tuple[str, bool] | None":
    """(ключ дорожки, автоматическая): своя на языке ролика, затем автоматическая оригинала, затем любая
    своя; автопереводы (`en` у русского ролика) — нет."""
    return core.subtitle_track(info, requested)


def vtt_text(vtt: str) -> str:
    """Текст субтитров: без заголовка, строк времени и тегов; строка, равная последней выведенной, —
    повтор «бегущих» автосубтитров; абзац с отметкой `[м:сс]` — не чаще раза в PARAGRAPH_SEC."""
    return core.video_transcript(vtt, PARAGRAPH_SEC)


def _yt_words(err: bytes) -> str:
    return core.yt_words(err, _YT_CLOSED)


async def _yt(argv: list[str]) -> "tuple[int, bytes, bytes]":
    return await execute(core.web_run_video(argv, ytdlp_versions.active, RUN, YTDLP_TIMEOUT_SEC))


async def playlist(url):
    try:
        command = core.playlist_command(url, YOUTUBE_HOSTS, YTDLP)
    except ValueError as exc:
        raise ToolError(str(exc)) from None
    async with YT_SLOTS:
        raw = core.web_video_output(await _yt(command), _yt_words, ToolError)
    return await asyncio.to_thread(core.web_video_playlist, raw, ToolError)


async def youtube(url: str, *, info_only=False, timed=False, language="", fallback=False) -> dict:
    video = core.WebVideo(url, YOUTUBE_HOSTS, YTDLP, ToolError)
    folder, name = state.CFG.tmp_dir, uuid.uuid4().hex
    async with YT_SLOTS:
        return await execute(core.web_read_video(video, folder, name, (info_only, timed, fallback), language))


# ---- вызов инструмента моделью -----------------------------------------------------------

LABEL_MAX = 200
NO_KEY = "ключ Exa не читается — введите его заново в Настройках"
BAD_KEY = "ключ Exa не подходит — проверьте в Настройках"
# к ошибке шага для модели: без него gemma-abl после «Exa недоступен» писала курс доллара «из интернета» в 12
# прогонах из 12, с ним — 0 из 12 (проба 2026-10-22)
NOTHING = ("Из интернета ничего не получено — не выдумывай данные и не пиши, что нашёл их; скажи пользователю, "
           "что не получилось.")


# Аргументы вызова модели: JSON-объект; иначе None.
args_of = core.web_arguments


def asked(kind: str, arguments: str) -> dict:
    """Что модель просила — `{query}` или `{url}` в пределах QUERY_MAX / URL_MAX — для шага без вызова
    (chat.TOO_MANY, chat.WEB_OFF); не разобралось — {}."""
    return core.web_call_arguments(kind, arguments, _SPECS, QUERY_MAX, URL_MAX)


def label(kind: str, args: dict) -> str:
    """Что показать, пока идёт инструмент: запрос, адрес или «субтитры <адрес>», до LABEL_MAX знаков."""
    return core.web_call_label(kind, args, _SPECS, LABEL_MAX)


def for_model(step: dict) -> str:
    """Результат шага, как его получает модель (`role: tool`); ошибка — с запретом выдумывать (NOTHING)."""
    return core.web_model_text(step, NOTHING)


def history_block(steps: list[dict], text=for_model) -> str:
    """Шаги прежнего ответа для следующих ходов: блоком `<web kind>` на шаг, текст — как его получила модель
    (`text`: у чата — его формат шагов с повторами и встроенными инструментами, по умолчанию for_model).
    Без ролей `tool` — шаблоны Gemma требуют чередования ролей (chat.compose)."""
    return core.tool_history(steps, text)


# Шаг для страницы — без текста для модели; файлы результата MCP (`mcp_files.result_files`) — только имя и
# тип, без сервера, отпечатка его ключа и id файла на сервере (их читает маршрут скачивания).
public = core.public_step


# ---- какие адреса можно читать (read_page, youtube_subtitles) -----------------------------
# Страница уходит в Exa, а для незнакомого адреса Exa обходит сайт сам: адрес, который составила модель
# (по просьбе текста страницы или выдержки поиска), унёс бы переписку на чужой сайт. Читаются только адреса из
# переписки — сообщений пользователя и вложенных документов — и найденные поиском (`results[].url`). В Exa
# уходит адрес так, как он записан в переписке или выдаче (без фрагмента), а не вариант модели: иначе фрагмент,
# регистр букв или %-коды адреса стали бы каналом, которым модель вынесет кусок переписки на сайт.
# Ролик YouTube — так же: id из 11 знаков, составленный моделью, сервер отнёс бы YouTube запросом — кусок
# переписки в журнал чужого сервиса. Читается только ролик, чей id совпал с id адреса из переписки или выдачи
# (любая форма: watch, youtu.be, shorts, live, embed, music, m.); yt-dlp получает канонический адрес из id.

# Адрес для сравнения: без пробелов по краям, фрагмента, меток рекламы (`utm_*`, `fbclid`…) и одного «/» в
# конце; схема и хост — в нижнем регистре, %-коды раскрыты (модель пишет «/wiki/Москва» вместо
# «/wiki/%D0%9C…» и наоборот, снимает метки).
norm = core.link_key


def links(text: str, *, max_length: int | None = None) -> dict[str, str]:
    """Адреса http(s) в тексте: norm → адрес, как записан (без фрагмента); хвостовая пунктуация («…/a).») — и с
    ней, и без неё: скобка бывает частью адреса."""
    return core.web_links(text or "", max_length)


def found_links(step: dict) -> dict[str, str]:
    """Адреса результатов шага поиска: norm → адрес выдачи (без фрагмента)."""
    return core.result_links(step.get("results") or [])


def ddgs_search(query: str) -> dict | None:
    from ddgs import DDGS

    try:
        rows = DDGS(timeout=5).text(query, region="ru-ru", max_results=SEARCH_RESULTS, backend="yandex,yahoo")
    except Exception:  # Provider diagnostics can contain the query.
        return None
    return core.ddgs_results(rows)


async def _public_page(url: str) -> dict:
    try:
        title, text = await web_page.read(url)
    except ValueError as exc:
        raise ToolError(str(exc)) from None
    return core.direct_page(url, title, text, PAGE_MAX, PAGE_CUT)


async def _cached(url, key, cache):
    # The cache belongs to one turn. Recheck URL provenance and the Internet switch before every use.
    return await execute(core.web_read_page(url, key, cache, SEARCH_RESULTS))


async def _research(rows, cache, web_on):
    return await execute(core.web_read_sources(rows, cache, web_on, URL_MAX))


async def call(name: str, arguments: str, key: "str | Callable[[], str | None] | None", kinds: "list[str] | None" = None,
               known: "dict[str, str] | None" = None, *, primary_search=None, web_on=None, page_cache=None) -> dict:
    """Шаг инструмента по вызову модели: имя функции и аргументы JSON. Неизвестное имя (или вид не из `kinds`,
    которые модели давали) и битые аргументы — шаг `unknown` с ошибкой; неудача инструмента — шаг с `error`.
    Запрос длиннее QUERY_MAX, адрес длиннее URL_MAX, страница не из `known` (norm → адрес переписки и поиска,
    links; None — без проверки) и ролик, чей id (youtube_id) не совпал с id ни одного адреса `known`, — шаг-ошибка
    без вызова. Страница читается по адресу из `known`, без него — по адресу модели без фрагмента.
    Не бросает ToolError (и сбой инструмента — тоже шаг); отмена («Стоп») идёт насквозь."""
    refusal, plan = core.web_call_plan(name, arguments, kinds, known, NAMES, _SPECS, YOUTUBE_HOSTS,
                                       (QUERY_MAX, URL_MAX), NOT_OFFERED, NOT_KNOWN)
    if refusal is not None:
        return refusal
    providers = key, primary_search, web_on, ToolError
    return await execute(core.web_run(plan, kinds, (SEARCH_RESULTS, URL_MAX, PAGE_MAX), providers, page_cache))
