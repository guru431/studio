"""Привязка к студии: `POST <адрес>/api/agent/enroll {login, password, name}` → (id компьютера, ключ устройства,
логин); отвязка: `DELETE <адрес>/api/agent/enroll` с ключом заголовком.

Пароль уходит только в тело запроса и нигде не остаётся; перенаправлениям не следуем (тело с паролем и ключ —
только тому адресу, что ввёл владелец)."""

import http.client
import hashlib
import json
import urllib.error
import urllib.request

from . import VERSION, link
from .i18n import tr

PATH = "/api/agent/enroll"
ROTATE_PATH = "/api/agent/rotate"
LOGIN = "Неверный логин или пароль"
LOCKED = "Вход на паузе после неудач — попробуйте позже"
NAME = "Имя компьютера — от 1 до 64 знаков"
URL = "Адрес студии — https://…"
UNAVAILABLE = "Студия недоступна ({0})"
KEPT = "Студия недоступна — компьютер остался в её списке: отзовите его в «Настройки» → «Компьютеры»"
EMAIL_CODE_REQUIRED = "Введите код из письма и повторите пароль"
EMAIL_CODE_INVALID = "Код неверен или истёк. Для нового письма оставьте поле кода пустым"
#: учётка с приложением-аутентификатором (студия с 0.47.0 моста): код — в том же поле, письма нет
TOTP_CODE_REQUIRED = "Введите код приложения-аутентификатора или резервный код и повторите пароль"
TOTP_CODE_INVALID = "Код приложения неверен. Введите текущий код или резервный код"


class EnrollError(Exception):
    """Отказ привязки: `code` (`login`, `locked`, `name`, `url`, `unavailable`) и слова для окна."""

    def __init__(self, code: str, words: str):
        super().__init__(words)
        self.code = code
        self.words = words


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None  # 30x — ошибкой HTTPError


def base_url(url: str) -> str:
    """Адрес студии по правилу канала (`link.ws_url`: https, http — только петля), без `/` в конце."""
    url = (url or "").strip()
    try:
        link.ws_url(url)
    except ValueError:
        raise EnrollError("url", tr(URL)) from None
    return url.rstrip("/")


def _send(request: urllib.request.Request, timeout: float) -> tuple[int, bytes]:
    """Запрос без перенаправлений → (статус, тело); ответ студии с кодом ошибки — `HTTPError` наружу, сеть —
    `EnrollError("unavailable")`."""
    opener = urllib.request.build_opener(_NoRedirect)
    try:
        with opener.open(request, timeout=timeout) as r:
            return r.status, r.read()
    except urllib.error.HTTPError:
        raise
    except urllib.error.URLError as e:
        reason = e.reason
        raise EnrollError("unavailable", tr(
            UNAVAILABLE, type(reason).__name__ if isinstance(reason, BaseException) else type(e).__name__)) from None
    except (OSError, ValueError, http.client.HTTPException) as e:  # срок, обрыв, неверный или усечённый ответ HTTP
        raise EnrollError("unavailable", tr(UNAVAILABLE, type(e).__name__)) from None


def _login_data(login, password, name, code):
    data = {"login": login, "password": password, "name": name}
    if code:
        data["code"] = code
    return data


def enroll(url: str, login: str, password: str, name: str, *, timeout: float = 30, code: str = "") -> tuple[int, str, str]:
    """→ (id компьютера, ключ устройства, логин учётки); прежняя студия логина не отдаёт — введённый `strip().lower()`."""
    body = json.dumps(_login_data(login, password, name, code)).encode("utf-8")
    request = urllib.request.Request(base_url(url) + PATH, data=body, method="POST", headers={
        "Content-Type": "application/json", "Accept": "application/json", "User-Agent": f"studio-agent/{VERSION}"})
    try:
        status, raw = _send(request, timeout)
    except urllib.error.HTTPError as e:
        raise _refusal(e) from None
    try:
        data = json.loads(raw)
        agent_id, key = data["agent_id"], data["device_key"]
        answered = data.get("login")
    except (ValueError, TypeError, KeyError, AttributeError):
        agent_id = key = answered = None
    if status != 201 or type(agent_id) is not int or not (isinstance(key, str) and key):
        raise EnrollError("unavailable", tr(UNAVAILABLE, tr("неверный ответ")))
    return agent_id, key, answered if isinstance(answered, str) and answered else login.strip().lower()


def unenroll(url: str, key: str, *, timeout: float = 15) -> tuple[int, bool]:
    """Отвязка мостом: `DELETE` с ключом заголовком, без тела и `Origin` → (код HTTP, забыла ли студия компьютер).

    Забыла — 204 и 401 с `detail.code == "key"` (ключа у студии уже нет); прочий 401 (`login` от `guard` прежней
    студии, где пути нет) и всё остальное — не забыла. Сеть, неверный ответ HTTP и неверный адрес — `EnrollError`."""
    request = urllib.request.Request(base_url(url) + PATH, method="DELETE", headers={
        "Authorization": f"Bearer {key}", "Accept": "application/json", "User-Agent": f"studio-agent/{VERSION}"})
    try:
        status, _ = _send(request, timeout)
    except urllib.error.HTTPError as e:
        with e:
            return e.code, e.code == 401 and _code(e) == "key"
    return status, status == 204


def key_device(url: str, key: str) -> int | None:
    """Return the computer for the bearer, or None only for an explicit key rejection."""
    return _rotation(url, key)


def rotate(url: str, current: str, replacement: str, login: str, password: str, name: str, code: str = "") -> int | None:
    data = _login_data(login, password, name, code)
    data["rotate_to"] = hashlib.sha256(replacement.encode()).hexdigest()
    return _rotation(url, current, data)


def _rotation(url, key, data=None):
    body = None if data is None else json.dumps(data).encode("utf-8")
    request = urllib.request.Request(base_url(url) + ROTATE_PATH, data=body, headers={
        "Authorization": f"Bearer {key}", "Content-Type": "application/json", "Accept": "application/json",
        "User-Agent": f"studio-agent/{VERSION}"})
    try:
        status, raw = _send(request, 30)
    except urllib.error.HTTPError as error:
        with error:
            if error.code == 409:
                raise EnrollError("device_online", tr("Остановите мост и повторите замену ключа")) from None
            if data is None and error.code == 401 and _code(error) == "key":
                return None
            raise _refusal(error) from None
    try:
        identity = json.loads(raw)["agent_id"]
    except (ValueError, TypeError, KeyError):
        identity = None
    if status != 200 or type(identity) is not int or identity < 1:
        raise EnrollError("unavailable", tr(UNAVAILABLE, tr("неверный ответ")))
    return identity


def _code(e: urllib.error.HTTPError) -> str | None:
    """`detail.code` отказа студии `{"detail": {"code", "message"}}`; тела нет или оно другое — `None`."""
    try:
        return json.loads(e.read())["detail"]["code"]
    except Exception:
        return None


def _refusal(e: urllib.error.HTTPError) -> EnrollError:
    """Отказ студии `{"detail": {"code", "message"}}` → слова окна."""
    code = _code(e)
    if e.code == 428 and code == "email_code":
        return EnrollError("email_code", tr(EMAIL_CODE_REQUIRED))
    # код приложения — тем же полем окна и консоли: отказ с кодом `email_code` открывает поле кода
    if e.code == 428 and code == "totp_code":
        return EnrollError("email_code", tr(TOTP_CODE_REQUIRED))
    if e.code == 400 and code == "wrong_code":
        return EnrollError("email_code", tr(TOTP_CODE_INVALID))
    if e.code == 428 and code == "email_required":
        return EnrollError("email_required", tr("Сначала подтвердите почту в браузере Студии"))
    if e.code == 400 and code == "expired":
        return EnrollError("email_code", tr(EMAIL_CODE_INVALID))
    if e.code == 401:
        return EnrollError("login", tr(LOGIN))
    if e.code == 429:
        return EnrollError("locked", tr(LOCKED))
    if e.code == 422 and code == "name":
        return EnrollError("name", tr(NAME))
    return EnrollError("unavailable", tr(UNAVAILABLE, f"HTTP {e.code}"))
