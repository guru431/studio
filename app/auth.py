"""Вход по логину и паролю, сессии на сервере, пауза после неудач, защита от CSRF
(спека 2026-10-19-studio-pwa, раздел 7.2).

- Сессия — cookie `__Host-studio_sid` со случайным токеном (HttpOnly, Secure, SameSite=Lax,
  30 дней). Префикс `__Host-`: браузер примет её только с Secure, Path=/ и без Domain — соседний
  хост `*.example.com` не подсунет свою cookie на весь домен.
  В базе лежит только sha256 токена: копия базы входа не даёт. Срок скользит — запрос позже суток
  после прошлого продления отодвигает его, а ответ API ставит cookie заново. Отключённая учётка
  и истёкший срок стирают сессию: включение учётки старую сессию не оживляет.
- CSRF: каждый не-GET запрос `/api/*` несёт заголовок `x-studio-csrf` с токеном сессии (страница
  берёт его из `GET /api/me`); вход и выход сверяют Origin, если он есть, с адресом этой установки.
- Пауза: 5 неудач за 15 минут на пару «логин + адрес» или на адрес целиком — 15 минут отказа
  и с верным паролем. Адрес петли из дома (CFG.hairpin_ip) считается только парой. Логин
  целиком не запирается: после пятой неудачи за 15 минут со всех адресов ответ на неверный
  пароль ждёт 2, 4, 8 … 30 с. Адрес — последний элемент X-Forwarded-For: путь к службе один,
  Apache (unix-сокет), начало заголовка мог прислать сам клиент.
- Хеш считается в потоке: вход и подтверждение паролем после него сверяют учётку заново
  (still_valid) — сброс пароля, отключение или удаление посреди проверки старым паролем не обойти.
- Блокировка приложения: включена у учётки и истёк таймер активности (screenlock.py, lock_policy.py).
  На всех устройствах 423 `screen_locked` на защищённые разделы; для всего приложения — всё /api/*,
  кроме SCREEN_LOCK_PATHS. Не путать с паузой входа
  (LOCK_SEC, locked, 429 `locked`).
- После входа — туда, откуда пришли: страница входа (login.js) шлёт фрагмент адреса полем `next`, сервер берёт
  его только через `login_target` (известный экран, безопасные символы) и отвечает 303 на `/#/…`, иначе — на `/`.
- Журнал — только адрес и итог: логин, пароль, cookie и токены туда не пишутся. Вход, неверный пароль
  известной учётки и выход — ещё и в журнал безопасности учётки (security_log).
- Сессия помнит время входа и активности, вид устройства, браузер, ОС, доступную модель и последний IP
  (session_devices.py; исходный User-Agent не хранится) — для списка сессий (account.py).
- Второй шаг после верного пароля: приложение-аутентификатор (totp.py, `/account/totp`) или, без него, код из письма
  (email_accounts.py, `/account/code`). Вход с нового вида устройства, браузера или адреса — письмо владельцу после ответа
  (`email_accounts.notice_due`).
"""
import asyncio
import hmac
import html
import logging
from dataclasses import dataclass
from pathlib import Path

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from starlette.background import BackgroundTask
from starlette.requests import HTTPConnection

import clock
import lock_policy
import operations
import security
import security_log
import state
import static_assets
from http_json import JSONResponse
from studio_native import core, execute

COOKIE = "__Host-studio_sid"
#: выход, стирание истории и аварийный выход стирают HTTP-кэш браузера (медиа — `private, max-age=86400`).
#: Только "cache": cookies и хранилища ("storage" — и кэш оболочки служебного работника, и сам работник)
#: остаются, offline-оболочка и флаги устройства живы
CLEAR_CACHE = '"cache"'
SESSION_SEC = 30 * 86400
RENEW_SEC = 86400
LOCK_FAILS = 5
LOCK_SEC = 900
#: неверных паролей подтверждения за LOCK_SEC по всем сессиям учётки вместе (на сессию — LOCK_FAILS)
PASSWORD_ACCOUNT_FAILS = 4 * LOCK_FAILS
LOGIN_BODY_MAX = 4096
CSRF_HEADER = "x-studio-csrf"
LOGIN_RE = r"[a-z0-9._-]{2,32}"
DELAY_MAX = 30
STALE_SEC = lock_policy.DEFAULT_TIMEOUT + lock_policy.HEARTBEAT_GRACE
#: запросы самой блокировки: их запертая сессия делает (состояние, отметка, «заперто», отпирание)
SCREEN_LOCK_PATHS = frozenset({"/api/lock", "/api/lock/alive", "/api/lock/now", "/api/lock/challenge",
                               "/api/lock/open", "/api/lock/password", "/api/lock/pin"})
#: Свой вход: логин/пароль для привязки, ключ устройства для обновления, пропуск сессии для установки Linux.
OPEN_API = frozenset({"/api/agent/enroll", "/api/agent/package", "/api/agent/linux-installer", "/api/agent/rotate"})
#: Экраны app.js и прежний адрес корзины — куда вернуться после входа.
PAGE_SECTIONS = ("chat", "photo", "video", "media", "speech", "transcribe", "ocr", "translate", "cleaner", "owui", "code", "search", "settings",
                 "help", "trash", "myfiles", "admin")
#: Поле `next` входа — фрагмент маршрута страницы `#/<экран>[/<id>…][?<параметры>]`: только ASCII-буквы, цифры и
#: `_ - = & .`; ни схемы, ни хоста, ни `//`, `\`, `%` и управляющих символов. Иное — на главную.
NEXT_MAX = 512

STATIC = Path(__file__).resolve().parent / "static"
log = logging.getLogger("studio")


#: версия статики при старте — `?v=` в ссылках страниц (`{{v}}`) и VERSION служебного работника
SNAPSHOT = static_assets.Snapshot(STATIC)
STATIC_VERSION = SNAPSHOT.version
MODULE_IMPORTS = core.json_encode({"imports": {"/static/js/": f"/static/v/{STATIC_VERSION}/js/",
                                       "/static/vendor/": f"/static/v/{STATIC_VERSION}/vendor/"}}, separators=(",", ":"))
MODULE_IMPORTS_HASH = core.import_hash(MODULE_IMPORTS)
MODULE_PRELOADS = html.escape(core.json_encode(static_assets.module_preloads(SNAPSHOT.assets), separators=(",", ":")))
_PAGES = {name: core.snapshot_text(SNAPSHOT.assets, name)
          for name in ('index.html', 'login.html', 'offline.html', 'share.html', 'account.html', 'file.html')}

#: ("pair", логин, адрес), ("ip", адрес) и ("pw", uid, digest сессии) → моменты неудач за последние LOCK_SEC.
router = APIRouter()


@dataclass
class User:
    id: int
    login: str
    name: str
    is_admin: bool
    theme: str
    default_connection_id: int | None
    default_model: str | None


client_ip = core.session_client_ip


# ---- сессии ----------------------------------------------------------------

def _set_cookie(response: Response, value: str) -> None:
    response.set_cookie(COOKIE, value, max_age=SESSION_SEC, path="/", secure=True, httponly=True, samesite="lax")


def clear_file_cookie(response):
    response.delete_cookie("studio_file", path="/f/file", secure=True, httponly=True, samesite="strict")


device_class = core.device_class

#: (значение cookie, csrf). Токены — token_urlsafe, без `=`: Starlette не берёт их в кавычки.
create_session = core.login_create_session

#: (пользователь, csrf, продлена ли сейчас, заперта ли) живой сессии или None. renew=False — для
#: ответов, которые cookie заново не ставят (страницы): продлит следующий запрос /api/* вместе с cookie.
_live = core.login_active_session
session_user = core.login_session_user

#: Удалённые сессии. Вызвать forget_sessions после успешного коммита.
end_sessions = core.login_end_sessions


def forget_sessions(user_id: int, digests: list[str]) -> None:
    """Закрыть потоки и открытый PIN моста, забыть кэши и вызовы passkey."""
    import lifecycle
    lifecycle.forget_sessions(user_id, digests)


end_session = core.login_end_session


def require_admin(request: Request) -> User:
    return core.login_require_admin(request)


async def guard(request: Request, call_next):
    """Все /api/* — только с живой сессией; не-GET — ещё и с заголовком CSRF этой сессии; запертой
    сессии — только запросы блокировки. Порядок: сессия → CSRF → блокировка. OPEN_API — без сессии."""
    return await execute(core.session_guard(request, call_next))


async def _in_session(request, call_next):
    """На время вызова обработчика открываем контекст текущего пользователя."""
    return await execute(core.request_in_session(request, call_next))


def recheck(request: HTTPConnection) -> None:
    """Сессия, роль и блокировка ещё раз — когда тело изменяющего запроса уже прочитано. `guard` смотрит
    только заголовки, а тело идёт потоком (nginx и Apache его не копят): пока клиент тянет тело, учётку могут
    отключить, разжаловать, запереть или закрыть её сессии. Зависимость всего приложения (`main.app`) —
    тела, которые разбирает FastAPI, читаются до зависимостей; чтение тела потоком (`small_body`,
    `forms.read_body`, `documents`, запись расшифровки) зовёт её само. Свежая учётка — в `request.state.user`:
    `require_admin` видит роль из базы. Без сессии `guard` (открытые входы, WebSocket) и для GET — ничего."""
    core.session_check_body(request)


async def recheck_after_body(request: HTTPConnection) -> None:
    """`recheck` зависимостью приложения — на цикле событий: синхронную FastAPI увёл бы в поток к общей базе."""
    recheck(request)


# ---- пауза после неудач ----------------------------------------------------

_keys = core.login_rate_keys
locked = core.login_rate_locked
locked_key = core.login_key_locked


def _bucket(key):
    return security.digest(core.json_encode(key, separators=(",", ":")))


validate_new_password = core.login_password_policy

#: Учётка жива, включена и её хеш — тот, что проверяли: пока scrypt считался в потоке, пароль
#: могли сбросить (панель, смена с другого устройства), учётку — отключить или удалить.
still_valid = core.login_password_valid
_password_fails = core.login_password_failures


async def confirm_password(uid: int, password: str, what: str, message: str = "пароль неверен", *,
                           digest: str) -> str:
    """Пароль учётки для действия из сессии (смена пароля, отпирание, ключ, выключение блокировки,
    аварийный выход): укравший сессию не переберёт его — пауза по ключу ("pw", uid, digest сессии), общая для
    всех этих действий, и по всем сессиям учётки вместе после PASSWORD_ACCOUNT_FAILS. Чужая сессия своими
    ошибками запирает только себя: владелец со своего устройства делает аварийный выход и меняет пароль.
    Возвращает проверенный хеш: действие, которое ждёт ещё раз (смена пароля), сверяет его снова. Пустое поле —
    422 до счёта: забытый пароль не тратит попытку (пять пустых нажатий заперли бы и отпирание паролем)."""
    return await execute(core.login_confirm(state.DB, uid, password, (digest, what), message))


async def _verify_password(row, password: str) -> bool:
    return await execute(core.login_verify_identity(row, password))


_login_fails = core.login_pair_failures


# ---- страницы --------------------------------------------------------------

page = core.login_render_page

#: Внутренний путь после входа: продолжение для Cleaner, проверенный фрагмент раздела или главная.
login_target = core.login_destination

#: `login` — набранное в поле логина: после отказа его не набирать заново (пароль — заново).
_login_page = core.login_page_response

#: В профиле с несколькими адресами Apache передаёт исходный Host вместе с портом.
request_origin = core.login_origin
foreign_origin = core.login_foreign_origin


async def small_body(request: Request, limit: int) -> bytes | None:
    """Тело не длиннее `limit` или None. Читается потоком: вход открыт без сессии, и ни
    Content-Length, ни chunked не заставят держать в памяти больше предела."""
    return await execute(core.login_small_body(request, limit))


@router.api_route("/login", methods=["GET", "HEAD"])
async def login_page(request: Request):
    return core.login_initial_page(request)


@router.post("/login")
async def login(request: Request):
    return await execute(core.session_login_request(request))


#: Логин и почта делят один счёт неверных паролей.
identity_name = core.login_lookup_name

#: Сессия и 303 на `login_target`. `as_json` — ответ `{"next": адрес}` для входа через fetch: `Response.url`
#: после перенаправления по стандарту Fetch приходит без фрагмента, и страница потеряла бы `#/…`.
finish_login = core.login_finish_request


async def check_password(name: str, password: str, ip: str, source: str = "login") -> int | None:
    """id учётки, если логин (уже `strip().lower()`) и пароль верны, иначе None — после растущей задержки.
    Общая для входа и привязки моста (agents.py): неудачи и пауза у них одни. Паузу (`locked`) вызывающий
    проверил сам. Верный ответ возвращается без await после сверки учётки: вызывающий заводит сессию
    или ключ на проверенную учётку. Неверный пароль известной включённой учётки — в её журнал безопасности
    (`login_fail`, подробность — `source`: login | bridge)."""
    return await execute(core.login_check(state.DB, name, password, ip, source, _keys(name, ip)))


@router.post("/logout")
async def logout(request: Request):
    return core.login_exit_request(request)
