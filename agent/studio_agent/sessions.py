"""Сессии Claude Code проекта: список чатов и история (протокол §4, `chats`, `history`).

Функции SDK — атрибуты модуля: тесты их подменяют. Всё здесь блокирующее — звать через `asyncio.to_thread`."""

import contextlib
import json
import logging
import os
import shutil
import stat
import tempfile
from datetime import datetime
from pathlib import Path

from claude_agent_sdk import (delete_session, get_session_info, get_session_messages, list_sessions, rename_session,
                              tag_session)
from claude_agent_sdk._internal.sessions import _resolve_session_file_path

from . import diffs, history_images, limits, permissions, timeline
from .errors import Refused
from .events import clip, text_of

log = logging.getLogger(__name__)

TITLE_MAX = 200
PROMPT_TITLE = 120  # начало first_prompt в названии
STEP_MAX = 2000  # строки шагов одиночного огромного элемента
STEPS_CUT = "… первые шаги не показаны"
HEAD_CUT = "… начало не показано"
TAG = "studio"


def chats(project: Path, live: dict[str, bool]) -> list[dict]:
    """Чаты проекта, новые сверху; `live` — чат идущего хода → ждёт ли ход ответа."""
    items = []
    for s in list_sessions(directory=str(project), limit=limits.CHATS_MAX, include_worktrees=False):
        if not limits.CHAT_ID.fullmatch(s.session_id):
            continue
        title = s.custom_title or s.summary or (s.first_prompt or "")[:PROMPT_TITLE]
        modified = int(s.last_modified) // 1000  # SDK — мс Unix
        items.append({"chat": s.session_id, "title": title[:TITLE_MAX],
                      "created": int(s.created_at) // 1000 if s.created_at is not None else modified,
                      "modified": modified, "tag": s.tag,
                      "running": s.session_id in live, "asking": bool(live.get(s.session_id))})
    items.sort(key=lambda c: c["modified"], reverse=True)
    return items


def answer_model(value) -> str | None:
    """Модель из фактического ответа Claude Code."""
    return value if isinstance(value, str) and limits.MODEL_ID.fullmatch(value) else None


def normalize(messages: list, *, include_subagents=False) -> list[dict]:
    """Записи сессии → сообщения `{"id", "role", "text", "steps", "time"}` главного агента.

    Подряд идущие ответы ассистента до следующего вопроса — одно сообщение; итоги инструментов — к его шагам."""
    items = []
    answer, steps = None, {}  # текущий ответ и его шаги по tool_use_id
    for m in messages:
        if m.parent_tool_use_id is not None and not include_subagents:
            continue
        content = m.message.get("content") if isinstance(m.message, dict) else None
        if m.type == "user":
            image_offset = 0
            for block in content if isinstance(content, list) else []:
                if isinstance(block, dict) and block.get("type") == "tool_result":
                    step = steps.get(block.get("tool_use_id"))
                    pictures = [] if block.get("is_error") else history_images.claude_result_blocks(block.get("content"))
                    pictures = pictures[:history_images.COUNT - image_offset]
                    if step is not None:
                        step["text"] = clip(text_of(block.get("content")))
                        step["error"] = bool(block.get("is_error"))
                        changes = diffs.for_tool(step["tool"], step["input"]) if not step["error"] else []
                        if changes:
                            step["changes"] = changes
                        refs = history_images.claude_result_refs(m.uuid, image_offset, pictures, step["input"])
                        if refs:
                            step["images"] = refs
                    image_offset += len(pictures)
            images = history_images.references(content)
            text = text_of([block for block in content if not isinstance(block, dict) or block.get("type") != "image"]
                           if images and isinstance(content, list) else content)
            if text or images:
                items.append({"id": m.uuid, "role": "user", "text": text, "steps": [], "time": None,
                              **({"images": images} if images else {})})
                answer = None
        elif m.type == "assistant":
            if answer is None:
                answer, steps = {"id": m.uuid, "role": "assistant", "text": "", "steps": [], "time": None}, {}
                items.append(answer)
            model = answer_model(m.message.get("model")) if isinstance(m.message, dict) else None
            if model is not None:
                answer["model"] = model  # модель ответа — последней его записи с настоящей моделью
            if isinstance(content, str):
                content = [{"type": "text", "text": content}]
            for block in content if isinstance(content, list) else []:
                if not isinstance(block, dict):
                    continue
                if block.get("type") == "text" and isinstance(block.get("text"), str) and block["text"]:
                    timeline.append_text(answer, ("\n\n" if answer["text"] else "") + block["text"], block=m.uuid)
                elif block.get("type") == "tool_use":
                    step = {"id": block.get("id"), "tool": block.get("name"), "input": clip(block.get("input")),
                            "text": "", "error": False}
                    timeline.append_step(answer, step)
                    steps[step["id"]] = step
    return [timeline.compact(item) for item in items]


def _size(value) -> int:
    return len(json.dumps(value, ensure_ascii=True))


def _shrink(item: dict, budget: int) -> dict:
    """Одиночный элемент больше бюджета: строки шагов — до 2000 знаков, затем шаги с начала прочь, затем начало текста."""
    item = dict(item)
    # Сводки уступают место ответу, но порядок текста и команд сохраняется и в большой истории.
    item.pop("progress", None)
    steps = [clip(s, STEP_MAX) for s in item["steps"]]
    item = dict(item, steps=steps)
    if _size(item) <= budget:
        return item

    def shortened(text, kept, *, cut=0, prefix=""):
        result = dict(item, text=prefix + text, steps=kept)
        if "timeline" in item:
            result["timeline"] = timeline.tail(item["timeline"], kept, cut=cut, prefix=prefix)
        return result

    head = STEPS_CUT + "\n" if steps else ""
    bare = shortened(item["text"], [], prefix=head)
    references = {part["id"]: _size(part) + 2 for part in item.get("timeline", []) if part.get("kind") == "step"}
    sizes = [_size(s) + 2 + references.get(s["id"], 0) for s in steps]  # с разделителями массивов
    base, rest, drop = _size(bare), sum(sizes), 0
    while drop < len(steps) and base + rest > budget:
        rest -= sizes[drop]
        drop += 1
    if base + rest <= budget:
        return shortened(item["text"], steps[drop:], prefix=head)
    # Шагов не осталось, а текст всё больше бюджета — его хвост, что влезает.
    head += HEAD_CUT + "\n"
    text = item["text"]
    left, right = 0, min(len(text), budget)
    while left < right:
        n = (left + right + 1) // 2
        candidate = shortened(text[-n:], [], cut=timeline.width(text[:-n]), prefix=head)
        if _size(candidate) <= budget:
            left = n
        else:
            right = n - 1
    return shortened(text[-left:] if left else "", [],
                     cut=timeline.width(text[:-left] if left else text), prefix=head)


def fit(items: list[dict], budget: int = limits.HISTORY_BUDGET) -> list[dict]:
    """Хвост `items`, что влезает в `budget` байтов JSON (ensure_ascii), хотя бы один элемент."""
    out, total = [], 2  # «[]»
    for item in reversed(items):
        add = _size(item) + (2 if out else 0)
        if out and total + add > budget:
            break
        out.append(item)
        total += add
    out.reverse()
    if len(out) == 1 and total > budget:
        out = [_shrink(out[0], budget - 2)]
    return out


def history(project: Path, chat: str, before: int | None, limit: int, *, index=None) -> dict:
    """Последние `limit` сообщений перед номером `before` (`None` — до конца), урезанные под бюджет кадра."""
    def revision():
        info = get_session_info(chat, directory=str(project))
        size = getattr(info, 'file_size', None)
        return (info.last_modified, size) if info and size is not None else None

    stamp = revision() if index is not None else None
    key = (str(project.resolve()), chat)
    items = index.get(key, stamp) if index is not None else None
    if items is None:
        messages = get_session_messages(chat, directory=str(project))
        if not messages:
            raise Refused("not_found", "нет такого чата")
        items = normalize(messages)
        _fill_times(project, chat, items)
        if index is not None:
            index.put(key, stamp, revision(), items)
    total = len(items)
    end = total if before is None else max(0, min(before, total))
    page = fit(items[max(0, end - limit):end], budget=512 * 1024)
    return {"items": page, "start": end - len(page), "total": total}


def _fill_times(project, chat, items):
    """SDK не копирует timestamp оболочки JSONL в SessionMessage."""
    pending = {item["id"]: item for item in items}
    try:
        path = _resolve_session_file_path(chat, str(project))
        if path is None:
            return
        info = path.lstat()
        if not stat.S_ISREG(info.st_mode) or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
            return
        with path.open("rb") as source:
            for line in source:
                try:
                    row = json.loads(line)
                    if not isinstance(row, dict) or row.get("sessionId") != chat:
                        continue
                    mid, stamp = row.get("uuid"), row.get("timestamp")
                    if not isinstance(mid, str) or mid not in pending or not isinstance(stamp, str):
                        continue
                    date = datetime.fromisoformat(stamp)
                    if date.tzinfo is not None:
                        pending.pop(mid)["time"] = date.timestamp()
                        if not pending:
                            break
                except (ValueError, OverflowError):
                    continue
    except OSError:
        pass


def history_image(project, chat, message_id, index):
    """Изображение только сообщения главного агента в выбранной сессии проекта."""
    tool_result = message_id.startswith(history_images.CLAUDE_RESULT_PREFIX)
    message_id = message_id.removeprefix(history_images.CLAUDE_RESULT_PREFIX)
    for message in get_session_messages(chat, directory=str(project)):
        if message.uuid == message_id and message.type == "user" and message.parent_tool_use_id is None:
            content = message.message.get("content") if isinstance(message.message, dict) else None
            if tool_result:
                content = [image for block in (content if isinstance(content, list) else [])
                           if isinstance(block, dict) and block.get("type") == "tool_result" and not block.get("is_error")
                           for image in history_images.claude_result_blocks(block.get("content"))]
            return history_images.payload(content, index, "claude", project)
    raise Refused("not_found", "Сообщение отсутствует в этом чате")


def belongs_to(project: Path, chat: str) -> bool:
    """До привязки старых настроек сверяем каталог SDK и рабочую папку самой сессии."""
    info = get_session_info(chat, directory=str(project))
    if info is None:
        return bool(get_session_messages(chat, directory=str(project), limit=1))
    return not info.cwd or os.path.normcase(os.path.realpath(info.cwd)) == os.path.normcase(os.path.realpath(project))


def exists(project: Path, chat: str) -> bool:
    """Есть ли сессия: у сессии без извлекаемого названия SDK отдаёт `None` — тогда по первой записи."""
    if get_session_info(chat, directory=str(project)) is not None:
        return True
    return bool(get_session_messages(chat, directory=str(project), limit=1))


def rename(project: Path, chat: str, title: str) -> None:
    """Своё название сессии — запись `custom-title` в её файле (SDK `rename_session`, как `/rename` Claude Code):
    список берёт последнюю (`custom_title` раньше `summary`)."""
    try:
        rename_session(chat, title, directory=str(project))
    except FileNotFoundError:
        raise Refused("not_found", "нет такого чата") from None


def delete(project: Path, chat: str) -> None:
    """Удалить сессию штатно — SDK `delete_session`: файл `<chat>.jsonl` проекта и каталог её подагентов."""
    try:
        delete_session(chat, directory=str(project))
    except FileNotFoundError:
        raise Refused("not_found", "нет такого чата") from None


def last_model(project: Path, chat: str) -> str | None:
    """Модель последнего ответа главного агента (без `<synthetic>` и не по MODEL_ID)."""
    for m in reversed(get_session_messages(chat, directory=str(project))):
        if m.type != "assistant" or m.parent_tool_use_id is not None or not isinstance(m.message, dict):
            continue
        if (model := answer_model(m.message.get("model"))) is not None:
            return model
    return None


def token_usage(project: Path, chat: str) -> dict | None:
    """Расход главной сессии из истории CLI; блоки одного ответа не удваивают счётчик."""
    return _token_usage(get_session_messages(chat, directory=str(project)))


def _token_usage(history):
    messages = {}
    for m in history:
        if m.type != "assistant" or m.parent_tool_use_id is not None or not isinstance(m.message, dict):
            continue
        if m.message.get("model") == "<synthetic>":
            continue
        usage = permissions.token_usage(m.message.get("usage"))
        if usage:
            key = m.message.get("id") or m.uuid
            previous = messages.setdefault(key, {})
            for name, value in usage.items():
                previous[name] = max(previous.get(name, 0), value)
    if not messages:
        return None
    return {name: sum(usage.get(name, 0) for usage in messages.values())
            for name in set().union(*(usage.keys() for usage in messages.values()))}


def context_stats(project: Path, chat: str, previous=None):
    """Расход и кэш из одного снимка истории SDK, без повторного чтения файла сессии."""
    history = get_session_messages(chat, directory=str(project))
    return _token_usage(history), _cache_status(history, previous)


def _cache_status(history, previous):
    """SDK не отдаёт время истории: сохранённая отметка годится лишь для того же API-ответа."""
    for m in reversed(history):
        if m.type != "assistant" or m.parent_tool_use_id is not None or not isinstance(m.message, dict):
            continue
        model, message_id = m.message.get("model"), m.message.get("id")
        if model == "<synthetic>":
            continue
        if not isinstance(model, str) or not isinstance(message_id, str):
            return None
        if isinstance(previous, dict) and previous.get("message_id") == message_id and previous.get("model") == model:
            return previous
        return {"model": model, "message_id": message_id,
                "ttl_seconds": permissions.claude_cache_ttl(m.message.get("usage"))}
    return None


def mark_studio(project: Path, chat: str) -> None:
    """Метка `studio` сессии, начатой студией; сбой — только в журнал."""
    try:
        tag_session(chat, TAG, directory=str(project))
        make_visible(project, chat)
    except Exception as e:
        log.warning("метка сессии: %s", type(e).__name__)


def make_visible(project: Path, chat: str) -> bool:
    """Совместимость прежней Studio-сессии с VS Code. Звать только после остановки её writer.

    Нормализуем первый entrypoint sdk-py/local-agent, без текстов в журнале; исходный JSONL — в соседней копии.
    Новые сессии сразу создаются с компактным entrypoint local-agent и не переписываются.
    """
    if not limits.CHAT_ID.fullmatch(chat):
        raise Refused("invalid")
    info = get_session_info(chat, directory=str(project))
    if info is None or info.tag != TAG:
        return False
    if info.cwd is not None and os.path.normcase(os.path.realpath(info.cwd)) != os.path.normcase(os.path.realpath(project)):
        return False
    path = _resolve_session_file_path(chat, str(project))
    if path is None or path.is_symlink() or getattr(path.lstat(), "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
        return False
    before = path.stat()
    with path.open("rb") as source:
        head = source.read(64 * 1024)
    offset = 0
    for line in head.splitlines(keepends=True):
        try:
            record = json.loads(line)
        except ValueError:
            offset += len(line)
            continue
        if isinstance(record, dict) and "entrypoint" in record:
            if record["entrypoint"] not in ("sdk-py", "local-agent"):
                return False
            record["entrypoint"] = "local-agent"
            # VS Code сначала ищет компактный ключ во всём head и только затем вариант с пробелом.
            # Первая запись должна остаться компактной, иначе выбирается sdk-py из следующей строки.
            changed = json.dumps(record, ensure_ascii=True, separators=(",", ":")).encode("utf-8") + (b"\r\n" if line.endswith(b"\r\n") else b"\n")
            if line == changed:
                return False
            break
        offset += len(line)
    else:
        return False
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(dir=path.parent, prefix=".studio-session-", delete=False) as target:
            temporary = target.name
            with path.open("rb") as source:
                target.write(source.read(offset))
                source.seek(len(line), 1)
                target.write(changed)
                shutil.copyfileobj(source, target)
            target.flush()
            os.fsync(target.fileno())
        current = path.stat()
        if (current.st_ino, current.st_size, current.st_mtime_ns) != (before.st_ino, before.st_size, before.st_mtime_ns):
            return False
        backup = path.with_suffix(".studio-visibility-backup")
        # Не перезаписываем прежнюю копию, ссылку или файл владельца с таким именем.
        try:
            with backup.open("xb") as target, path.open("rb") as source:
                shutil.copyfileobj(source, target)
        except FileExistsError:
            return False
        current = path.stat()
        if (current.st_ino, current.st_size, current.st_mtime_ns) != (before.st_ino, before.st_size, before.st_mtime_ns):
            return False
        os.replace(temporary, path)
        temporary = None
        os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))
        return True
    finally:
        if temporary is not None:
            os.unlink(temporary)
