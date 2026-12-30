"""Уведомления ntfy на устройство: подписка сессии, адрес из allowlist, токен только шифром.

Язык уведомлений устройства (`ntfy_devices.lang`, `push_subs.lang`) — язык интерфейса его страницы; помощники
языка общие для обоих каналов: push импортирует этот модуль, а не наоборот."""
import logging
from types import SimpleNamespace
from typing import Literal

import httpx
from cryptography.fernet import InvalidToken
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import Response
from pydantic import BaseModel, Field, StrictBool

import clock
import security
import state
from studio_native import core, execute

DEFAULT_SERVER = "https://psh.example.net"
#: языки уведомлений — языки интерфейса (static/i18n.js); первый — умолчание строк до шага 51 и прежнего кода
LANGS = ("ru", "en")
Lang = Literal["ru", "en"]
#: заголовок служебных уведомлений и заданий разделов
STUDIO = {"ru": "Студия", "en": "Studio"}
TEST_NOTICE = {"ru": "Проверка уведомлений Studio: ntfy подключён", "en": "Studio notification test: ntfy connected"}
log = logging.getLogger("studio")
router = APIRouter(prefix="/api/me/ntfy")


class Settings(BaseModel):
    server: str = Field(min_length=1, max_length=512)
    topic: str = Field(pattern=r"^[-_A-Za-z0-9]{1,64}$")
    enabled: StrictBool
    token: str | None = Field(None, max_length=512, pattern=r"^[!-~]*$")
    lang: Lang | None = None             # язык интерфейса устройства; нет — прежний язык сессии (`session_lang`)


def pick(text: str | dict[str, str], lang: str) -> str:
    """Текст уведомления на языке устройства: строка — одна на все языки, словарь — по языку (нет — русский).
    Пользовательские имена (компьютер, проект) входят в текст как есть, без перевода."""
    return core.notice_text(text, lang, LANGS[0])


def session_lang(digest: str) -> str:
    """Язык, когда страница его не прислала (служебный работник, вкладка прежней выкладки): уже сохранённый у ntfy
    или push этой сессии, иначе русский."""
    return core.notify_language(state.DB, digest, LANGS[0])


def set_session_lang(digest: str, lang: str) -> None:
    """Язык интерфейса устройства сменился — уведомления сессии на нём (`PATCH /api/me` `notify_lang`)."""
    core.notify_set_language(state.DB, digest, lang)


def check_server(value: str) -> str:
    # push загружается раньше connections: upstream нужен только при обращении, не при импорте.
    import upstream

    try:
        url = core.ntfy_server(value, httpx.URL, upstream.is_allowed)
    except (httpx.InvalidURL, UnicodeError, ValueError):
        url = None
    if url is None:
        raise HTTPException(422, {"code": "ntfy_server", "message": "укажите HTTPS-сервер ntfy из списка администратора, без пути"})
    return url


def settings(user_id: int, digest: str) -> dict:
    return core.notify_device(state.DB, user_id, digest, DEFAULT_SERVER)


def save(user_id: int, digest: str, body: Settings) -> dict:
    updated = core.ntfy_save_device(state.DB, user_id, digest, body, clock.NOW(), DEFAULT_SERVER,
                                    (check_server, security.encrypt, session_lang))
    if updated is None:
        raise HTTPException(401, {"code": "login", "message": "сессия завершена"})
    log.info("пользователь %d: настройки ntfy сохранены", user_id)
    return updated


async def _send(row, body: str | dict[str, str], href: str, title: str | dict[str, str]) -> None:
    await execute(core.ntfy_send(row, body, href, title))


async def notify(user_id: int, body: str | dict[str, str], href: str, *, title: str | dict[str, str], test: bool = False,
                 digest: str | None = None, skip: frozenset[str] = frozenset()) -> None:
    """`body` и `title` — строка или {язык: текст}: каждому устройству — на его `lang`. `skip` — сессии, которым не
    слать (страница на экране, `push.on_screen`)."""
    await execute(core.ntfy_notify(user_id, body, href, title, test, digest, skip))


@router.get("")
async def get_settings(request: Request):
    return settings(request.state.user.id, request.state.digest)


@router.put("")
async def put_settings(body: Settings, request: Request):
    return save(request.state.user.id, request.state.digest, body)


@router.delete("", status_code=204)
async def delete_settings(request: Request):
    core.notify_disconnect(state.DB, request.state.user.id, request.state.digest)
    return Response(status_code=204)


@router.post("/test", status_code=204)
async def test_settings(request: Request):
    await notify(request.state.user.id, TEST_NOTICE, "settings/notifications",
                 title=STUDIO, test=True, digest=request.state.digest)
    return Response(status_code=204)
