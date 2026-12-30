"""Подзадачи agy 1.6.2: ACP не передаёт связи и статусы агентов run_workflow."""

import json
import re
import sqlite3
from contextlib import closing, contextmanager
from pathlib import Path

from . import events, limits, sessions, task_metrics


ID = re.compile(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}")
MAX_TASKS = 100
MAX_RECORD = 8 * 1024 * 1024
MAX_METRIC_STEPS = 4096
STATUSES = {"CASCADE_RUN_STATUS_BUSY": "running", "CASCADE_RUN_STATUS_RUNNING": "running",
            "CASCADE_RUN_STATUS_CANCELING": "running", "CASCADE_RUN_STATUS_IDLE": "completed"}


@contextmanager
def _read(folder, name):
    path = folder / name
    if Path(name).name != name or path.resolve() != path or not path.is_file():
        raise FileNotFoundError
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=0.2)) as db:
        db.execute("PRAGMA trusted_schema = OFF")
        yield db


def _varint(data, offset):
    value = 0
    for shift in range(0, 70, 7):
        byte = data[offset]
        offset += 1
        value |= (byte & 127) << shift
        if byte < 128:
            return value, offset
    raise ValueError


def _fields(data):
    """Минимальный разбор полей protobuf из BLOB установленного CLI."""
    offset = 0
    while isinstance(data, bytes) and offset < len(data):
        tag, offset = _varint(data, offset)
        wire = tag & 7
        if wire == 0:
            value, offset = _varint(data, offset)
        elif wire == 2:
            size, offset = _varint(data, offset)
            end = offset + size
            value, offset = data[offset:end], end
        elif wire in (1, 5):
            offset += 8 if wire == 1 else 4
            value = None
        else:
            raise ValueError
        if tag < 8 or offset > len(data):
            raise ValueError
        yield tag >> 3, value


def _at(data, *path):
    for number in path:
        data = next((value for field, value in _fields(data) if field == number), b"")
    return data


def _text(value):
    return value.decode("utf-8", errors="replace") if isinstance(value, bytes) else ""


def _workflow_children(folder, parent):
    """В журнале исполнения run_workflow элементы Agent содержат ID и заголовок."""
    children = {}
    with _read(folder / "conversations", parent + ".db") as db:
        rows = db.execute("SELECT step_payload FROM steps WHERE step_type = 132 AND step_format = 0 "
                          "AND length(step_payload) <= ? AND instr(metadata, 'run_workflow') > 0 "
                          "ORDER BY idx DESC LIMIT ?", (MAX_RECORD, MAX_TASKS))
        for (payload,) in rows:
            try:
                if _at(payload, 5, 4, 2) != b"run_workflow":
                    continue
                for tag, entry in _fields(_at(payload, 140, 2, 3)):
                    if tag != 10:
                        continue
                    agent = _at(entry, 4)
                    child = _text(_at(agent, 1))
                    if child != parent and ID.fullmatch(child):
                        children.setdefault(child, _text(_at(agent, 2)))
                        if len(children) == MAX_TASKS:
                            return children
            except (ValueError, IndexError):
                continue
    return children


def _workflow_child(folder, child, parent):
    """До записи результата workflow связь уже есть в метаданных дочерней траектории."""
    try:
        with _read(folder / "conversations", child + ".db") as db:
            for (record,) in db.execute("SELECT data FROM trajectory_metadata_blob WHERE length(data) <= ? LIMIT 2",
                                       (MAX_RECORD,)):
                caller = _at(record, 12, 1)
                if (_at(record, 6) == parent.encode() and _at(caller, 1) == parent.encode()
                        and _at(caller, 3, 2) == b"run_workflow"):
                    return _text(_at(caller, 4))
    except (OSError, sqlite3.Error, ValueError, IndexError):
        pass
    return None


def _timestamp(record, field):
    """google.protobuf.Timestamp в секундах Unix с долями секунды."""
    try:
        stamp = {k: v for k, v in _fields(_at(record, field)) if k in (1, 2)}
    except (ValueError, IndexError):
        return None
    seconds, nanos = stamp.get(1), stamp.get(2, 0)
    if (isinstance(seconds, int) and 0 < seconds <= 253402300799
            and isinstance(nanos, int) and 0 <= nanos < 1_000_000_000):
        return seconds + nanos / 1_000_000_000
    return None


def _step_metrics(db, after=-1):
    """CortexStepMetadata.model_usage есть и у служебных шагов. Тексты шагов не нужны."""
    responses = {}
    first = last = None
    budget = MAX_RECORD
    rows = db.execute("SELECT CASE WHEN length(metadata) <= ? THEN metadata END FROM steps "
                      "WHERE idx > ? ORDER BY idx LIMIT ?", (MAX_RECORD, after, MAX_METRIC_STEPS + 1))
    for index, (record,) in enumerate(rows):
        if index == MAX_METRIC_STEPS or not isinstance(record, bytes) or len(record) > budget:
            return first, None, None  # Не выдаём сумму части истории за полный расход.
        budget -= len(record)
        if index == 0:
            first = _timestamp(record, 1)
        last = record
        usage = {k: v for k, v in _fields(_at(record, 9)) if k in (2, 3, 4, 5, 7, 11)}
        # ModelUsageStats: вход без кэша, выход (уже с рассуждениями), запись и чтение кэша.
        counters = [usage[key] for key in (2, 3, 4, 5) if key in usage]
        if not counters:
            continue
        if not all(isinstance(value, int) for value in counters):
            return first, None, None
        key = usage.get(11) or usage.get(7) or index  # response_id, message_id или отдельный шаг
        values = tuple(usage.get(k, 0) for k in (2, 3, 4, 5))
        if key not in responses or sum(values) >= sum(responses[key]):
            responses[key] = values
    spent = None
    if responses:
        counts = dict(zip(("input", "output", "cache_write", "cached"), map(sum, zip(*responses.values()))))
        total = sum(counts.values())
        if total < 2**53:
            spent = {**counts, "total": total}
    return first, _timestamp(last, 8), spent


def prompt_metrics(session, after=None):
    """До отправки запоминаем границу, затем читаем только счётчики новых шагов этой сессии."""
    if not ID.fullmatch(session):
        return None
    try:
        folder = (Path.home() / ".gemini" / "antigravity-cli").resolve()
        with _read(folder / "conversations", session + ".db") as db:
            if after is None:
                index = db.execute("SELECT coalesce(max(idx), -1) FROM steps").fetchone()[0]
                return index if type(index) is int else None
            return _step_metrics(db, after)[2]
    except (OSError, sqlite3.Error, ValueError, IndexError, TypeError):
        return None


def _metrics(folder, child, state, summary):
    # CascadeTrajectorySummary.created_time и last_modified_time. У работающей подзадачи
    # последнее изменение не означает завершения, секундомер ведёт открытая страница.
    start, end = _timestamp(summary, 7), _timestamp(summary, 3)
    result = {}
    try:
        with _read(folder / "conversations", child + ".db") as db:
            first, last, spent = _step_metrics(db)
        start = start or first
        end = end or last
        if spent is not None:
            result["total_tokens"] = spent["total"]
    except (OSError, sqlite3.Error, ValueError, IndexError):
        pass
    if start is not None:
        result["started_at"] = start
        if state in task_metrics.TERMINAL and end is not None and end >= start:
            result.update(ended_at=end, duration_ms=round((end - start) * 1000))
    return result


def listing(folder, parent, *, metrics=True):
    if not ID.fullmatch(parent):
        return {"items": [], "complete": True}
    try:
        # Корень данных может быть ссылкой. Ссылки внутри него по-прежнему проверяет _read.
        folder = folder.resolve()
        workflows = _workflow_children(folder, parent)
    except (OSError, sqlite3.Error):
        workflows = {}
    children = {}
    try:
        with _read(folder, "conversation_summaries.db") as db:
            fields = {row[1] for row in db.execute("PRAGMA table_info(conversation_summaries)")}
            title = "coalesce(nullif(title,''),agent_name)" if "agent_name" in fields else "title"
            cols = f"conversation_id, {title}, status, not_fully_idle, killed, parent_conversation_id"
            has_summary = "raw_summary" in fields
            if metrics and has_summary:
                cols += ", CASE WHEN length(raw_summary) <= 65536 THEN raw_summary END"
            else:
                cols += ", NULL"
            # В agy 1.6.2 родитель workflow до его завершения виден в raw_summary.
            # Это лишь фильтр кандидатов. Связь всегда сверяется по метаданным вызова.
            implicit = "(title = '' AND status <> '')"
            args = [parent, *workflows]
            if has_summary:
                implicit = f"(instr(raw_summary, ?) > 0 OR ((raw_summary IS NULL OR length(raw_summary)<36 OR not_fully_idle) AND {implicit}))"
                args.append(parent.encode())
            ids = ",".join("?" for _ in workflows) or "NULL"
            query = (f"SELECT {cols} FROM conversation_summaries WHERE parent_conversation_id = ? OR "
                     f"(coalesce(parent_conversation_id,'') = '' AND (conversation_id IN ({ids}) OR {implicit})) "
                     "ORDER BY last_modified_time DESC")
            candidates = db.execute(query, args).fetchall()
        for child, title, status, active, stopped, caller, summary in candidates:
            if not isinstance(child, str) or not ID.fullmatch(child) or child == parent or child in children:
                continue
            label = workflows.get(child)
            if label is None and caller != parent:
                label = _workflow_child(folder, child, parent)
                if label is None:
                    continue
            state = "stopped" if stopped else "running" if active else STATUSES.get(status, "unknown")
            children[child] = {"id": child, "title": (label or title or "Подзадача")[:200], "status": state}
            if metrics:
                children[child].update(_metrics(folder, child, state, summary))
            if len(children) == MAX_TASKS:
                return {"items": list(children.values()), "complete": False}
    except (OSError, sqlite3.Error):
        return {"items": [], "complete": False}
    return {"items": list(children.values()), "complete": True}


def _message(kind, payload):
    if kind == 14:
        return _text(_at(payload, 19, 2))
    if kind == 15:
        return _text(_at(payload, 20, 3))
    if _at(payload, 5, 4, 2) == b"finish":
        result = json.loads(_text(_at(payload, 5, 4, 3)))
        return result.get("result") if isinstance(result, dict) else None
    return None


def history(folder: Path, child):
    """Ввод, ответ и итог finish из SQLite. Чтение работает и во время дочернего хода."""
    if not ID.fullmatch(child):
        return {"items": [], "complete": False}
    items, scanned, clipped = [], 0, False
    try:
        folder = folder.resolve()
        with _read(folder / "conversations", child + ".db") as db:
            rows = db.execute("SELECT idx, step_type, step_payload FROM steps WHERE step_format = 0 "
                              "AND length(step_payload) <= ? AND (step_type IN (14, 15) OR "
                              "(step_type = 132 AND status = 3 AND instr(metadata, 'finish') > 0)) "
                              "ORDER BY idx DESC LIMIT ?", (MAX_RECORD, MAX_TASKS))
            for idx, kind, payload in rows:
                scanned += 1
                try:
                    text = _message(kind, payload)
                except (IndexError, ValueError):
                    clipped = True
                    continue
                if isinstance(text, str) and text.strip():
                    shown = events.clip(text)
                    clipped |= len(shown) != len(text)
                    items.append({"id": str(idx), "role": "user" if kind == 14 else "assistant",
                                  "text": shown, "steps": [], "time": None})
    except (OSError, sqlite3.Error):
        return {"items": [], "complete": False}
    page = sessions.fit(list(reversed(items)), budget=limits.HISTORY_BUDGET)
    return {"items": page, "complete": not clipped and scanned < MAX_TASKS and len(page) == len(items)}
