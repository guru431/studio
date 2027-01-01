"""Блокировка приложения/разделов: отметки активности, «заперто»,
отпирание паролем учётки, passkey и PIN, ключи учётки, PIN учётки, включение и выключение.

Признак «заперто» проверяет auth.guard по общему таймеру lock_policy; запертая сессия делает только запросы
auth.SCREEN_LOCK_PATHS. Сессия запроса — request.state.digest. Passkey: RP ID — хост STUDIO_ORIGIN,
проверка ответов — библиотекой webauthn (origin, RP ID, вызов, UV, подпись, счётчик). PIN (спека
2026-10-28-studio-lock-pin): 4–8 цифр ASCII, хеш users.pin_hash (scrypt, как пароль); задать и сменить —
с паролем учётки, убрать — без. Заперлась сессия (`lock/now`) или отперлась — `bridge.forget` закрывает
потоки и кэши сессии, сохраняя трёхчасовой срок PIN компьютеров; запертая сессия к ним не допускается.
Журнал — только события с id: credential id, открытый ключ,
вызов, ответы устройства, пароль, PIN и его хеш туда не пишутся."""
import logging
import secrets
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
import state
from studio_native import core, execute

PASSWORD_MAX = 1024
PIN_FAILS = 10                   # неверные PIN подряд на учётку — дальше только пароль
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
        return core.lock_sections(value, lock_policy.SECTIONS)

    @field_validator("timeout")
    @classmethod
    def valid_timeout(cls, value):
        return core.session_lock_timeout(value)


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


#: seen — срок отпирания (запирание обнуляет); active — последняя активность для списка сессий.
_seen = core.lock_mark_seen
_unlocked = core.lock_mark_open
_journal = core.lock_record_event
_forget_code = core.lock_forget_workspace

#: (RP ID, origin): хост и адрес одного из разрешённых доменов Studio.
_rp = core.lock_relying_party

#: Новый вызов сессии (прежний того же вида заменяется). Заодно забыть просроченные: иначе вызовы
#: закрытых сессий лежали бы до перезапуска.
_issue = core.lock_issue_challenge

#: Вызов одноразовый: взятие удаляет; старше CHALLENGE_SEC — вызова нет.
_take = core.lock_take_challenge


def _handle(key_id: str) -> str:
    """id ключа в API — хеш credential id: DELETE несёт его строкой запроса, а её пишет журнал Apache."""
    return core.sha256_hex(key_id.encode())[:16]


_descriptors = core.lock_key_descriptors


# ---- отметки, «заперто», пароль ----------------------------------------------

#: Только «заперто ли», «есть ли ключи», CSRF (без него не отправить отпирание), задан ли PIN и
#: сколько попыток PIN осталось — профиля нет.
snapshot = core.lock_state_view


@router.get("/lock")
async def lock_state(request: Request, section: str | None = None):
    return snapshot(request.state.user.id, request.state.digest, request.state.csrf, section)


@router.post("/lock/alive")
async def alive(body: Alive, request: Request):
    """Только явная активность продлевает доступ; истёкший доступ отметка не открывает.
    Прежняя отметка mobile сохраняется для совместимости с откатом, на область защиты не влияет.
    `locked` — заперт показанный раздел, `expired` — срок защиты истёк: открытый раздел страница не запирает, но
    забывает из памяти данные защищённых («В работе», «Поиск» — lock.js `studio-sections-locked`)."""
    return core.lock_heartbeat(request, body)


@router.post("/lock/now", status_code=204)
async def lock_now(request: Request):
    """Таймер страницы истёк: запереть доступ выбранной политикой, сохраняя срок PIN компьютера."""
    core.screen_lock_now(request)
    return Response(status_code=204)


@router.post("/lock/password", status_code=204)
async def open_with_password(body: Password, request: Request):
    await execute(core.screen_password(request, request.state.user.id, body))
    return Response(status_code=204)


@router.post("/lock/pin", status_code=204)
async def open_with_pin(body: Pin, request: Request):
    """Счёт неверных PIN — один на учётку (все её сессии). Попытка сначала занимает место в счёте одним
    UPDATE и лишь потом считает scrypt: пачка параллельных запросов не проверит больше PIN_FAILS PIN.
    Верный засчитывается, только если хеш после scrypt тот же (PIN не сменили и не убрали). Не 4–8 цифр —
    неверный PIN с тратой попытки: формат ничего не подсказывает. Пауза пароля PIN не касается."""
    await execute(core.screen_check_pin(request, request.state.user.id, body.pin))
    return Response(status_code=204)


@router.post("/me/screen-lock")
async def set_screen_lock(body: ScreenLock, request: Request):
    """Включить — без пароля; выключить и перенастроить включённую защиту — с паролем учётки.
    Запертой сессии путь не открыт (guard)."""
    return await execute(core.screen_protect(request, request.state.user.id, body))


# ---- PIN учётки --------------------------------------------------------------

@router.put("/me/pin")
async def set_pin(body: NewPin, request: Request):
    """Задать или сменить — только с паролем учётки (сначала формат: он паузу пароля не тратит). Счёт
    неверных PIN не трогается: новый PIN не возвращает истраченные попытки. Запертой сессии путь не
    открыт (guard)."""
    return await execute(core.screen_save_pin(request, request.state.user.id, body))


@router.delete("/me/pin", status_code=204)
async def delete_pin(request: Request):
    """Без пароля: доступа удаление не даёт, отпирать тогда — паролем или passkey."""
    core.screen_remove_credential(request, None)
    return Response(status_code=204)


# ---- ключи passkey -----------------------------------------------------------

@router.post("/passkeys/options")
async def passkey_options(body: KeyPassword, request: Request):
    """Варианты создания ключа — только с паролем учётки: иначе получивший телефон открытым на минуту
    добавил бы свой. user.name — логин (его покажут «Пароли» iPhone), дескриптор — не логин и не имя."""
    return await execute(core.lock_registration_options(request, body))


@router.post("/passkeys", status_code=201)
async def add_passkey(body: NewKey, request: Request):
    return core.screen_add_key(request, body)


@router.get("/passkeys")
async def list_passkeys(request: Request):
    return core.screen_passkeys(state.DB, request.state.user.id, _handle)


@router.delete("/passkeys/{key_id}", status_code=204)
async def delete_passkey(key_id: str, request: Request):
    """Без пароля (и последний тоже): доступа удаление не даёт, отпирать тогда — паролем."""
    core.screen_remove_credential(request, key_id)
    return Response(status_code=204)


# ---- отпирание passkey -------------------------------------------------------

@router.post("/lock/challenge")
async def lock_challenge(request: Request):
    """Варианты входа: ключи учётки, проверка пользователя (Face ID, отпечаток, код устройства) обязательна."""
    return core.screen_key_challenge(request, None)


_assertion_options = core.lock_assertion_options


def sign_in_options(request: Request, user_id: int, digest: str) -> dict | None:
    return core.screen_key_challenge(request, (user_id, digest))


def verify_sign_in(request: Request, user_id: int, digest: str, credential: dict) -> None:
    core.screen_answer_key(request, credential, (user_id, digest))


@router.post("/lock/open", status_code=204)
async def open_with_passkey(body: Answer, request: Request):
    """Пауза пароля passkey не касается. Любой отказ — один ответ, seen не меняется."""
    core.screen_answer_key(request, body.credential, None)
    return Response(status_code=204)
