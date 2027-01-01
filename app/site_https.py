"""Настройки HTTPS. Закрытый ключ передаётся только в локальную службу Apache."""
import asyncio
from pathlib import Path
from typing import Literal

from fastapi import HTTPException, Request
from pydantic import BaseModel, Field

import auth
import security
import state
from studio_native import core, execute


HOST_DIR = Path("/var/lib/studio-https")
LIMIT = 256 * 1024
MESSAGES = {
    "domain": "Введите доменное имя без схемы, порта и пути.",
    "certificate": "Проверьте формат файлов сертификата и цепочки.",
    "key": "Выберите закрытый ключ без пароля, соответствующий сертификату.",
    "hostname": "Сертификат не покрывает указанное доменное имя.",
    "expired": "Проверьте срок действия сертификата и его цепочки.",
    "chain": "Цепочка сертификатов не соответствует сертификату сайта.",
    "apply": "Не удалось применить сертификат. Проверьте конфигурацию HTTPS на сервере.",
    "busy": "HTTPS уже настраивается. Повторите через несколько секунд.",
    "unavailable": "Служба настройки HTTPS недоступна. Проверьте текущий адрес через несколько секунд.",
}


class Clear(BaseModel, extra="forbid"):
    action: Literal["clear"]
    password: str = Field(max_length=security.PASSWORD_MAX)


class Upload(BaseModel):
    domain: str = Field(min_length=1, max_length=253)
    certificate: str = Field(min_length=1)
    key: str = Field(min_length=1)
    chain: str = ""
    password: str = Field(max_length=security.PASSWORD_MAX)


status = core.studio_https_status
origin = core.studio_https_origin
settings = core.studio_https_settings


async def _apply(payload):
    return await execute(core.studio_apply_https(payload))


async def apply(request: Request):
    return await execute(core.admin_submit_https(request))
