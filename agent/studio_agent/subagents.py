"""Просмотр штатных дочерних сессий Claude без управления их исполнением."""

import functools

import claude_agent_sdk
from claude_agent_sdk._internal.sessions import _collect_agent_files, _resolve_subagents_dir

from . import limits, sessions
from .native import core
from .errors import Refused

TAIL_BYTES = 32 * 1024


@functools.lru_cache(maxsize=256)
def _metrics(path, stamp, size):
    """Читаем числовые поля, расход одного ответа учитываем один раз даже при нескольких блоках."""
    try:
        with path.open("rb") as stream:
            data = stream.read(limits.HISTORY_BUDGET + 1)
    except OSError:
        return {}
    complete = len(data) <= limits.HISTORY_BUDGET
    result = core.claude_child_metrics(data[:limits.HISTORY_BUDGET].splitlines(), complete)
    if "ended_at" in result and _tail_status(path, stamp, size) != "completed":
        del result["ended_at"], result["duration_ms"]
    return result


@functools.lru_cache(maxsize=512)
def _tail_status(path, stamp, size):
    """Последняя законченная реплика агента — подтверждение конца; неполный хвост не угадываем."""
    try:
        with path.open("rb") as stream:
            start = max(0, size - TAIL_BYTES)
            stream.seek(start)
            lines = stream.read(TAIL_BYTES).splitlines()
        return core.claude_tail(lines, bool(start))
    except OSError:
        pass
    return "unknown"


def _transcript_statuses(project, chat, members):
    """Только файлы уже проверенных SDK детей, внутри их каталога; ключ кэша — mtime и размер."""
    if not members:
        return {}
    base = _resolve_subagents_dir(chat, str(project))
    if base is None:
        return {}
    result = {}
    try:
        root = base.resolve()
        for child, path in _collect_agent_files(base):
            if child not in members or not path.resolve().is_relative_to(root):
                continue
            try:
                stamp = path.stat()
                result[child] = _tail_status(path, stamp.st_mtime_ns, stamp.st_size)
            except OSError:
                continue
    except OSError:
        pass
    return result


def list_children(project, chat, *, choices=None, live=()):
    if not live and not sessions.exists(project, chat):
        raise Refused("not_found", "Сессия не найдена")
    details = choices.details(chat) if choices is not None else {}
    members = claude_agent_sdk.list_subagents(chat, directory=str(project))
    rows = core.claude_children(members, details, live)
    unfinished = {aid for aid, row in rows.items() if row["status"] != "running"}
    for aid, status in _transcript_statuses(project, chat, unfinished).items():
        if status == "completed":
            rows[aid]["status"] = status
    base = _resolve_subagents_dir(chat, str(project)) if rows else None
    if base is not None:
        try:
            root = base.resolve()
            for aid, path in _collect_agent_files(base):
                try:
                    if aid not in rows or not path.resolve().is_relative_to(root):
                        continue
                    stamp = path.stat()
                    observed = _metrics(path, stamp.st_mtime_ns, stamp.st_size)
                except OSError:
                    continue
                # Lifecycle знает длительность точнее, чем интервал между первой и последней записью.
                for key, value in observed.items():
                    if key == "total_tokens":
                        rows[aid][key] = max(rows[aid].get(key, 0), value)
                    else:
                        rows[aid].setdefault(key, value)
        except OSError:
            pass
    return {"items": list(rows.values())}


def history(project, chat, child):
    if child not in {row["id"] for row in list_children(project, chat)["items"]}:
        raise Refused("not_found", "Подзадача не принадлежит этому чату")
    raw = claude_agent_sdk.get_subagent_messages(chat, child, directory=str(project), limit=200)
    normalized = sessions.normalize(raw, include_subagents=True)
    page = sessions.fit(normalized)
    return {"items": page, "complete": len(raw) < 200 and len(page) == len(normalized)}
