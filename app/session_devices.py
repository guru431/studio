"""Краткое описание браузера сессии. Полный User-Agent не сохраняется и в журнал не попадает.

Это подсказки для владельца, не удостоверение устройства: браузер может скрыть модель или версию ОС.
Имя сессии задаётся отдельно владельцем; сведения не участвуют в проверке доступа.
"""
import ipaddress

import state
from studio_native import core

describe = core.session_device


def remember(digest: str, user_agent: str | None, ip: str, device: str | None = None) -> None:
    """Вход и heartbeat обновляют только собственную строку. Неизменившаяся строка не переписывается."""
    core.service_session_device(state.DB, digest, user_agent, ip, device, ipaddress.ip_address)
