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
    browser, os, model = describe(user_agent)
    try:
        address = str(ipaddress.ip_address(ip))
    except ValueError:
        address = None
    # Пустые заголовки старого клиента не стирают уже известные сведения.
    state.DB.execute(
        "UPDATE sessions SET browser = COALESCE(?, browser), os = COALESCE(?, os),"
        " model = COALESCE(?, model), ip = COALESCE(?, ip), device = COALESCE(?, device) WHERE digest = ? AND"
        " (browser IS NOT COALESCE(?, browser) OR os IS NOT COALESCE(?, os)"
        " OR model IS NOT COALESCE(?, model) OR ip IS NOT COALESCE(?, ip) OR device IS NOT COALESCE(?, device))",
        (browser, os, model, address, device, digest, browser, os, model, address, device))
