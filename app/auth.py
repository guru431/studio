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
  его только по `NEXT_RE` (известный экран, безопасные символы) и отвечает 303 на `/#/…`, иначе — на `/`.
- Журнал — только адрес и итог: логин, пароль, cookie и токены туда не пишутся. Вход, неверный пароль
  известной учётки и выход — ещё и в журнал безопасности учётки (security_log).
- Сессия помнит время входа и активности, вид устройства, браузер, ОС, доступную модель и последний IP
  (session_devices.py; исходный User-Agent не хранится) — для списка сессий (account.py).
- Второй шаг после верного пароля: приложение-аутентификатор (totp.py, `/account/totp`) или, без него, код из письма
  (email_accounts.py, `/account/code`). Вход с нового вида устройства, браузера или адреса — письмо владельцу после ответа
  (`email_accounts.notice_due`).
"""
import asyncio
import base64
import hashlib
import hmac
import html
import logging
import json
import re
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import parse_qs

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from starlette.background import BackgroundTask
from starlette.requests import HTTPConnection

import clock
import ldap_auth
import lock_policy
import operations
import security
import security_log
import session_devices
import state
import static_assets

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
NEXT_RE = re.compile(r"#/(?:" + "|".join(PAGE_SECTIONS) + r")"
                     r"(?:/[A-Za-z0-9_-]{1,64}){0,4}(?:\?[A-Za-z0-9_=&.-]{1,256})?")
NEXT_MAX = 512

STATIC = Path(__file__).resolve().parent / "static"
log = logging.getLogger("studio")


def _static_version(root: Path) -> str:
    """Первые 12 hex sha256 всех файлов каталога (путь и содержимое): новая выкладка — новые ссылки."""
    digest = hashlib.sha256()
    for p in sorted(root.rglob("*")):
        if p.is_file():
            digest.update(p.relative_to(root).as_posix().encode() + b"\0" + p.read_bytes())
    return digest.hexdigest()[:12]


#: версия статики при старте — `?v=` в ссылках страниц (`{{v}}`) и VERSION служебного работника
STATIC_VERSION = _static_version(STATIC)
MODULE_IMPORTS = json.dumps({"imports": {"/static/js/": f"/static/v/{STATIC_VERSION}/js/",
                                       "/static/vendor/": f"/static/v/{STATIC_VERSION}/vendor/"}}, separators=(",", ":"))
MODULE_IMPORTS_HASH = base64.b64encode(hashlib.sha256(MODULE_IMPORTS.encode()).digest()).decode("ascii")
MODULE_PRELOADS = html.escape(json.dumps(static_assets.module_preloads(STATIC), separators=(",", ":")))
_PAGES = {name: (STATIC / name).read_text(encoding='utf-8')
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


def client_ip(request: Request) -> str:
    """Последний элемент X-Forwarded-For — его дописал Apache; начало мог прислать сам клиент."""
    values = request.headers.getlist("x-forwarded-for")
    forwarded = values[-1].rsplit(",", 1)[-1].strip() if values else ""
    return forwarded or (request.client.host if request.client else "?")


# ---- сессии ----------------------------------------------------------------

def _set_cookie(response: Response, value: str) -> None:
    response.set_cookie(COOKIE, value, max_age=SESSION_SEC, path="/", secure=True, httponly=True, samesite="lax")


def clear_file_cookie(response):
    response.delete_cookie("studio_file", path="/f/file", secure=True, httponly=True, samesite="strict")


#: User-Agent телефона и планшета — только для грубого вида устройства в списке сессий; сама строка не хранится
MOBILE_UA = re.compile(r"Mobi|Android|iPhone|iPad|iPod", re.IGNORECASE)


def device_class(user_agent: str | None) -> str | None:
    """'phone' | 'computer' по User-Agent входа; пусто — None. Грубо: «версия для ПК» на телефоне — компьютер."""
    if not user_agent:
        return None
    return "phone" if MOBILE_UA.search(user_agent) else "computer"


def create_session(user_id: int, device: str | None = None) -> tuple[str, str]:
    """(значение cookie, csrf). Токены — token_urlsafe, без `=`: Starlette не берёт их в кавычки."""
    now = clock.NOW()
    value, csrf = security.new_token(), security.new_token()
    state.DB.execute("DELETE FROM sessions WHERE expires <= ?", (now,))      # заодно забыть истёкшие
    # seen = now: только что вошедший паролем не заперт
    state.DB.execute("INSERT INTO sessions(digest, user_id, csrf, expires, renewed, seen, created, device, active)"
                     " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                     (security.digest(value), user_id, csrf, now + SESSION_SEC, now, now, now, device, now))
    mark_activity(user_id, now)
    return value, csrf


def mark_activity(user_id: int, now: float) -> None:
    state.DB.execute("UPDATE users SET last_activity = ? WHERE id = ?"
                     " AND (last_activity IS NULL OR last_activity < ?)", (now, user_id, now))


def screen_locked(enabled: int, mobile: int, seen: float | None, now: float,
                  timeout: int = lock_policy.DEFAULT_TIMEOUT) -> bool:
    """Таймер приложения действует на всех устройствах; lock_policy.HEARTBEAT_GRACE — допуск доставки отметки."""
    return bool(enabled) and (seen is None or now - seen > timeout + lock_policy.HEARTBEAT_GRACE)


def _live(value: str | None, renew: bool = True) -> tuple[User, str, bool, bool] | None:
    """(пользователь, csrf, продлена ли сейчас, заперта ли) живой сессии или None. renew=False — для
    ответов, которые cookie заново не ставят (страницы): продлит следующий запрос /api/* вместе с cookie."""
    if not value:
        return None
    key = security.digest(value)
    row = state.DB.execute(
        "SELECT u.id, u.login, u.name, u.is_admin, u.theme, u.default_connection_id, u.default_model,"
        " u.disabled, u.screen_lock, u.screen_lock_timeout, s.csrf, s.expires, s.renewed, s.mobile, s.seen"
        " FROM sessions s JOIN users u ON u.id = s.user_id"
        " WHERE s.digest = ?", (key,)).fetchone()
    if row is None:
        return None
    now = clock.NOW()
    if row["disabled"] or row["expires"] <= now:
        state.DB.execute("DELETE FROM sessions WHERE digest = ?", (key,))
        return None
    renewed = renew and now - row["renewed"] > RENEW_SEC
    if renewed:
        state.DB.execute("UPDATE sessions SET expires = ?, renewed = ? WHERE digest = ?",
                         (now + SESSION_SEC, now, key))
    user = User(id=row["id"], login=row["login"], name=row["name"], is_admin=bool(row["is_admin"]),
                theme=row["theme"], default_connection_id=row["default_connection_id"],
                default_model=row["default_model"])
    return user, row["csrf"], renewed, screen_locked(row["screen_lock"], row["mobile"], row["seen"], now,
                                                  row["screen_lock_timeout"])


def session_user(value: str | None, renew: bool = True) -> tuple[User, str] | None:
    live = _live(value, renew)
    return live[:2] if live else None


def end_sessions(user_id: int, keep_digest: str | None = None) -> list[str]:
    """Удалённые сессии. Вызвать forget_sessions после успешного коммита."""
    if keep_digest is None:
        rows = state.DB.execute("DELETE FROM sessions WHERE user_id = ? RETURNING digest", (user_id,))
    else:
        rows = state.DB.execute("DELETE FROM sessions WHERE user_id = ? AND digest != ? RETURNING digest",
                                (user_id, keep_digest))
    return [row["digest"] for row in rows]


def forget_sessions(user_id: int, digests: list[str]) -> None:
    """Закрыть потоки и открытый PIN моста, забыть кэши и вызовы passkey."""
    import lifecycle
    lifecycle.forget_sessions(user_id, digests)


def end_session(digest: str) -> int | None:
    rows = state.DB.execute("DELETE FROM sessions WHERE digest = ? RETURNING user_id", (digest,)).fetchall()
    if not rows:
        return None
    user_id = rows[0]["user_id"]
    forget_sessions(user_id, [digest])
    return user_id


def require_admin(request: Request) -> User:
    user = getattr(request.state, "user", None)
    if user is None or not user.is_admin:
        raise HTTPException(403, {"code": "admin", "message": "только для администратора"})
    request.state.admin_required = True
    return user


async def guard(request: Request, call_next):
    """Все /api/* — только с живой сессией; не-GET — ещё и с заголовком CSRF этой сессии; запертой
    сессии — только запросы блокировки. Порядок: сессия → CSRF → блокировка. OPEN_API — без сессии."""
    path = request.url.path
    if path != "/api" and not path.startswith("/api/"):
        return await call_next(request)
    if path in OPEN_API:
        return await call_next(request)
    live = _live(request.cookies.get(COOKIE))
    if live is None:
        return JSONResponse({"detail": {"code": "login", "message": "нужен вход"}}, status_code=401)
    user, csrf, renewed, screen = live
    if request.method != "GET":
        sent = request.headers.get(CSRF_HEADER, "")
        # байты: compare_digest со строкой не-ASCII падает TypeError
        if not hmac.compare_digest(sent.encode("utf-8"), csrf.encode("utf-8")):
            return JSONResponse({"detail": {"code": "csrf", "message": "обновите страницу"}}, status_code=403)
    digest = security.digest(request.cookies[COOKIE])
    import email_accounts
    if not email_accounts.has_email(user.id) and path not in email_accounts.EMAIL_PATHS and path not in SCREEN_LOCK_PATHS:
        return JSONResponse({"detail": {"code": "email_required", "message": "Подтвердите почту учётной записи"}},
                            status_code=428, headers={"Cache-Control": "no-store"})
    if screen and path not in SCREEN_LOCK_PATHS and lock_policy.blocks(request, user.id, digest):
        response = JSONResponse({"detail": {"code": "screen_locked", "message": "студия заперта"}}, status_code=423,
                                headers={"Cache-Control": "no-store"})
    else:
        request.state.user, request.state.csrf = user, csrf
        request.state.locked, request.state.digest = screen, digest
        restriction = lock_policy.RESTRICTED.set(frozenset(lock_policy.hidden(digest)))
        viewer = lock_policy.RESTRICTED_UID.set(user.id)
        try:
            with operations.bind(user.id):
                response = await call_next(request)
        finally:
            lock_policy.RESTRICTED.reset(restriction)
            lock_policy.RESTRICTED_UID.reset(viewer)
    if renewed:                      # срок в браузере догоняет продлённый на сервере
        _set_cookie(response, request.cookies[COOKIE])
    # ответы API (токен прямого подключения, csrf в /api/me, чаты) — не в дисковый кеш браузера;
    # свой заголовок (media: private, max-age) остаётся
    policy = lock_policy.session(digest)
    if policy and policy["screen_lock"]:
        response.headers["Cache-Control"] = "no-store"
    else:
        response.headers.setdefault("Cache-Control", "no-store")
    return response


def recheck(request: HTTPConnection) -> None:
    """Сессия, роль и блокировка ещё раз — когда тело изменяющего запроса уже прочитано. `guard` смотрит
    только заголовки, а тело идёт потоком (nginx и Apache его не копят): пока клиент тянет тело, учётку могут
    отключить, разжаловать, запереть или закрыть её сессии. Зависимость всего приложения (`main.app`) —
    тела, которые разбирает FastAPI, читаются до зависимостей; чтение тела потоком (`small_body`,
    `forms.read_body`, `documents`, запись расшифровки) зовёт её само. Свежая учётка — в `request.state.user`:
    `require_admin` видит роль из базы. Без сессии `guard` (открытые входы, WebSocket) и для GET — ничего."""
    digest = getattr(request.state, "digest", None)
    if digest is None or request.scope.get("method") in ("GET", "HEAD"):
        return
    live = _live(request.cookies.get(COOKIE), renew=False)
    if live is None:
        raise HTTPException(401, {"code": "login", "message": "нужен вход"})
    user, _, _, screen = live
    if screen and request.url.path not in SCREEN_LOCK_PATHS and lock_policy.blocks(request, user.id, digest):
        raise HTTPException(423, {"code": "screen_locked", "message": "студия заперта"},
                            headers={"Cache-Control": "no-store"})
    request.state.user, request.state.locked = user, screen
    if getattr(request.state, "admin_required", False):
        require_admin(request)
    lock_policy.RESTRICTED.set(frozenset(lock_policy.hidden(digest)) if screen else frozenset())


async def recheck_after_body(request: HTTPConnection) -> None:
    """`recheck` зависимостью приложения — на цикле событий: синхронную FastAPI увёл бы в поток к общей базе."""
    recheck(request)


# ---- пауза после неудач ----------------------------------------------------

def _keys(login: str, ip: str) -> list[tuple]:
    keys = [("pair", login, ip)]
    if ip != state.CFG.hairpin_ip:   # петля из дома: весь дом — один адрес, его целиком не запираем
        keys.append(("ip", ip))
    return keys


def locked(login: str, ip: str) -> bool:
    return any(locked_key(key) for key in _keys(login, ip))


def locked_key(key: tuple) -> bool:
    state.DB.execute("DELETE FROM auth_attempts WHERE created<=?", (clock.NOW() - LOCK_SEC,))
    return state.DB.execute("SELECT count(*) FROM auth_attempts WHERE bucket=?", (_bucket(key),)).fetchone()[0] >= LOCK_FAILS


def _bucket(key):
    return security.digest(json.dumps(key, separators=(",", ":")))


def _reserve(key):
    return state.DB.execute("INSERT INTO auth_attempts(bucket,actor,created) VALUES(?,?,?)",
                            (_bucket(key), _bucket(key[:2]), clock.NOW())).lastrowid


def validate_new_password(password: str) -> None:
    if len(password) > security.PASSWORD_MAX:
        raise HTTPException(422, {"code": "long", "message": f"пароль длиннее {security.PASSWORD_MAX} символов"})
    if len(password) < security.PASSWORD_MIN:
        raise HTTPException(422, {"code": "short", "message": f"пароль короче {security.PASSWORD_MIN} символов"})


def still_valid(uid: int, pw_hash: str) -> bool:
    """Учётка жива, включена и её хеш — тот, что проверяли: пока scrypt считался в потоке, пароль
    могли сбросить (панель, смена с другого устройства), учётку — отключить или удалить."""
    return state.DB.execute("SELECT 1 FROM users WHERE id = ? AND pw_hash = ? AND disabled = 0",
                            (uid, pw_hash)).fetchone() is not None


def _password_fails(uid: int) -> int:
    return state.DB.execute("SELECT count(*) FROM auth_attempts WHERE actor=?", (_bucket(("pw", uid)),)).fetchone()[0]


async def confirm_password(uid: int, password: str, what: str, message: str = "пароль неверен", *,
                           digest: str) -> str:
    """Пароль учётки для действия из сессии (смена пароля, отпирание, ключ, выключение блокировки,
    аварийный выход): укравший сессию не переберёт его — пауза по ключу ("pw", uid, digest сессии), общая для
    всех этих действий, и по всем сессиям учётки вместе после PASSWORD_ACCOUNT_FAILS. Чужая сессия своими
    ошибками запирает только себя: владелец со своего устройства делает аварийный выход и меняет пароль.
    Возвращает проверенный хеш: действие, которое ждёт ещё раз (смена пароля), сверяет его снова. Пустое поле —
    422 до счёта: забытый пароль не тратит попытку (пять пустых нажатий заперли бы и отпирание паролем)."""
    if not password:
        raise HTTPException(422, {"code": "password", "message": "Введите пароль учётки"})
    key = ("pw", uid, digest)
    if locked_key(key) or _password_fails(uid) >= PASSWORD_ACCOUNT_FAILS:
        log.warning("пользователь %d: %s — пауза", uid, what)
        raise HTTPException(429, {"code": "locked", "message": "слишком много попыток — подождите 15 минут"})
    attempt = _reserve(key)
    row = state.DB.execute("SELECT pw_hash, ldap_guid FROM users WHERE id = ? AND disabled=0", (uid,)).fetchone()
    # учётку удалили после проверки сессии — отказ, как неверному паролю (still_valid её не найдёт)
    stored = row["pw_hash"] if row else security.DUMMY_HASH
    try:
        ok = await _verify_password(row, password)
    except ldap_auth.Unavailable:
        _forget(attempt)
        raise HTTPException(503, {"code": "ldap_unavailable", "message": "Каталог LDAP временно недоступен"}) from None
    if not ok or not still_valid(uid, stored):
        log.warning("пользователь %d: %s — неверный пароль", uid, what)
        raise HTTPException(403, {"code": "password", "message": message})
    if state.DB.execute("SELECT 1 FROM sessions WHERE digest = ? AND user_id = ? AND expires > ?",
                        (digest, uid, clock.NOW())).fetchone() is None:
        _forget(attempt)
        raise HTTPException(401, {"code": "login", "message": "нужен вход"})
    state.DB.execute("DELETE FROM auth_attempts WHERE bucket=?", (_bucket(key),))
    return stored


async def _verify_password(row, password: str) -> bool:
    if row and row["ldap_guid"]:
        return await ldap_auth.query(ldap_auth.verify, row["ldap_guid"], password)
    return await asyncio.to_thread(security.verify_password, password, row["pw_hash"] if row else security.DUMMY_HASH)


def _login_fails(login: str) -> int:
    return state.DB.execute("SELECT count(*) FROM auth_attempts WHERE actor=?", (_bucket(("pair", login)),)).fetchone()[0]


def _forget(attempt):
    state.DB.execute("DELETE FROM auth_attempts WHERE id=?", (attempt,))


# ---- страницы --------------------------------------------------------------

def page(name: str, error: str = "") -> str:
    template = _PAGES[name].replace("{{v}}", STATIC_VERSION)
    # Офлайн-оболочка использует точные адреса SHELL из sw.js, уже сохранённые при установке.
    if name != 'offline.html':
        template = re.sub(r'((?:src|href)=")/static/(?!v/)',
                          lambda match: match[1] + f'/static/v/{STATIC_VERSION}/', template)
    return (template.replace("{{error}}", html.escape(error)).replace("{{imports}}", MODULE_IMPORTS)
            .replace("{{preloads}}", MODULE_PRELOADS))


def login_target(value: str) -> str:
    """Внутренний путь после входа: продолжение для Cleaner, проверенный фрагмент раздела или главная."""
    import cleaner_oidc
    if value == cleaner_oidc.LOGIN_NEXT:
        return cleaner_oidc.RESUME_PATH
    return "/" + value if len(value) <= NEXT_MAX and NEXT_RE.fullmatch(value) else "/"


def _login_page(error: str = "", status: int = 200, login: str = "", *, sso: bool = False) -> HTMLResponse:
    """`login` — набранное в поле логина: после отказа его не набирать заново (пароль — заново)."""
    import cleaner_oidc
    body = (page("login.html", error).replace("{{login}}", html.escape(login[:254], quote=True))
            .replace("{{next}}", cleaner_oidc.LOGIN_NEXT if sso else ""))
    return HTMLResponse(body, status_code=status, headers={"Cache-Control": "no-store"})


def request_origin(request: Request) -> str | None:
    """В профиле с несколькими адресами Apache передаёт исходный Host вместе с портом."""
    import site_https

    primary = state.CFG.origin.rstrip("/")
    alternate = state.CFG.alternate_origin
    managed = site_https.origin()
    if not alternate and not managed:
        return primary
    target = "https://" + request.headers.get("host", "").lower()
    return next((origin for origin in (primary, alternate, managed) if origin.lower() == target), None)


def foreign_origin(request: Request) -> bool:
    origin = request.headers.get("origin")
    return origin is not None and origin != request_origin(request)


async def small_body(request: Request, limit: int) -> bytes | None:
    """Тело не длиннее `limit` или None. Читается потоком: вход открыт без сессии, и ни
    Content-Length, ни chunked не заставят держать в памяти больше предела."""
    body = b""
    async for chunk in request.stream():
        body += chunk
        if len(body) > limit:
            return None
    recheck(request)
    return body


@router.api_route("/login", methods=["GET", "HEAD"])
async def login_page(request: Request):
    import cleaner_oidc
    sso = request.query_params.get("continue") == "cleaner" and cleaner_oidc.pending(request) is not None
    if session_user(request.cookies.get(COOKIE), renew=False):
        if sso:
            return RedirectResponse(cleaner_oidc.RESUME_PATH, status_code=303, headers=cleaner_oidc.HEADERS)
        return RedirectResponse("/", status_code=303)
    return _login_page(sso=sso)


@router.post("/login")
async def login(request: Request):
    import cleaner_oidc
    ip = client_ip(request)
    if foreign_origin(request):
        log.warning("вход с %s: чужой Origin", ip)
        return _login_page("Запрос пришёл с чужого сайта", 403)
    body = await small_body(request, LOGIN_BODY_MAX)
    if body is None:
        log.warning("вход с %s: тело длиннее %d байт", ip, LOGIN_BODY_MAX)
        return _login_page("Слишком длинный запрос", 413)
    form = parse_qs(body.decode("utf-8", "replace"))
    next_ = (form.get("next") or [""])[0]
    sso = next_ == cleaner_oidc.LOGIN_NEXT and cleaner_oidc.pending(request) is not None
    if next_ == cleaner_oidc.LOGIN_NEXT and not sso:
        next_ = ""
    typed = (form.get("login") or [""])[0].strip()
    name = identity_name(typed.lower())
    password = (form.get("password") or [""])[0]
    if locked(name, ip):
        log.warning("вход с %s: пауза", ip)
        return _login_page("Слишком много попыток — подождите 15 минут", 429, typed, sso=sso)
    try:
        uid = await check_password(name, password, ip)
    except HTTPException as err:
        return _login_page(err.detail["message"], err.status_code, typed, sso=sso)
    if uid is not None:               # сессия — без await после сверки
        import email_accounts
        import totp
        row = state.DB.execute("SELECT email_codes FROM users WHERE id=?", (uid,)).fetchone()
        try:
            if totp.enabled(uid):        # приложение — вместо письма: вход не зависит от SMTP
                token = totp.challenge(uid, request, next_)
                response = RedirectResponse("/account/totp", status_code=303)
                email_accounts.challenge_cookie(response, token)
                response.headers["Cache-Control"] = "no-store"
                return response
        except HTTPException as err:
            return _login_page(err.detail["message"], err.status_code, typed, sso=sso)
        if row["email_codes"]:
            try:
                token = await email_accounts.login_code(uid, request, next_)
            except HTTPException as err:
                return _login_page(err.detail["message"], err.status_code, typed, sso=sso)
            response = RedirectResponse("/account/code", status_code=303)
            email_accounts.challenge_cookie(response, token)
            response.headers["Cache-Control"] = "no-store"
            return response
        return finish_login(uid, request, next_)
    log.warning("вход с %s: неверно", ip)
    return _login_page("Неверный логин или пароль", 401, typed, sso=sso)


def identity_name(value: str) -> str:
    """Логин и почта делят один счёт неверных паролей."""
    row = state.DB.execute("SELECT login FROM users WHERE login=? OR email=?", (value, value)).fetchone()
    return row[0] if row else value


def finish_login(uid: int, request: Request, next_: str = "", *, as_json: bool = False) -> Response:
    """Сессия и 303 на `login_target`. `as_json` — ответ `{"next": адрес}` для входа через fetch: `Response.url`
    после перенаправления по стандарту Fetch приходит без фрагмента, и страница потеряла бы `#/…`."""
    import email_accounts
    ip = client_ip(request)
    replaced = request.cookies.get(COOKIE)
    if replaced:
        end_session(security.digest(replaced))
    agent = request.headers.get("user-agent")
    device = device_class(agent)
    value, _ = create_session(uid, device)
    session_devices.remember(security.digest(value), agent, ip)
    browser, system, _ = session_devices.describe(agent)
    # браузер без версии — подробностью входа: письмо о новом входе (email_accounts.notice_due) сверяет вид
    # устройства, браузер и адрес с прежними входами, а версия меняется с каждым обновлением браузера
    family = browser.rsplit(" ", 1)[0] if browser else None
    notice = email_accounts.notice_due(uid, device, family, ip)
    security_log.record(uid, "login", digest=security.digest(value), ip=ip, detail=family)
    log.info("вход с %s: успешно", ip)
    target = login_target(next_) if email_accounts.has_email(uid) else "/account/email"
    response = (JSONResponse({"next": target}, headers={"Cache-Control": "no-store"}) if as_json
                else RedirectResponse(target, status_code=303, headers={"Cache-Control": "no-store"}))
    _set_cookie(response, value)
    clear_file_cookie(response)
    if notice:                       # письмо — после ответа: вход его не ждёт
        response.background = BackgroundTask(email_accounts.login_notice, uid, clock.NOW(), device, browser, system, ip)
    return response


async def check_password(name: str, password: str, ip: str, source: str = "login") -> int | None:
    """id учётки, если логин (уже `strip().lower()`) и пароль верны, иначе None — после растущей задержки.
    Общая для входа и привязки моста (agents.py): неудачи и пауза у них одни. Паузу (`locked`) вызывающий
    проверил сам. Верный ответ возвращается без await после сверки учётки: вызывающий заводит сессию
    или ключ на проверенную учётку. Неверный пароль известной включённой учётки — в её журнал безопасности
    (`login_fail`, подробность — `source`: login | bridge)."""
    # неудача записывается ДО проверки пароля и снимается при успехе: пачка параллельных попыток
    # не проходит проверку паузы разом, пока считается хеш
    attempts = {key: _reserve(key) for key in _keys(name, ip)}
    row = None
    if re.fullmatch(LOGIN_RE, name):
        row = state.DB.execute("SELECT id, pw_hash, ldap_guid FROM users WHERE login = ? AND disabled = 0", (name,)).fetchone()
    try:
        ok = await _verify_password(row, password)
    except ldap_auth.Unavailable:
        for attempt in attempts.values():
            _forget(attempt)
        raise HTTPException(503, {"code": "ldap_unavailable", "message": "Каталог LDAP временно недоступен"}) from None
    if ok and row and not row["ldap_guid"] and security.needs_rehash(row["pw_hash"]):
        updated = await asyncio.to_thread(security.hash_password, password)
        if state.DB.execute("UPDATE users SET pw_hash=? WHERE id=? AND pw_hash=? AND disabled=0",
                            (updated, row["id"], row["pw_hash"])).rowcount:
            row = {**row, "pw_hash": updated}
    if ok and row and still_valid(row["id"], row["pw_hash"]):
        state.DB.execute("DELETE FROM auth_attempts WHERE bucket=?", (_bucket(("pair", name, ip)),))
        if ("ip", ip) in attempts:
            _forget(attempts[("ip", ip)])  # только эта попытка, остальные ошибки адреса сохраняются
        return row["id"]
    if row is not None and not ok:    # верный пароль, сменённый за время scrypt (`still_valid`), — не неудача
        security_log.record(row["id"], "login_fail", detail=source, ip=ip)
    fails = _login_fails(name)
    if fails > LOCK_FAILS:
        await clock.SLEEP(min(2 ** (fails - LOCK_FAILS), DELAY_MAX))
    return None


@router.post("/logout")
async def logout(request: Request):
    if foreign_origin(request):
        return _login_page("Запрос пришёл с чужого сайта", 403)
    value = request.cookies.get(COOKIE)
    if value:
        digest = security.digest(value)
        user_id = end_session(digest)
        if user_id is not None:
            security_log.record(user_id, "logout", digest=digest, ip=client_ip(request))
    response = RedirectResponse("/login", status_code=303)
    response.delete_cookie(COOKIE, path="/", secure=True, httponly=True, samesite="lax")
    clear_file_cookie(response)
    response.headers["Clear-Site-Data"] = CLEAR_CACHE
    return response
