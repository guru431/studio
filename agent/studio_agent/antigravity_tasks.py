"""Подзадачи agy 1.6.2: ACP не передаёт связи и статусы агентов run_workflow."""

import re
import sqlite3
from contextlib import closing, contextmanager
from pathlib import Path

from . import events, limits, sessions, task_metrics
from .native import core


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


def _workflow_children(folder, parent):
    """В журнале исполнения run_workflow элементы Agent содержат ID и заголовок."""
    with _read(folder / "conversations", parent + ".db") as db:
        rows = db.execute("SELECT step_payload FROM steps WHERE step_type = 132 AND step_format = 0 "
                          "AND length(step_payload) <= ? AND instr(metadata, 'run_workflow') > 0 "
                          "ORDER BY idx DESC LIMIT ?", (MAX_RECORD, MAX_TASKS))
        return core.workflow_children(rows, parent, ID, MAX_TASKS)


def _workflow_child(folder, child, parent):
    """До записи результата workflow связь уже есть в метаданных дочерней траектории."""
    try:
        with _read(folder / "conversations", child + ".db") as db:
            for (record,) in db.execute("SELECT data FROM trajectory_metadata_blob WHERE length(data) <= ? LIMIT 2",
                                       (MAX_RECORD,)):
                if (title := core.workflow_caller(record, parent)) is not None:
                    return title
    except (OSError, sqlite3.Error, ValueError, IndexError):
        pass
    return None


def _step_metrics(db, after=-1):
    """CortexStepMetadata.model_usage есть и у служебных шагов. Тексты шагов не нужны."""
    rows = db.execute("SELECT CASE WHEN length(metadata) <= ? THEN metadata END FROM steps "
                      "WHERE idx > ? ORDER BY idx LIMIT ?", (MAX_RECORD, after, MAX_METRIC_STEPS + 1))
    return core.workflow_steps(rows, MAX_METRIC_STEPS, MAX_RECORD)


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
    start, end = core.workflow_summary(summary)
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
                    text = core.workflow_message(kind, payload)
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
