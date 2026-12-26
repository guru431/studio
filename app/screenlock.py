"""Блокировка приложения/разделов: отметки активности, «заперто»,
отпирание паролем учётки, passkey и PIN, ключи учётки, PIN учётки, включение и выключение.

Признак «заперто» считает auth.guard (auth.screen_locked); запертая сессия делает только запросы
auth.SCREEN_LOCK_PATHS. Сессия запроса — request.state.digest. Passkey: RP ID — хост STUDIO_ORIGIN,
проверка ответов — библиотекой webauthn (origin, RP ID, вызов, UV, подпись, счётчик). PIN (спека
2026-10-28-studio-lock-pin): 4–8 цифр ASCII, хеш users.pin_hash (scrypt, как пароль); задать и сменить —
с паролем учётки, убрать — без. Заперлась сессия (`lock/now`) или отперлась — `bridge.forget` закрывает
потоки и кэши сессии, сохраняя трёхчасовой срок PIN компьютеров; запертая сессия к ним не допускается.
Журнал — только события с id: credential id, открытый ключ,
вызов, ответы устройства, пароль, PIN и его хеш туда не пишутся."""
import asyncio
import hashlib
import json
import logging
import re
import secrets
import sqlite3
from urllib.parse import urlparse

import webauthn
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import Response
from pydantic import BaseModel, Field, StrictInt, field_validator
from webauthn.helpers import bytes_to_base64url
from webauthn.helpers.structs import (AttestationConveyancePreference, AuthenticatorAttachment,
                                      AuthenticatorSelectionCriteria, AuthenticatorTransport,
                                      PublicKeyCredentialDescriptor, ResidentKeyRequirement,
                                      UserVerificationRequirement)

import auth
import clock
import lock_policy
import security
import security_log
import session_devices
import state

PASSWORD_MAX = 1024
PIN_FAILS = 10                   # неверные PIN подряд на учётку — дальше только пароль
PIN_RE = re.compile(r"[0-9]{4,8}")   # только ASCII: \d и isdigit() берут «１２３４» и «١٢٣٤»
PIN_MAX = 64                     # предел строки PIN в теле
CHALLENGE_SEC = 120
#: (digest сессии, "register" | "open") → (вызов, когда выдан); в памяти службы — перезапуск его забудет
CHALLENGES: dict[tuple[str, str, str], tuple[bytes, float]] = {}
NAMES = ("iPhone", "iPad", "Android", "Windows", "Mac", "Устройство")      # lock.js deviceName()
TRANSPORTS = frozenset(t.value for t in AuthenticatorTransport)
REFUSED_KEY = {"code": "passkey", "message": "устройство не подтвердило ключ"}
REFUSED_OPEN = {"code": "passkey", "message": "ключ не подошёл — нажмите «Открыть» ещё раз"}

log = logging.getLogger("studio")
router = APIRouter(prefix="/api")


class Alive(BaseModel):
    touch: bool = False          # основной указатель — палец (matchMedia('(pointer: coarse)'))
    active: bool = True
    interacted: bool = False
    section: str | None = Field(None, max_length=32)


class Password(BaseModel):
    password: str = Field(max_length=PASSWORD_MAX)


class ScreenLock(BaseModel):
    enabled: bool
    password: str | None = Field(default=None, max_length=PASSWORD_MAX)
    sections: list[str] | None = Field(None, max_length=len(lock_policy.SECTIONS))
    timeout: StrictInt | None = Field(None, ge=0, le=86400)

    @field_validator("sections")
    @classmethod
    def valid_sections(cls, value):
        if value is None or not value or ("*" in value and value != ["*"]) or any(
                section not in (*lock_policy.SECTIONS, "*") for section in value):
            raise ValueError("выберите всё приложение или хотя бы один раздел")
        return list(dict.fromkeys(value))

    @field_validator("timeout")
    @classmethod
    def valid_timeout(cls, value):
        if value is None:
            raise ValueError("укажите время ожидания")
        return value


class KeyPassword(BaseModel):
    password: str | None = Field(default=None, max_length=PASSWORD_MAX)


class Pin(BaseModel):
    pin: str = Field(max_length=PIN_MAX)


class NewPin(BaseModel):
    password: str | None = Field(None, max_length=PASSWORD_MAX)
    pin: str = Field(max_length=PIN_MAX)


class NewKey(BaseModel):
    credential: dict             # ответ navigator.credentials.create() в JSON-форме
    name: str
    sign_in: bool = False


class Answer(BaseModel):
    credential: dict             # ответ navigator.credentials.get()


def _has_keys(uid: int) -> bool:
    return state.DB.execute("SELECT 1 FROM passkeys WHERE user_id = ? LIMIT 1", (uid,)).fetchone() is not None


def _seen(request: Request, value: float | None) -> None:
    """seen — срок отпирания (запирание обнуляет); active — последняя активность для списка сессий."""
    state.DB.execute("UPDATE sessions SET seen = ?, active = COALESCE(?, active) WHERE digest = ?",
                     (value, value, request.state.digest))


def _present(request: Request, now: float, interacted: bool) -> None:
    state.DB.execute("UPDATE sessions SET present = ? WHERE digest = ?", (now, request.state.digest))
    if interacted:
        auth.mark_activity(request.state.user.id, now)


def _unlocked(request: Request, now: float) -> None:
    _seen(request, now)
    _present(request, now, True)


def _journal(request: Request, kind: str, detail: str | None = None) -> None:
    security_log.record(request.state.user.id, kind, detail=detail, digest=request.state.digest,
                        ip=auth.client_ip(request))


def _forget_code(request: Request) -> None:
    policy = lock_policy.session(request.state.digest)
    if policy and lock_policy.protected(policy, "code"):
        import lifecycle
        lifecycle.lock_screen(request.state.user.id, request.state.digest)


def _rp(request: Request) -> tuple[str, str]:
    """(RP ID, origin): хост и адрес одного из разрешённых доменов Studio."""
    origin = auth.request_origin(request)
    if origin is None:
        raise HTTPException(400, {"code": "origin", "message": "Адрес Студии не разрешён для ключа входа"})
    return urlparse(origin).hostname, origin


def _issue(digest: str, kind: str, origin: str) -> bytes:
    """Новый вызов сессии (прежний того же вида заменяется). Заодно забыть просроченные: иначе вызовы
    закрытых сессий лежали бы до перезапуска."""
    now = clock.NOW()
    for k in [k for k, (_, issued) in CHALLENGES.items() if now - issued > CHALLENGE_SEC]:
        del CHALLENGES[k]
    challenge = secrets.token_bytes(32)
    CHALLENGES[(digest, kind, origin)] = (challenge, now)
    return challenge


def _take(digest: str, kind: str, origin: str) -> bytes | None:
    """Вызов одноразовый: взятие удаляет; старше CHALLENGE_SEC — вызова нет."""
    issued = CHALLENGES.pop((digest, kind, origin), None)
    if issued is None or clock.NOW() - issued[1] > CHALLENGE_SEC:
        return None
    return issued[0]


def _handle(key_id: str) -> str:
    """id ключа в API — хеш credential id: DELETE несёт его строкой запроса, а её пишет журнал Apache."""
    return hashlib.sha256(key_id.encode()).hexdigest()[:16]


def _descriptors(uid: int, sign_in_rp: str | None = None) -> list[PublicKeyCredentialDescriptor]:
    rows = state.DB.execute("SELECT id, transports FROM passkeys WHERE user_id = ?"
                            " AND (? IS NULL OR login_rp_id = ?) ORDER BY created", (uid, sign_in_rp, sign_in_rp))
    return [PublicKeyCredentialDescriptor(id=webauthn.base64url_to_bytes(r["id"]),
                                          transports=[AuthenticatorTransport(t) for t in json.loads(r["transports"])])
            for r in rows]


# ---- отметки, «заперто», пароль ----------------------------------------------

def snapshot(uid: int, digest: str, csrf: str, section: str | None = None) -> dict:
    """Только «заперто ли», «есть ли ключи», CSRF (без него не отправить отпирание), задан ли PIN и
    сколько попыток PIN осталось — профиля нет."""
    row = state.DB.execute("SELECT pin_hash IS NOT NULL AS pin, pin_fails FROM users WHERE id = ?", (uid,)).fetchone()
    policy = lock_policy.session(digest)
    if policy is None or row is None:
        raise HTTPException(401, {"code": "login", "message": "нужен вход"})
    return {"locked": lock_policy.expired(policy) and lock_policy.protected(policy, section), "keys": _has_keys(uid), "csrf": csrf,
            "pin": bool(row["pin"]), "pin_left": max(0, PIN_FAILS - row["pin_fails"]), "pin_limit": PIN_FAILS,
            "sections": json.loads(policy["screen_lock_sections"]), "timeout": policy["screen_lock_timeout"],
            "enabled": bool(policy["screen_lock"])}


@router.get("/lock")
async def lock_state(request: Request, section: str | None = None):
    return snapshot(request.state.user.id, request.state.digest, request.state.csrf, section)


@router.post("/lock/alive")
async def alive(body: Alive, request: Request):
    """Только явная активность продлевает доступ; истёкший доступ отметка не открывает.
    Прежняя отметка mobile сохраняется для совместимости с откатом, на область защиты не влияет.
    `locked` — заперт показанный раздел, `expired` — срок защиты истёк: открытый раздел страница не запирает, но
    забывает из памяти данные защищённых («В работе», «Поиск» — lock.js `studio-sections-locked`)."""
    if body.touch:
        state.DB.execute("UPDATE sessions SET mobile = 1 WHERE digest = ?", (request.state.digest,))
    row = lock_policy.session(request.state.digest)
    if row is None:                  # сессию закрыли между guard и этим запросом
        raise HTTPException(401, {"code": "login", "message": "нужен вход"})
    session_devices.remember(request.state.digest, request.headers.get("user-agent"), auth.client_ip(request),
                             auth.device_class(request.headers.get("user-agent")))
    now = clock.NOW()
    expired = lock_policy.expired(row, now)
    locked = expired and lock_policy.protected(row, body.section)
    if not expired and body.active:
        _seen(request, now)
    if not locked:
        _present(request, now, body.interacted)
    return {"locked": locked, "expired": expired}


@router.post("/lock/now", status_code=204)
async def lock_now(request: Request):
    """Таймер страницы истёк: запереть доступ выбранной политикой, сохраняя срок PIN компьютера."""
    _seen(request, None)
    state.DB.execute("UPDATE sessions SET present = NULL WHERE digest = ?", (request.state.digest,))
    _forget_code(request)
    log.info("пользователь %d: заперто", request.state.user.id)
    return Response(status_code=204)


@router.post("/lock/password", status_code=204)
async def open_with_password(body: Password, request: Request):
    uid = request.state.user.id
    try:
        await auth.confirm_password(uid, body.password, "отпирание", digest=request.state.digest)
    except HTTPException as e:
        if e.status_code == 403:
            _journal(request, "unlock_fail", "password")
        raise
    state.DB.execute("UPDATE users SET pin_fails = 0 WHERE id = ?", (uid,))    # PIN снова работает везде
    _unlocked(request, clock.NOW())
    _forget_code(request)
    _journal(request, "unlock", "password")
    log.info("пользователь %d: открыто (пароль)", uid)
    return Response(status_code=204)


@router.post("/lock/pin", status_code=204)
async def open_with_pin(body: Pin, request: Request):
    """Счёт неверных PIN — один на учётку (все её сессии). Попытка сначала занимает место в счёте одним
    UPDATE и лишь потом считает scrypt: пачка параллельных запросов не проверит больше PIN_FAILS PIN.
    Верный засчитывается, только если хеш после scrypt тот же (PIN не сменили и не убрали). Не 4–8 цифр —
    неверный PIN с тратой попытки: формат ничего не подсказывает. Пауза пароля PIN не касается."""
    uid = request.state.user.id
    rows = state.DB.execute("UPDATE users SET pin_fails = pin_fails + 1"
                            " WHERE id = ? AND pin_hash IS NOT NULL AND pin_fails < ?"
                            " RETURNING pin_fails, pin_hash", (uid, PIN_FAILS)).fetchall()
    if not rows:
        row = state.DB.execute("SELECT pin_hash FROM users WHERE id = ?", (uid,)).fetchone()
        if row is None or row["pin_hash"] is None:
            raise HTTPException(409, {"code": "no_pin", "message": "PIN не задан — откройте паролем"})
        log.warning("пользователь %d: PIN исчерпан", uid)
        raise HTTPException(403, {"code": "pin_exhausted",
                                  "message": f"PIN не принимается после {PIN_FAILS} ошибок — откройте паролем учётки"})
    fails, stored = rows[0]["pin_fails"], rows[0]["pin_hash"]
    right = bool(PIN_RE.fullmatch(body.pin)) and await asyncio.to_thread(security.verify_password, body.pin, stored)
    if right:
        updated = await asyncio.to_thread(security.hash_password, body.pin) if security.needs_rehash(stored) else stored
    if right and state.DB.execute("UPDATE users SET pin_fails=0, pin_hash=? WHERE id=? AND pin_hash=? AND disabled=0",
                                  (updated, uid, stored)).rowcount == 1:
        _unlocked(request, clock.NOW())
        _forget_code(request)
        _journal(request, "unlock", "pin")
        log.info("пользователь %d: открыто (PIN)", uid)
        return Response(status_code=204)
    log.warning("пользователь %d: PIN неверен", uid)
    _journal(request, "unlock_fail", "pin")
    if fails >= PIN_FAILS:
        _journal(request, "pin_exhausted")
        log.warning("пользователь %d: PIN исчерпан", uid)
    raise HTTPException(403, {"code": "pin", "message": "неверный PIN", "left": PIN_FAILS - fails})


@router.post("/me/screen-lock")
async def set_screen_lock(body: ScreenLock, request: Request):
    """Включить — без пароля; выключить и перенастроить включённую защиту — с паролем учётки.
    Запертой сессии путь не открыт (guard)."""
    uid = request.state.user.id
    current = lock_policy.session(request.state.digest)
    if current is None:
        raise HTTPException(401, {"code": "login", "message": "нужен вход"})
    if current["screen_lock"] and (not body.enabled or ({"sections", "timeout"} & body.model_fields_set)):
        await auth.confirm_password(uid, body.password or "", "настройка блокировки", digest=request.state.digest)
    sections = body.sections if body.sections is not None else json.loads(current["screen_lock_sections"])
    timeout = body.timeout if body.timeout is not None else current["screen_lock_timeout"]
    state.DB.execute("UPDATE users SET screen_lock = ?, screen_lock_sections = ?, screen_lock_timeout = ? WHERE id = ?",
                     (int(body.enabled), json.dumps(sections), timeout, uid))
    if body.enabled != bool(current["screen_lock"]):
        _journal(request, "screen_lock_on" if body.enabled else "screen_lock_off")
    elif body.enabled and (sections != json.loads(current["screen_lock_sections"])
                           or timeout != current["screen_lock_timeout"]):
        _journal(request, "screen_lock_change")
    if body.enabled:
        _unlocked(request, clock.NOW())
    log.info("пользователь %d: блокировка %s", uid, "включена" if body.enabled else "выключена")
    return {"screen_lock": body.enabled, "screen_lock_sections": sections, "screen_lock_timeout": timeout}


# ---- PIN учётки --------------------------------------------------------------

@router.put("/me/pin")
async def set_pin(body: NewPin, request: Request):
    """Задать или сменить — только с паролем учётки (сначала формат: он паузу пароля не тратит). Счёт
    неверных PIN не трогается: новый PIN не возвращает истраченные попытки. Запертой сессии путь не
    открыт (guard)."""
    uid = request.state.user.id
    if not PIN_RE.fullmatch(body.pin):
        raise HTTPException(422, {"code": "pin_format", "message": "PIN — от 4 до 8 цифр"})
    confirmed = await auth.confirm_password(uid, body.password or "", "PIN", digest=request.state.digest)
    pin_hash = await asyncio.to_thread(security.hash_password, body.pin)
    auth.recheck(request)
    if not state.DB.execute("UPDATE users SET pin_hash=? WHERE id=? AND pw_hash=? AND disabled=0",
                            (pin_hash, uid, confirmed)).rowcount:
        raise HTTPException(403, {"code": "password", "message": "пароль неверен"})
    _journal(request, "pin_set")
    log.info("пользователь %d: PIN задан", uid)
    return {"pin": True}


@router.delete("/me/pin", status_code=204)
async def delete_pin(request: Request):
    """Без пароля: доступа удаление не даёт, отпирать тогда — паролем или passkey."""
    uid = request.state.user.id
    if state.DB.execute("UPDATE users SET pin_hash = NULL WHERE id = ? AND pin_hash IS NOT NULL", (uid,)).rowcount:
        _journal(request, "pin_delete")
    log.info("пользователь %d: PIN убран", uid)
    return Response(status_code=204)


# ---- ключи passkey -----------------------------------------------------------

@router.post("/passkeys/options")
async def passkey_options(body: KeyPassword, request: Request):
    """Варианты создания ключа — только с паролем учётки: иначе получивший телефон открытым на минуту
    добавил бы свой. user.name — логин (его покажут «Пароли» iPhone), дескриптор — не логин и не имя."""
    user = request.state.user
    await auth.confirm_password(user.id, body.password or "", "ключ", digest=request.state.digest)
    rp_id, origin = _rp(request)
    options = webauthn.generate_registration_options(
        rp_id=rp_id, rp_name="Студия", user_name=user.login, user_display_name=user.login,
        user_id=f"studio-{user.id}".encode(), challenge=_issue(request.state.digest, "register", origin),
        attestation=AttestationConveyancePreference.NONE,
        authenticator_selection=AuthenticatorSelectionCriteria(
            authenticator_attachment=AuthenticatorAttachment.PLATFORM, resident_key=ResidentKeyRequirement.PREFERRED,
            user_verification=UserVerificationRequirement.REQUIRED),
        exclude_credentials=_descriptors(user.id))
    return json.loads(webauthn.options_to_json(options))


@router.post("/passkeys", status_code=201)
async def add_passkey(body: NewKey, request: Request):
    uid = request.state.user.id
    if body.name not in NAMES:
        raise HTTPException(422, {"code": "name", "message": "название ключа — по устройству"})
    rp_id, origin = _rp(request)
    challenge = _take(request.state.digest, "register", origin)
    try:
        if challenge is None:
            raise ValueError("нет вызова")
        verified = webauthn.verify_registration_response(
            credential=body.credential, expected_challenge=challenge, expected_rp_id=rp_id, expected_origin=origin,
            require_user_verification=True)
    except Exception as e:       # ответ устройства — данные клиента: любой сбой разбора — отказ, а не 500
        # Сообщение библиотеки может содержать origin.
        log.warning("пользователь %d: ключ не добавлен (%s)", uid, type(e).__name__)
        raise HTTPException(400, REFUSED_KEY) from None
    key_id = bytes_to_base64url(verified.credential_id)
    sent = body.credential["response"].get("transports")
    transports = [t for t in sent if isinstance(t, str) and t in TRANSPORTS] if isinstance(sent, list) else []
    now = clock.NOW()
    try:
        state.DB.execute("INSERT INTO passkeys(id, user_id, public_key, sign_count, transports, name, created, login_rp_id)"
                         " VALUES (?, ?, ?, ?, ?, ?, ?, ?)", (key_id, uid, verified.credential_public_key,
                                                            verified.sign_count, json.dumps(transports), body.name, now,
                                                            rp_id if body.sign_in else None))
    except sqlite3.IntegrityError:
        raise HTTPException(409, {"code": "exists", "message": "этот ключ уже добавлен"}) from None
    _journal(request, "passkey_add")
    log.info("пользователь %d: ключ добавлен", uid)
    return {"id": _handle(key_id), "name": body.name, "created": now, "used": None}


@router.get("/passkeys")
async def list_passkeys(request: Request):
    rows = state.DB.execute("SELECT id, name, created, used, login_rp_id FROM passkeys WHERE user_id = ? ORDER BY created DESC",
                            (request.state.user.id,))
    return {"items": [{"id": _handle(r["id"]), "name": r["name"], "created": r["created"], "used": r["used"],
                       "sign_in_host": r["login_rp_id"]}
                      for r in rows]}


@router.delete("/passkeys/{key_id}", status_code=204)
async def delete_passkey(key_id: str, request: Request):
    """Без пароля (и последний тоже): доступа удаление не даёт, отпирать тогда — паролем."""
    uid = request.state.user.id
    rows = state.DB.execute("SELECT id FROM passkeys WHERE user_id = ?", (uid,)).fetchall()
    found = next((r["id"] for r in rows if _handle(r["id"]) == key_id), None)
    if found is None:
        raise HTTPException(404, {"code": "not_found", "message": "такого ключа нет"})
    state.DB.execute("DELETE FROM passkeys WHERE id = ? AND user_id = ?", (found, uid))
    _journal(request, "passkey_delete")
    log.info("пользователь %d: ключ удалён", uid)
    return Response(status_code=204)


# ---- отпирание passkey -------------------------------------------------------

@router.post("/lock/challenge")
async def lock_challenge(request: Request):
    """Варианты входа: ключи учётки, проверка пользователя (Face ID, отпечаток, код устройства) обязательна."""
    uid = request.state.user.id
    allowed = _descriptors(uid)
    if not allowed:
        raise HTTPException(409, {"code": "no_keys", "message": "у учётки нет ключей — откройте паролем"})
    rp_id, origin = _rp(request)
    return _assertion_options(rp_id, _issue(request.state.digest, "open", origin), allowed)


def _assertion_options(rp_id: str, challenge: bytes, allowed: list[PublicKeyCredentialDescriptor]) -> dict:
    options = webauthn.generate_authentication_options(
        rp_id=rp_id, challenge=challenge, allow_credentials=allowed,
        user_verification=UserVerificationRequirement.REQUIRED)
    return json.loads(webauthn.options_to_json(options))


def _verify_assertion(uid: int, credential: dict, challenge: bytes | None, rp_id: str, origin: str,
                      *, sign_in: bool = False) -> None:
    sent_id = credential.get("id")
    row = None
    if isinstance(sent_id, str):
        row = state.DB.execute("SELECT id, public_key, sign_count FROM passkeys WHERE id = ? AND user_id = ?"
                               " AND (? = 0 OR login_rp_id = ?)", (sent_id, uid, sign_in, rp_id)).fetchone()
    if challenge is None or row is None:
        raise ValueError("нет вызова или ключа")
    verified = webauthn.verify_authentication_response(
        credential=credential, expected_challenge=challenge, expected_rp_id=rp_id, expected_origin=origin,
        credential_public_key=row["public_key"], credential_current_sign_count=row["sign_count"],
        require_user_verification=True)
    state.DB.execute("UPDATE passkeys SET sign_count = ?, used = ? WHERE id = ?",
                     (verified.new_sign_count, clock.NOW(), row["id"]))


def sign_in_options(request: Request, user_id: int, digest: str) -> dict | None:
    rp_id, origin = _rp(request)
    allowed = _descriptors(user_id, sign_in_rp=rp_id)
    if not allowed:
        return None
    return _assertion_options(rp_id, _issue(digest, "sign_in", origin), allowed)


def verify_sign_in(request: Request, user_id: int, digest: str, credential: dict) -> None:
    rp_id, origin = _rp(request)
    challenge = _take(digest, "sign_in", origin)
    try:
        _verify_assertion(user_id, credential, challenge, rp_id, origin, sign_in=True)
    except Exception as e:
        log.warning("пользователь %d: ключ входа не подошёл (%s)", user_id, type(e).__name__)
        raise HTTPException(403, {"code": "passkey", "message": "Ключ не подтвердил вход"}) from None


@router.post("/lock/open", status_code=204)
async def open_with_passkey(body: Answer, request: Request):
    """Пауза пароля passkey не касается. Любой отказ — один ответ, seen не меняется."""
    uid = request.state.user.id
    rp_id, origin = _rp(request)
    challenge = _take(request.state.digest, "open", origin)
    try:
        _verify_assertion(uid, body.credential, challenge, rp_id, origin)
    except Exception as e:       # ответ устройства — данные клиента: любой сбой разбора — отказ, а не 500
        log.warning("пользователь %d: ключ не подошёл (%s)", uid, type(e).__name__)
        _journal(request, "unlock_fail", "passkey")
        raise HTTPException(403, REFUSED_OPEN) from None
    _unlocked(request, clock.NOW())
    _forget_code(request)
    _journal(request, "unlock", "passkey")
    log.info("пользователь %d: открыто (passkey)", uid)
    return Response(status_code=204)
