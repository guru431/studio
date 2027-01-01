"""Приглашения, восстановление пароля, подтверждённая почта и дополнительные коды входа.

Публичные секреты передаются телами JSON. В базе — хеши токенов; код браузерного входа
дополнительно требует секретную HttpOnly cookie того же браузера.
"""
import hmac
import logging
import secrets
from datetime import datetime
from zoneinfo import ZoneInfo

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Request
from fastapi.responses import HTMLResponse, Response
from pydantic import BaseModel, Field, field_validator

import account_mail
import auth
import clock
import db
import security
import security_log
import state
from studio_native import core, execute

log = logging.getLogger("studio")
router = APIRouter()
CHALLENGE_COOKIE = "__Host-studio_email"
INVITE_SEC = 2 * 86400
RESET_SEC = 1800
CODE_SEC = 600
CODE_ATTEMPTS = 5
SMTP_TEST_SEC = 60
#: письмо о входе: вида устройства, браузера и адреса нет среди входов журнала безопасности за столько секунд
LOGIN_NOTICE_SEC = 180 * 86400
PUBLIC_HEADERS = {"Cache-Control": "no-store", "Referrer-Policy": "no-referrer", "X-Robots-Tag": "noindex"}
EMAIL_PATHS = frozenset({"/api/me", "/api/me/email", "/api/me/email/confirm"})


class BadEmail(ValueError):
    """Отказ `email_address`: main.invalid_request отдаёт его слова (свои, без присланного), а не общие."""


BAD_EMAIL = "Укажите корректный адрес электронной почты"


def email_address(value: str) -> str:
    return core.mail_checked_address(value)


class InviteIn(BaseModel):
    email: str = Field(max_length=254)
    comment: str = Field(default="", max_length=1000)
    is_admin: bool = False
    #: пароль администратора — приглашение без письма, ссылка в ответе (почта не настроена или не дошла)
    password: str | None = Field(default=None, max_length=security.PASSWORD_MAX)

    _email = field_validator("email")(email_address)


class CommentIn(BaseModel):
    comment: str = Field(max_length=1000)


class PasswordIn(BaseModel):
    password: str = Field(max_length=security.PASSWORD_MAX)


class EmailIn(BaseModel):
    email: str = Field(max_length=254)
    password: str = Field(max_length=security.PASSWORD_MAX)

    _email = field_validator("email")(email_address)


class CodesIn(BaseModel):
    enabled: bool
    password: str = Field(max_length=security.PASSWORD_MAX)


class NoticeIn(BaseModel):
    enabled: bool


has_email = core.mail_has_address


LIMITS_PRUNED_AT = float("-inf")


#: Попытка резервируется до await; паузы переживают перезапуск службы.
throttle = core.mail_throttle

#: Вернуть попытку `throttle`: письмо не ушло (отказ SMTP) — пауза не копится, пока почта лежит.
refund = core.mail_return_attempt
limit_recipients = core.mail_recipient_limits

#: Ненастроенная почта — отказ до пауз (как у приглашений): попытка не тратится. Слова — общие, как у `send`.
mail_ready = core.mail_require_transport
new_token = core.mail_new_token


def invalid_token() -> HTTPException:
    return HTTPException(400, {"code": "expired", "message": "Ссылка или код недействительны. Запросите новые."})


token_row = core.mail_token_row
delete_token = core.mail_delete_token

#: Возвращает оставшееся число попыток после атомарного списания одной.
reserve_code_attempt = core.mail_use_attempt


async def public_data(request: Request) -> dict:
    return await execute(core.mail_public_form(request))


link = core.mail_account_link
mail_link = core.mail_current_link


async def login_code(uid: int, request: Request, next_: str, kind: str = "login") -> str:
    return await execute(core.mail_login_code(uid, request, next_, kind))


_verify_code = core.mail_confirm_code
check_code = core.mail_check_login_code
bridge_code = core.mail_check_bridge_code


@router.api_route("/account/{screen}", methods=["GET", "HEAD"])
async def account_page(screen: str):
    return core.mail_account_page(screen)


invitation = core.mail_invitation_info


@router.get("/api/admin/invitations", dependencies=[Depends(auth.require_admin)])
async def invitations():
    return core.mail_list_invites()


@router.post("/api/admin/invitations", status_code=201)
async def invite(body: InviteIn, request: Request, admin: auth.User = Depends(auth.require_admin)):
    manual, item = await execute(core.mail_invite(request, body, admin.id))
    if not manual:
        return item
    return Response(core.json_encode(item), status_code=201, media_type="application/json",
                    headers={"Cache-Control": "no-store"})


#: Ссылка приглашения и, если задан, та же на другой адрес — для письма и для показа администратору.
invite_links = core.mail_invitation_links


@router.post("/api/admin/smtp/test")
async def smtp_test(admin: auth.User = Depends(auth.require_admin)):
    """Тестовое письмо — только на подтверждённый адрес самого администратора, не чаще раза в SMTP_TEST_SEC."""
    return await execute(core.mail_test_smtp(admin.id))


@router.patch("/api/admin/invitations/{iid}", dependencies=[Depends(auth.require_admin)])
async def comment(iid: str, body: CommentIn):
    return core.mail_edit_invite(iid, body)


@router.delete("/api/admin/invitations/{iid}", dependencies=[Depends(auth.require_admin)], status_code=204)
async def revoke(iid: str):
    """Ожидающее приглашение отзывается (ссылка гаснет, строка — «Отозвано»); отозванное, просроченное,
    неотправленное и принятое удалённой учёткой — удаляется вместе с адресом и комментарием. Живой учётки — 409."""
    core.mail_revoke_invite(iid)
    return Response(status_code=204)


@router.post("/api/admin/invitations/{iid}/link")
async def show_link(iid: str, body: PasswordIn, request: Request, admin: auth.User = Depends(auth.require_admin)):
    """«Показать ссылку»: письмо не дошло (спам, сбой SMTP) — администратор передаёт ссылку сам. Только с его паролем
    (`auth.confirm_password`); каждый показ выпускает новую ссылку со сроком письма, прежняя гаснет, в базе — хеш.
    Ответ — один раз и `no-store`; в журнал безопасности администратора — `invite_link` без адреса и ссылки. Почту
    учётки, принявшей такую ссылку, подтвердил не ящик, а администратор: `invitations.manual` → `invite_accept` admin."""
    result = await execute(core.mail_show_invitation(request, admin.id, iid, body))
    return Response(core.json_encode(result), media_type="application/json", headers={"Cache-Control": "no-store"})


#: Ожидающие приглашения держатся на правах пригласившего: разжалование, отключение и удаление их отзывают.
revoke_invited_by = core.mail_revoke_by
invite_row = core.mail_invitation_row


@router.post("/account/invite/check")
async def check_invite(request: Request):
    return await execute(core.mail_check_link(request, True))


@router.post("/account/invite/accept", status_code=201)
async def accept_invite(request: Request):
    return await execute(core.mail_set_password(request, True))


async def recovery_mail(token: str, email: str, origin: str | None, *, admin: bool = False) -> None:
    await execute(core.mail_send_recovery(token, email, origin, admin))


@router.post("/account/forgot")
async def forgot(request: Request, tasks: BackgroundTasks):
    return await execute(core.mail_forgot_password(request, tasks))


@router.post("/account/reset/check")
async def check_reset(request: Request):
    """Ссылка восстановления жива? — до того, как человек дважды наберёт новый пароль (как `check_invite`)."""
    return await execute(core.mail_check_link(request, False))


@router.post("/account/reset")
async def reset(request: Request):
    return await execute(core.mail_set_password(request, False))


@router.post("/account/code")
async def complete_login(request: Request):
    return await execute(core.mail_complete_login(request))


finish_challenge = core.mail_end_challenge


def challenge_cookie(response: Response, token: str) -> None:
    response.set_cookie(CHALLENGE_COOKIE, token, max_age=CODE_SEC, path="/", secure=True, httponly=True, samesite="lax")


@router.post("/account/code/resend")
async def resend_code(request: Request):
    """«Отправить код ещё раз»: письмо не пришло. Cookie вызова — доказательство верного пароля этого браузера; новый
    код заменяет прежний (тот гаснет), паузы — те же, что у входа (`login_code`). Вызов истёк или исчерпан — 400
    `expired`: начать вход заново."""
    return await execute(core.mail_resend_code(request))


@router.post("/api/me/email")
async def request_email(body: EmailIn, request: Request):
    return await execute(core.mail_new_address(request, request.state.user.id, body))


async def change_notice(uid: int, email: str) -> None:
    """Прежнему адресу — без нового адреса и ссылок: смена почты переносит восстановление пароля."""
    await execute(core.mail_change_notice(uid, email))


@router.post("/api/me/email/confirm")
async def confirm_email(request: Request, tasks: BackgroundTasks):
    return await execute(core.mail_confirm_request(request, tasks))


@router.put("/api/me/email-codes")
async def email_codes(body: CodesIn, request: Request):
    return await execute(core.mail_codes_request(request, body))


@router.put("/api/me/login-notice")
async def set_login_notice(body: NoticeIn, request: Request):
    """«Письмо о входе с нового устройства» (по умолчанию включено)."""
    return core.mail_update_notice(request, body.enabled)


#: Слать ли письмо о входе: опция включена, почта есть и SMTP настроен (иначе молча нет), у учётки были входы за
#: LOGIN_NOTICE_SEC (самый первый вход — сам владелец), и ни один из них не совпал видом устройства, браузером без
#: версии и адресом. Входы до выпуска браузера не помнят (`detail` NULL) — совпадают с любым.
notice_due = core.mail_should_notify


async def login_notice(uid: int, when: float, device: str | None, browser: str | None, system: str | None,
                       ip: str) -> None:
    """Письмо «Новый вход в Студию»: только время, устройство, браузер и адрес — без ссылок. Отказ почты вход не
    отменяет (в журнал — id учётки и код отказа)."""
    await execute(core.mail_login_notice_send(uid, when, (device, browser, system), ip))
