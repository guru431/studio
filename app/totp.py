"""Второй фактор приложением-аутентификатором (RFC 6238) и резервные коды: вход не зависит от почты.

- TOTP своим кодом: HMAC-SHA-1, `DIGITS` цифр, шаг `STEP` с, окно ±`WINDOW` шаг; время — только `clock.NOW`.
  Принятый шаг запоминается (`users.totp_step`): тот же код (и более ранний шаг) второй раз не принимается.
- Секрет — шифром `STUDIO_DATA_KEY` (`users.totp_secret`); резервных кодов `BACKUP_COUNT`, в базе — HMAC ключом данных,
  каждый одноразовый (`totp_backup`). Если секрет нечитаем, вход и привязка моста возвращают 503.
  В действующей сессии «Защита» просит настроить приложение заново (`status` → `reenter`).
- Включение — в два шага из «Защиты»: `POST /api/me/totp/setup` с паролем выдаёт секрет, адрес `otpauth://` для QR и
  билет (секрет шифром, привязан к сессии, `SETUP_SEC`); `POST /api/me/totp` с билетом и кодом приложения включает и
  один раз отдаёт резервные коды. Выключение — паролем. Сброса в панели нет: администратор, снявший приложение и
  задавший пароль, взял бы учётку; потерянный телефон — резервные коды или оператор хоста (`manage.recover_email`).
- Вход (`/login`) у учётки с приложением после пароля ведёт на `/account/totp`: вызов — строка `email_tokens` вида
  `totp` без кода, связанная с cookie `__Host-studio_email` браузера; письма нет. Привязка моста принимает код в поле
  `code`. Паузы: вызовы — как у кода из письма (`code-user`, `code-ip`), попытки — `email_accounts.CODE_ATTEMPTS` на
  вызов и `FAILS` неудач учётки за `FAIL_SEC` по всем входам и мостам.
- Журнал — id и коды; ни секрета, ни кодов.
"""
import asyncio
import base64
import hmac
import logging
import secrets
from urllib.parse import urlsplit

from cryptography.fernet import InvalidToken
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import Response
from pydantic import BaseModel, Field

import account_mail
import auth
import clock
import email_accounts
import push
import security
import security_log
import state
from http_json import JSONResponse
from studio_native import core, execute

log = logging.getLogger("studio")
router = APIRouter()

STEP = 30
DIGITS = 6
WINDOW = 1
SECRET_BYTES = 20
BACKUP_COUNT = 10
SETUP_SEC = 600
#: неверных кодов приложения на учётку за FAIL_SEC (вход и привязка моста вместе), дальше 429 `locked`
FAILS = 5
FAIL_SEC = 900
ISSUER = "Studio"
#: резервный код — 10 знаков без похожих (0/o, 1/l/i), показывается «xxxxx-xxxxx»
BACKUP_ALPHABET = "23456789abcdefghjkmnpqrstuvwxyz"
#: неверный код после верного пароля — push владельцу (не чаще раза за FAIL_SEC, `_fail_notice`); письмо — FAIL_MAIL
FAIL_PUSH = {"ru": "Верный пароль, но неверный код приложения-аутентификатора",
             "en": "Correct password but a wrong authenticator app code"}
FAIL_MAIL = ("Студия: неверный код приложения / Studio: wrong authenticator code",
             "Для вашей учётной записи Студии ввели верный пароль, но неверный код приложения-аутентификатора."
             " Если это были не вы, смените пароль в «Настройки → Защита»; попытки видны в «Журнале безопасности».\n"
             "Someone entered the correct password for your Studio account but a wrong authenticator app code."
             " If it was not you, change your password in Settings → Security; the attempts are in the Security log.")
#: фоновые письма `_fail_notice`: ссылка держит задачу до конца
TASKS: set[asyncio.Task] = set()


class SetupIn(BaseModel):
    password: str = Field(max_length=1024)


class EnableIn(BaseModel):
    ticket: str = Field(max_length=1024)
    code: str = Field(max_length=32)


class OffIn(BaseModel):
    password: str = Field(max_length=1024)


#: HOTP (RFC 4226) для счётчика: TOTP — счётчик `unix-время // STEP`.
code_at = core.totp_code_at

#: Шаг окна ±WINDOW, чей код совпал и который новее `after` (последнего принятого), иначе None.
matching_step = core.totp_matching_step
_secret = core.totp_secret

#: 'on' | 'off' | 'reenter' (секрет есть, но ключ сервера сменился).
status = core.totp_status
enabled = core.totp_enabled


def _backup_digest(uid: int, code: str) -> str:
    """HMAC ключом данных, как код привязки моста: из копии базы без ключа код не подобрать."""
    return hmac.digest(security.derivation_seed().encode(), f"totp-backup:{uid}:{code}".encode(), "sha256").hex()


_accept = core.totp_accept

#: Код приложения или резервный код учётки. Попытка резервируется паузой до проверки, верная — возвращается;
#: неверная — `totp_fail` в журнал учётки (подробность — login | bridge). Без await: вызывающий сразу заводит
#: сессию или ключ компьютера.
verify = core.totp_verify_code

#: Неверный код бывает только после верного пароля: подбор не должен идти молча. Владельцу — push `service` и
#: письмо (почта и SMTP есть), не чаще раза за окно паузы `FAIL_SEC` (счёт — `email_limits`, переживает перезапуск);
#: без кода, адреса и ссылок — подробности в журнале безопасности.
_fail_notice = core.totp_notice

#: Вызов входа после верного пароля: токен для cookie браузера, без письма.
challenge = core.totp_challenge
is_challenge = core.totp_is_challenge

#: Строка вызова при верном коде (вызов гаснет); неверный — 400 `wrong_code` с `left`, исчерпан — `expired`.
check_challenge = core.totp_check_challenge
_passkey_login = core.totp_passkey_request


@router.post("/account/totp/passkey/options")
async def passkey_options(request: Request):
    return await execute(core.totp_login_key(request, False))


@router.post("/account/totp/passkey")
async def use_passkey(request: Request):
    return await execute(core.totp_login_key(request, True))


_uri = core.totp_uri
_clear = core.totp_clear


@router.post("/api/me/totp/setup")
async def setup(body: SetupIn, request: Request):
    result = await execute(core.totp_change(request, body, True))
    return Response(result, media_type="application/json", headers={"Cache-Control": "no-store"})


@router.post("/api/me/totp")
async def enable(body: EnableIn, request: Request):
    return Response(core.totp_enable(request, body), media_type="application/json", headers={"Cache-Control": "no-store"})


@router.post("/api/me/totp/off")
async def disable(body: OffIn, request: Request):
    return await execute(core.totp_change(request, body, False))


async def stop():
    await execute(core.service_cancel(TASKS))
