"""Разрешённые поля снимка компьютера: без произвольных данных из ответа моста."""

import ipaddress
import math
import re


LEGACY_AGENTS = ('codex', 'claude', 'opencode', 'deepseek')
AGENT_SOFTWARE = (*LEGACY_AGENTS, 'antigravity', 'pi')
SOFTWARE = (*AGENT_SOFTWARE, 'vscode', 'vscode-insiders')
SOURCES = ('npm', 'vscode', 'vscode_insiders', 'native', 'sdk', 'homebrew', 'desktop', 'store', 'python', 'winget')
INSTALLATION = re.compile(r'[0-9a-f]{24}')
UPDATE_FAILURES = ('license', 'manager', 'files_in_use', 'access_denied', 'timeout', 'installer',
                   'installation', 'verification', 'internal')


def software(data, *, inventory=True):
    """Фиксированные программы, версии и коды; без путей и вывода установщиков."""
    def version(value):
        return value if isinstance(value, str) and re.fullmatch(
            r'[0-9]{1,6}(?:\.[0-9]{1,6}){2,3}(?:-[A-Za-z0-9][A-Za-z0-9.-]{0,48})?', value) else None

    def fields(item):
        return {'installed': item.get('installed') is True, 'version': version(item.get('version')),
            'cli_version': version(item.get('cli_version')), 'latest': version(item.get('latest')),
            'source': item.get('source') if item.get('source') in SOURCES else None,
            'update_available': item.get('update_available') is True, 'can_update': item.get('can_update') is True,
            'reason': item.get('reason') if item.get('reason') in ('not_installed', 'bridge', 'manager', 'manual',
                                                                  'check', 'node', 'unusable', 'license') else None}

    items, seen = [], set()
    for item in data.get('items', [])[:len(SOFTWARE)] if isinstance(data.get('items'), list) else []:
        if not isinstance(item, dict) or item.get('id') not in (SOFTWARE if inventory else LEGACY_AGENTS) or item['id'] in seen:
            continue
        seen.add(item['id'])
        variants = {}
        for variant in item['installations'][:12] if isinstance(item.get('installations'), list) else []:
            key = variant.get('installation') if isinstance(variant, dict) else None
            if isinstance(key, str) and INSTALLATION.fullmatch(key):
                variants.setdefault(key, {**fields(variant), 'installation': key,
                    'used': variant.get('used') is True, 'desktop': variant.get('desktop') is True})
        items.append({'id': item['id'], **fields(item), **({'installations': list(variants.values())} if variants else {})})
    update = data.get('update') if isinstance(data.get('update'), dict) else {}
    results = update.get('results') if isinstance(update.get('results'), dict) else {}
    details = []
    for row in update['details'][:12 * len(AGENT_SOFTWARE)] if isinstance(update.get('details'), list) else []:
        if not isinstance(row, dict) or row.get('tool') not in SOFTWARE or row.get('source') not in SOURCES:
            continue
        if row.get('state') not in ('updated', 'current', 'pending', 'error'):
            continue
        detail = {key: row[key] for key in ('tool', 'source', 'state')}
        key, reason, code = row.get('installation'), row.get('reason'), row.get('code')
        if isinstance(key, str) and INSTALLATION.fullmatch(key):
            detail['installation'] = key
        if row['state'] == 'error' and reason in UPDATE_FAILURES:
            detail['reason'] = reason
        if row['state'] == 'error' and type(code) is int and 0 <= code <= 0xFFFFFFFF:
            detail['code'] = code
        details.append(detail)
    return {'items': items, 'update': {
        'tool': update.get('tool') if update.get('tool') in (*SOFTWARE, 'all') else None,
        'state': update.get('state') if update.get('state') in (
            'idle', 'waiting', 'updating', 'done', 'error', 'cancelled') else 'error',
        **({'installation': key} if isinstance(key := update.get('installation'), str) and INSTALLATION.fullmatch(key) else {}),
        **({'details': details} if details else {}),
        **({'results': {tool: results[tool] for tool in AGENT_SOFTWARE
                        if results.get(tool) in ('done', 'error')}} if update.get('tool') == 'all' else {})}}


CHECKS = ('git', 'claude', 'codex', 'opencode', 'deepseek', 'antigravity', 'pi', 'projects', 'home', 'link', 'desktop', 'disk')
LOG_LINES = 200
LOG_LINE_MAX = 2000


def self_check(data):
    """Самопроверка моста: известные пункты, состояние, короткий код, версия и числа — без путей и текстов."""
    items, seen = [], set()
    for item in data.get('items', [])[:len(CHECKS)] if isinstance(data.get('items'), list) else []:
        if not isinstance(item, dict) or item.get('id') not in CHECKS or item['id'] in seen:
            continue
        seen.add(item['id'])
        code, version = item.get('code'), item.get('version')
        items.append({'id': item['id'],
                      'state': item.get('state') if item.get('state') in ('ok', 'warn', 'fail', 'off') else 'fail',
                      'code': code if isinstance(code, str) and re.fullmatch(r'[a-z_]{1,24}', code) else None,
                      'version': version if isinstance(version, str) and re.fullmatch(
                          r'[0-9]{1,6}(?:\.[0-9]{1,6}){1,3}', version) else None,
                      'login': item.get('login') if item.get('login') in ('yes', 'no', 'unknown') else None,
                      **{key: _number(item.get(key)) for key in ('count', 'total', 'free')}})
    stamp = data.get('checked_at')
    return {'items': items,
            'checked_at': stamp if type(stamp) in (int, float) and math.isfinite(stamp) and stamp >= 0 else None}


def log_lines(data):
    """Хвост `agent.log` (мост уже маскирует пути): строки, не больше `LOG_LINES`, без управляющих знаков."""
    lines = data.get('lines')
    return {'lines': [''.join(c for c in line if c >= ' ' and c != '\x7f' or c == '\t')[:LOG_LINE_MAX]
                      for line in (lines[-LOG_LINES:] if isinstance(lines, list) else []) if isinstance(line, str)]}


def _text(value, maximum=512):
    return value if isinstance(value, str) and 0 < len(value) <= maximum and not any(
        ord(c) < 32 or ord(c) == 127 for c in value) else None


def _number(value):
    return value if type(value) is int and 0 <= value <= 2**63 - 1 else None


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
    def rows(key, limit):
        value = data.get(key)
        return value[:limit] if isinstance(value, list) else []

    memory = data.get("memory")
    if isinstance(memory, dict):
        total, available, used = (_number(memory.get(k)) for k in ("total", "available", "used"))
        memory = {"total": total, "available": available, "used": used} if (
            total is not None and total > 0 and available is not None and used is not None
            and used + available == total) else None
    else:
        memory = None
    disks = []
    for disk in rows("disks", 64):
        if not isinstance(disk, dict) or not (path := _text(disk.get("path"), 4096)):
            continue
        total, free = _number(disk.get("total")), _number(disk.get("free"))
        disks.append({"path": path, "total": total,
                      "free": free if total is not None and free is not None and free <= total else None})
    stamp = data.get("checked_at")
    return {"hostname": _text(data.get("hostname")), "username": _text(data.get("username")),
            "os": _text(data.get("os")), "external_ip": (_ip(data.get("external_ip"), external=True)
                                                          or _ip(connection_ip, external=True)),
            "internal_ips": list(dict.fromkeys(ip for value in rows("internal_ips", 128) if (ip := _ip(value)))),
            "memory": memory, "disks": disks,
            "projects_roots": list(dict.fromkeys(path for value in rows("projects_roots", 64)
                                                if (path := _text(value, 4096)))),
            "checked_at": stamp if type(stamp) in (int, float) and math.isfinite(stamp) and stamp >= 0 else None}
