"""Краткое описание браузера сессии. Полный User-Agent не сохраняется и в журнал не попадает.

Это подсказки для владельца, не удостоверение устройства: браузер может скрыть модель или версию ОС.
Имя сессии задаётся отдельно владельцем; сведения не участвуют в проверке доступа.
"""
import ipaddress

import state
from studio_native import core

def describe(user_agent: str | None) -> tuple[str | None, str | None, str | None]:
    """Браузер, ОС, доступная модель. Неизвестное — None, исходная строка не возвращается."""
    return core.session_device(user_agent)


def remember(digest: str, user_agent: str | None, ip: str, device: str | None = None) -> None:
    """Вход и heartbeat обновляют только собственную строку. Неизменившаяся строка не переписывается."""
    try:
        address = str(ipaddress.ip_address(ip))
    except ValueError:
        address = None
    core.session_remember(state.DB, digest, user_agent, address, device)
