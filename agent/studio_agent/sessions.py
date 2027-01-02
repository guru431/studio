"""Сессии Claude Code проекта: список чатов и история (протокол §4, `chats`, `history`).

Функции SDK — атрибуты модуля: тесты их подменяют. Всё здесь блокирующее — звать через `asyncio.to_thread`."""

import contextlib
import logging
import os
import shutil
import stat
import tempfile
from pathlib import Path

from claude_agent_sdk import (delete_session, get_session_info, get_session_messages, list_sessions, rename_session,
                              tag_session)
from claude_agent_sdk._internal.sessions import _resolve_session_file_path

from . import history_images, limits
from .errors import Refused
from .native import core

log = logging.getLogger(__name__)

TITLE_MAX = 200
PROMPT_TITLE = 120  # начало first_prompt в названии
STEP_MAX = 2000  # строки шагов одиночного огромного элемента
STEPS_CUT = "… первые шаги не показаны"
HEAD_CUT = "… начало не показано"
TAG = "studio"


def chats(project: Path, live: dict[str, bool]) -> list[dict]:
    """Чаты проекта, новые сверху; `live` — чат идущего хода → ждёт ли ход ответа."""
    sessions = list_sessions(directory=str(project), limit=limits.CHATS_MAX, include_worktrees=False)
    return core.claude_chats(sessions, live, limits.CHAT_ID, TITLE_MAX, PROMPT_TITLE)


def answer_model(value) -> str | None:
    """Модель из фактического ответа Claude Code."""
    return value if isinstance(value, str) and limits.MODEL_ID.fullmatch(value) else None


def normalize(messages: list, *, include_subagents=False) -> list[dict]:
    """Записи сессии → сообщения `{"id", "role", "text", "steps", "time"}` главного агента.

    Подряд идущие ответы ассистента до следующего вопроса — одно сообщение; итоги инструментов — к его шагам."""
    return core.claude_normalize(messages, include_subagents, limits.MODEL_ID)


def fit(items: list[dict], budget: int = limits.HISTORY_BUDGET) -> list[dict]:
    """Хвост истории в бюджете JSON кадра, включая порядок текста и команд."""
    return core.history_fit(items, budget, STEP_MAX, STEPS_CUT, HEAD_CUT)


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
    try:
        path = _resolve_session_file_path(chat, str(project))
        if path is None:
            return
        info = path.lstat()
        if not stat.S_ISREG(info.st_mode) or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
            return
        with path.open("rb") as source:
            core.claude_fill_times(source, chat, items)
    except OSError:
        pass


def history_image(project, chat, message_id, index):
    """Изображение только сообщения главного агента в выбранной сессии проекта."""
    tool_result = message_id.startswith(history_images.CLAUDE_RESULT_PREFIX)
    message_id = message_id.removeprefix(history_images.CLAUDE_RESULT_PREFIX)
    messages = get_session_messages(chat, directory=str(project))
    content = core.claude_image_content(messages, message_id, tool_result)
    return history_images.payload(content, index, "claude", project)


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
    return core.claude_last_model(get_session_messages(chat, directory=str(project)), limits.MODEL_ID)


def token_usage(project: Path, chat: str) -> dict | None:
    """Расход главной сессии из истории CLI; блоки одного ответа не удваивают счётчик."""
    return context_stats(project, chat)[0]


def context_stats(project: Path, chat: str, previous=None):
    """Расход и кэш из одного снимка истории SDK, без повторного чтения файла сессии."""
    return core.claude_stats(get_session_messages(chat, directory=str(project)), previous)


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
    replacement = core.claude_entrypoint(head)
    if replacement is None:
        return False
    offset, previous_size, changed = replacement
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(dir=path.parent, prefix=".studio-session-", delete=False) as target:
            temporary = target.name
            with path.open("rb") as source:
                target.write(source.read(offset))
                source.seek(previous_size, 1)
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
