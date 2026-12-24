"""Разрешённые поля снимка компьютера: без произвольных данных из ответа моста."""

import ipaddress
import re

from studio_native import core


LEGACY_AGENTS = ('codex', 'claude', 'opencode', 'deepseek')
AGENT_SOFTWARE = (*LEGACY_AGENTS, 'antigravity', 'pi')
SOFTWARE = (*AGENT_SOFTWARE, 'vscode', 'vscode-insiders')
SOURCES = ('npm', 'vscode', 'vscode_insiders', 'native', 'sdk', 'homebrew', 'desktop', 'store', 'python', 'winget')
INSTALLATION = re.compile(r'[0-9a-f]{24}')
UPDATE_FAILURES = ('license', 'manager', 'files_in_use', 'access_denied', 'timeout', 'installer',
                   'installation', 'verification', 'internal')


def software(data, *, inventory=True):
    """Фиксированные программы, версии и коды; без путей и вывода установщиков."""
    return core.software(data, SOFTWARE if inventory else LEGACY_AGENTS, SOFTWARE, AGENT_SOFTWARE, SOURCES, UPDATE_FAILURES)


CHECKS = ('git', 'claude', 'codex', 'opencode', 'deepseek', 'antigravity', 'pi', 'projects', 'home', 'link', 'desktop', 'disk')
LOG_LINES = 200
LOG_LINE_MAX = 2000


def self_check(data):
    """Самопроверка моста: известные пункты, состояние, короткий код, версия и числа — без путей и текстов."""
    return core.self_check(data, CHECKS)


def log_lines(data):
    """Хвост `agent.log` (мост уже маскирует пути): строки, не больше `LOG_LINES`, без управляющих знаков."""
    return core.log_lines(data, LOG_LINES, LOG_LINE_MAX)


def _ip(value, *, external=False):
    if not isinstance(value, str) or len(value) > 80:
        return None
    try:
        address = ipaddress.ip_address(value)
    except ValueError:
        return None
    if external and not address.is_global:
        return None
    return str(address)


def clean(data, *, connection_ip=None):
    result = core.computer_snapshot(data)
    result["external_ip"] = _ip(data.get("external_ip"), external=True) or _ip(connection_ip, external=True)
    rows = data.get("internal_ips")
    result["internal_ips"] = list(dict.fromkeys(ip for v in (rows[:128] if isinstance(rows, list) else [])
                                               if (ip := _ip(v))))
    return result
