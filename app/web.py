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


tools_for = core.web_enabled_tools
specs = core.web_tool_specs
has_exa_key = core.web_has_exa_key
exa_key = core.web_exa_key
_exa_error = core.web_exa_error


async def search(key: str, query: str) -> dict:
    return await execute(core.web_exa_query(key, query, False))


async def page(key: str, url: str) -> dict:
    return await execute(core.web_exa_query(key, url, True))


# Дочерний процесс получает только разрешённые переменные и каталоги кэша.
_env = core.web_ytdlp_environment


async def _run(argv: list[str], timeout: float) -> "tuple[int, bytes, bytes]":
    return await execute(core.web_download_process(argv, timeout))


RUN: Callable[[list[str], float], Awaitable[tuple[int, bytes, bytes]]] = _run    # тесты подменяют


youtube_id = core.web_youtube_id
pick_track = core.web_pick_track
vtt_text = core.web_vtt_text
_yt_words = core.web_ytdlp_error


async def _yt(argv: list[str]) -> "tuple[int, bytes, bytes]":
    return await execute(core.web_run_video(argv, ytdlp_versions.active, RUN, YTDLP_TIMEOUT_SEC))


async def playlist(url):
    return await execute(core.web_playlist(url))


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


asked = core.web_requested_args
label = core.web_requested_label
for_model = core.web_step_text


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


links = core.web_text_links
found_links = core.web_result_links
ddgs_search = core.web_ddgs_search


async def _public_page(url: str) -> dict:
    return await execute(core.web_public_result(url, PAGE_MAX, PAGE_CUT, ToolError))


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
    return await execute(core.web_invoke_tool(name, arguments, kinds, known,
                                              (key, primary_search, web_on), page_cache))
