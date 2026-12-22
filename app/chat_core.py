"""Схемы API, строки диалога, составление истории модели и оценка текста."""
import asyncio
import base64
import chat_limits
import chat_projects
import chat_system
import chat_tables
import clock
import connections
import documents
import json
import math
import media
import model_options
import profiles
import re
import roles
import state
import upstream
import web
from chat_limits import (
    ALIVE_SEC, ATTACH_MAX, CLEANER_DROPPED, COMPACTING, COMPACTING_BUSY, CONTEXT_WORDS, CUT_SIZE,
    DEFAULT_RATIO, DROPPED, DUPLICATE, ERROR_MAX, HISTORY_CUT, HISTORY_RESULT_CHARS, MODEL_MAX, MS_MAX,
    NO_IMAGES, NO_PHOTO, PROTECTED_OUT, REFUSED, STREAMS, SUMMARY_BLOCK, TEXT_MAX, TOOL_CONTEXT_CUT,
    UNSENT, USAGE_MAX, log,
)
from chat_sampling import ReportedParams, SamplingParams
from typing import TYPE_CHECKING

from fastapi import HTTPException
from html import escape
from pathlib import PurePosixPath
from pydantic import BaseModel, ConfigDict, Field, model_validator
from typing import Literal

if TYPE_CHECKING:
    from chat_stream import StreamTask


class ChatIn(BaseModel):
    project_id: str | None = Field(None, max_length=64)
    connection_id: int | None = None
    mcp_model_sid: int | None = Field(None, gt=0)
    model: str | None = Field(None, max_length=MODEL_MAX)
    sampling: SamplingParams | None = None
    thinking: bool | None = None


class ChatPatch(BaseModel):
    project_id: str | None = Field(None, max_length=64)
    mcp_ids: list[int] | None = Field(default=None, max_length=16)
    # полной заменой: выключенные общие MCP диалога; выключенные и явно включённые инструменты {sid: [имена]}
    mcp_off: list[int] | None = Field(default=None, max_length=16)
    mcp_tools_off: dict[str, list[str]] | None = Field(default=None, max_length=16)
    mcp_tools_on: dict[str, list[str]] | None = Field(default=None, max_length=16)
    title: str | None = Field(None, max_length=200)
    pinned: bool | None = None           # звезда «Закрепить» в списке диалогов (chat_list.py); null — не трогать
    mcp_model_sid: int | None = Field(None, gt=0)
    connection_id: int | None = None
    model: str | None = Field(None, max_length=MODEL_MAX)
    web: bool | None = None              # кнопка «Интернет»; null — не трогать
    thinking: bool | None = None         # кнопка «Рассуждение»; null — не трогать
    effort: profiles.Effort | None = None   # уровень рассуждения (profiles.EFFORTS); null — «как у модели»
    sampling: SamplingParams | None = None
    role_id: str | None = Field(None, max_length=64)   # роль диалога (roles.py); null — без роли


class ChatsMoveIn(BaseModel):
    from_connection_id: int | None = None    # null — диалоги, чьё подключение удалено
    connection_id: int
    model: str = Field(min_length=1, max_length=MODEL_MAX)


class CleanerRule(BaseModel):
    action: Literal["mask", "unmask"]
    value: str = Field(min_length=1, max_length=2000)
    type: str | None = Field(None, max_length=32)


class EditTurnIn(BaseModel):
    id: str = Field(min_length=1, max_length=64)
    last_id: str = Field(min_length=1, max_length=64)
    remove_attachment_ids: list[str] = Field(default_factory=list, max_length=ATTACH_MAX)


class TurnIn(BaseModel):
    request_id: str | None = Field(None, pattern=r"^[a-zA-Z0-9_-]{16,64}$")
    text: str = Field("", max_length=TEXT_MAX)
    attachment_ids: list[str] = Field(default_factory=list, max_length=ATTACH_MAX)  # больше — ATTACHMENTS (main)
    regenerate: bool = False
    edit: EditTurnIn | None = None
    external_ok: bool = False        # человек подтвердил передачу расшифровки модели
    web_ok: bool = False             # расшифровка в диалоге, а «Интернет» даёт Exa (человек подтвердил)
    cleaner_ticket: str | None = Field(None, max_length=64)
    cleaner_rules: list[CleanerRule] = Field(default_factory=list, max_length=100)
    cleaner_local: bool = False
    # навык библиотеки в начале сообщения (chat_skills.apply); `skill_keep` — правка оставляет прежний текст навыка
    skill_id: str | None = Field(None, min_length=1, max_length=64)
    skill_keep: bool = False

    @model_validator(mode="after")
    def _skill_pair(self):
        """`skill_id` вместе с `skill_keep` или `regenerate`, `skill_keep` без правки — 422 `invalid`."""
        if (self.skill_id is not None and (self.skill_keep or self.regenerate)) or (self.skill_keep and self.edit is None):
            raise ValueError("skill")
        return self


class UsageIn(BaseModel):
    """Токены ответа прямого подключения (`usage` шлюза, прочитанный страницей) — как `_usage_of`."""
    model_config = ConfigDict(extra="forbid")
    in_: int | None = Field(None, alias="in", strict=True, ge=0, le=USAGE_MAX)
    out: int | None = Field(None, strict=True, ge=0, le=USAGE_MAX)
    cached: int | None = Field(None, strict=True, ge=0, le=USAGE_MAX)
    reasoning: int | None = Field(None, strict=True, ge=0, le=USAGE_MAX)


class AnswerIn(BaseModel):
    # как у ответа через сервер: до ANSWER_MAX знаков и пометка обрезки (длиннейшая — CUT_SIZE)
    content: str = Field(max_length=chat_limits.ANSWER_MAX + len(CUT_SIZE))
    status: Literal["done", "stopped", "error"]
    error: str | None = Field(None, max_length=ERROR_MAX)    # слова ошибки (`status` error), как `messages.error`
    # токены и время ответа, что страница прочитала сама (решение 19 спеки 2026-11-25)
    applied_parameters: ReportedParams | None = None
    usage: UsageIn | None = None
    gen_ms: int | None = Field(None, strict=True, ge=0, le=MS_MAX)
    total_ms: int | None = Field(None, strict=True, ge=0, le=MS_MAX)


class CleanerCopyIn(BaseModel):
    message_id: str = Field(min_length=1, max_length=64)


def _gone(what: str = "такого диалога нет") -> HTTPException:
    return HTTPException(404, {"code": "gone", "message": what})


def _chat_row(user_id: int, chat_id: str, *, write=True):
    """Свой диалог не из корзины (`deleted`), иначе 404."""
    chat_projects.expire(clock.NOW())
    row = state.DB.execute("SELECT * FROM chats WHERE id = ? AND user_id = ? AND deleted IS NULL",
                           (chat_id, user_id)).fetchone()
    if row is None:
        raise _gone()
    if row["project_id"]:
        chat_projects.access(user_id, row["project_id"], write=write)
    return row


def unprotected(row):
    """Диалог `_chat_row` без срабатывания защищённого источника (`chats.protected_used`), иначе 409 `protected`:
    данные источника не уходят из Студии ни ссылкой «Поделиться», ни экспортом (chat_shares, chat_exports)."""
    if row["protected_used"]:
        raise HTTPException(409, {"code": "protected", "message": PROTECTED_OUT})
    return row


def _attachments(chat_id: str, page=None) -> dict[str, list]:
    """Вложения сообщений диалога: id сообщения → строки по порядку загрузки."""
    columns = "a.*"
    bounds, args = "", [chat_id]
    if page is not None:
        if not page:
            return {}
        # Странице нужен признак наличия текста документа, а не сам текст.
        columns = ("a.id, a.message_id, a.kind, a.name, a.media_id, a.chars, a.source_transcript_id,"
                   " a.artifact_name, CASE WHEN a.text IS NOT NULL THEN 1 END AS text")
        bounds = " AND (m.created, m.rowid) BETWEEN (?, ?) AND (?, ?)"
        for item in (page[0], page[-1]):
            args.extend((item["created"], item["rowid"]))
    rows = state.DB.execute(f"SELECT {columns}, media.mime AS mime, m.role AS message_role"
                            " FROM attachments a JOIN messages m ON m.id = a.message_id"
                            " LEFT JOIN media ON media.id = a.media_id AND media.user_id = a.user_id"
                            f" WHERE m.chat_id = ?{bounds} ORDER BY a.created, a.rowid", args)
    out: dict[str, list] = {}
    for row in rows:
        out.setdefault(row["message_id"], []).append(row)
    return out


def _messages(chat_id: str, variants: bool = False):
    """Сообщения диалога по порядку; без `variants` — только выбранные варианты ответов (`messages.unchosen` = 0):
    их видят модель, ссылка «Поделиться», экспорт и проверки хода."""
    return state.DB.execute("SELECT * FROM messages WHERE chat_id = ?" + ("" if variants else " AND unchosen = 0") +
                            " ORDER BY created, rowid", (chat_id,)).fetchall()


def _alive(row) -> bool:
    """Ответ из браузера, который вкладка ещё читает (признак жизни свежее ALIVE_SEC)."""
    return (row["via"] == "browser" and row["status"] == "streaming" and row["alive_at"] is not None
            and clock.NOW() - row["alive_at"] < ALIVE_SEC)


def _content(text: str, atts: list, excerpts: "dict | None" = None):
    """Текст пользователя с документами перед ним; с картинками — части OpenAI: картинка — пока
    только id media, данные ставит fill_photos. Код (`documents.LANG` по расширению имени) — блоком с языком.
    Большое вложение (`excerpts`: id вложения → выдержки, knowledge.for_turn) — найденными кусками вместо текста."""
    docs = "".join(_document(a, excerpts.get(a["id"]) if excerpts else None) for a in atts if a["kind"] == "document")
    pics = [a for a in atts if a["kind"] == "image"]
    if not pics:
        return docs + text
    return [{"type": "text", "text": docs + text}] + [{"type": "image_url", "media_id": a["media_id"]} for a in pics]


def _document(a, cut: "str | None") -> str:
    name = escape(a["name"], quote=True)
    if cut is not None:
        return f'<document name="{name}" excerpts="true">\n{cut}\n</document>\n\n'
    return f'<document name="{name}">\n{_fenced(a["name"], a["text"])}\n</document>\n\n'


def _fenced(name: str, text: str) -> str:
    """Текст документа-кода — в блоке ```<язык>; ограда длиннее любой серии обратных кавычек в тексте."""
    lang = documents.LANG.get(PurePosixPath(name.lower()).suffix)
    if lang is None:
        return text
    fence = "`" * max(3, max((len(run) for run in re.findall(r"`+", text)), default=0) + 1)
    return f"{fence}{lang}\n{text}\n{fence}"


def _merge(first, second):
    """Два сообщения пользователя подряд (ответ между ними — ошибка или пустой): одно — тексты через
    пустую строку, картинки — по порядку. Шаблоны Gemma требуют чередования ролей."""
    if isinstance(first, str) and isinstance(second, str):
        return "\n\n".join(t for t in (first, second) if t)
    parts = [p for c in (first, second) for p in ([{"type": "text", "text": c}] if isinstance(c, str) else c)]
    text = "\n\n".join(p["text"] for p in parts if p["type"] == "text" and p["text"])
    return [{"type": "text", "text": text}] + [p for p in parts if p["type"] != "text"]


def _prefix(block: str, content):
    """Найденное прежнего ответа — в начало сообщения пользователя: строке — префиксом, частям — в начало
    первой текстовой части (её нет — новой первой частью)."""
    if isinstance(content, str):
        return block + content
    for n, p in enumerate(content):
        if p["type"] == "text":
            return [*content[:n], {**p, "text": block + p["text"]}, *content[n + 1:]]
    return [{"type": "text", "text": block}, *content]


def _cap_images(messages: list[dict], limit: int) -> None:
    """Не больше `limit` картинок на весь запрос (предел подключения, `profiles.max_images`): остаются самые
    свежие, прежние — пометкой DROPPED, чтобы модель знала о пропуске; в истории диалога фото целы."""
    left, dropped = max(limit, 0), CLEANER_DROPPED if limit == NO_IMAGES else DROPPED.format(limit)
    for m in reversed(messages):
        if not isinstance(m["content"], list):
            continue
        parts = []
        for p in reversed(m["content"]):
            if p["type"] == "image_url":
                if left:
                    left -= 1
                else:
                    p = {"type": "text", "text": dropped}
            parts.append(p)
        m["content"] = parts[::-1]


def _max_images(conn: "Connection | None", model: str) -> int:
    """Картинок на запрос хода: подключение через Cleaner — ни одной (NO_IMAGES: картинки истории — пометкой
    CLEANER_DROPPED), иначе предел профиля модели (`profiles.max_images`)."""
    if conn is None:
        return profiles.DEFAULT_MAX_IMAGES
    return NO_IMAGES if conn.routed else profiles.max_images(conn, model)


def _sees_images(conn: "Connection | None", model: str) -> bool:
    """Модель хода принимает изображения из результатов инструментов: не через Cleaner (картинки он не очищает) и
    `vision` задаёт профиль модели или паспорт подключения."""
    if conn is None or conn.cleaner or conn.routed:
        return False
    configured = model_options.get(conn, "chat", model).get("capabilities")
    if configured is not None:
        return "vision" in configured
    passport = connections.passport_of(conn) or {}
    return any(isinstance(m, dict) and m.get("id") == model
               and any(isinstance(c, dict) and c.get("name") == "vision" for c in m.get("caps") or ())
               for m in passport.get("models") or ())


def _refused_turns(rows, model: "str | None", *, oversized_text=None) -> set[str]:
    """id сообщений пользователя, на которые модель `model` (None — любая) ответила ошибкой, не написав ни слова:
    вероятно, она отказала самим вложениям (фото текстовой модели, документ больше её контекста). Ошибки, при которых
    запрос до модели не дошёл (UNSENT: скан не распознан, хранилище, карта занята), — не отказ: вложения остаются."""
    refused, asked = set(), []
    for row in rows:
        if row["role"] == "user":
            asked.append(row["id"])
            continue
        words = row["error"] or ""
        said = "" if row["content"] == words else row["content"]
        if (row["status"] == "error" and not said and model in (None, row["model"])
                and not (words or row["content"]).startswith((*UNSENT, upstream.DEPLOYMENT_DOWN))):
            refused.update(asked)
            if oversized_text is not None and asked and words.startswith(CONTEXT_WORDS) and not json.loads(row["tools"] or "[]"):
                oversized_text.add(asked[-1])
        asked = []
    return refused


def history_excerpt(text: str) -> str:
    """Выжимка для запросов следующих ходов (спека п. 29): длиннее HISTORY_RESULT_CHARS — первые
    HISTORY_RESULT_CHARS знаков и HISTORY_CUT, иначе текст как есть."""
    return text if len(text) <= HISTORY_RESULT_CHARS else text[:HISTORY_RESULT_CHARS] + HISTORY_CUT


def _tool_excerpt(text: str) -> str:
    """Выдержка для текущего ответа: начало и ссылки из пропущенной части, в пределах двух выдержек истории."""
    if len(text) <= HISTORY_RESULT_CHARS + len(TOOL_CONTEXT_CUT) or text.endswith(TOOL_CONTEXT_CUT):
        return text
    head = text[:HISTORY_RESULT_CHARS]
    included = web.links(head, max_length=HISTORY_RESULT_CHARS)
    links = ""
    for key, url in web.links(text, max_length=HISTORY_RESULT_CHARS).items():
        if key not in included and len(links) + len(url) + 1 <= HISTORY_RESULT_CHARS:
            links += "\n" + url
    excerpt = head + links + TOOL_CONTEXT_CUT
    return excerpt if len(excerpt) < len(text) else text


def _for_history(step: dict) -> str:
    """Результат шага прошлого ответа в запросах следующих ходов: `history_excerpt(_for_model(step))`. В ходе
    вызова, в паузе и в `messages.tools` — полный текст."""
    return history_excerpt(_for_model(step))


def _stored_summary(chat_id: str, rows) -> "tuple[str, int] | None":
    """Хранимый пересказ диалога (`chats.summary`) и номер строки `summary_upto` среди `rows` (`_messages`); нет
    пересказа или его строки среди выбранных — None."""
    row = state.DB.execute("SELECT summary, summary_upto FROM chats WHERE id = ?", (chat_id,)).fetchone()
    if row is None or row["summary"] is None:
        return None
    n = next((i for i, r in enumerate(rows) if r["id"] == row["summary_upto"]), None)
    return None if n is None else (row["summary"], n)


def _last_skill(chat_id: str, upto: str) -> "tuple[str, str] | None":
    """Последнее до `upto` включительно выбранное сообщение с навыком (`messages.skill`): (id, текст навыка — начало
    сообщения длиной `chars`); `upto` нет в диалоге — по всему диалогу."""
    where, args = "", (chat_id,)
    target = state.DB.execute("SELECT created, rowid FROM messages WHERE id = ? AND chat_id = ?",
                              (upto, chat_id)).fetchone()
    if target is not None:
        where, args = " AND (created, rowid) <= (?, ?)", (chat_id, target["created"], target["rowid"])
    row = state.DB.execute("SELECT id, content, skill FROM messages WHERE chat_id = ? AND unchosen = 0"
                           " AND skill IS NOT NULL" + where + " ORDER BY created DESC, rowid DESC LIMIT 1",
                           args).fetchone()
    if row is None:
        return None
    try:
        chars = int(json.loads(row["skill"])["chars"])
    except (ValueError, TypeError, KeyError):
        return None
    text = row["content"][:max(chars, 0)]
    return (row["id"], text) if text else None


def _summary_head(summary: str, skill: "str | None") -> str:
    """Начало запроса на месте пересказанной части: текст последнего навыка (решение 14 спеки) и SUMMARY_BLOCK."""
    return (skill + "\n\n" if skill else "") + SUMMARY_BLOCK.format(summary)


def _history_head(chat_id: str, rows, upto: str) -> "tuple[str, str, int, tuple[str, str] | None] | None":
    """Пересказ, который действует в запросе до `upto`: строка `summary_upto` среди `rows` и раньше `upto` (`upto`
    нет — раньше конца). Итог — (шапка `_summary_head`, пересказ, номер строки summary_upto, навык шапки (id, текст)
    или None) или None. Навык шапки — свойство пересказа: последний навык не позже `summary_upto` (его текст сжатие
    не пересказало); навык, вызванный после границы, шапку не меняет (начало запроса неизменно, п. 34)."""
    stored = _stored_summary(chat_id, rows)
    end = next((i for i, r in enumerate(rows) if r["id"] == upto), len(rows))
    if stored is None or stored[1] >= end:
        return None
    skill = _last_skill(chat_id, rows[stored[1]]["id"])
    return _summary_head(stored[0], skill[1] if skill else None), stored[0], stored[1], skill


def _without(content, text: str):
    """Сообщение без первого вхождения `text`: у строки и у текстовых частей."""
    if not text:
        return content
    if isinstance(content, str):
        return content.replace(text, "", 1)
    for n, p in enumerate(content):
        if p["type"] == "text" and text in p["text"]:
            return [*content[:n], {**p, "text": p["text"].replace(text, "", 1)}, *content[n + 1:]]
    return content


def _for_summary(chat_id: str, upto: str, turns: list[dict], ids: list, *,
                 keep_skill: bool = False) -> tuple[list[dict], str, "str | None"]:
    """Сообщения запроса до `upto` для пересказа: без шапки действующего пересказа и без текста последнего навыка
    внутри новой границы (решение 14). `ids` — id строк на каждое сообщение `turns`. Итог — (сообщения, прежний
    пересказ или "", текст навыка для новой шапки или None).
    Навык прежней шапки остаётся в новой, пока он последний внутри границы; иначе его текст идёт в расшифровку
    первым сообщением — его пересказывают, как другие ранние навыки. `keep_skill` — последний навык тоже
    пересказывается («Новый диалог с итогом»: у наследника шапки нет, навык живёт только в итоге)."""
    turns, seed, held = list(turns), "", None
    applied = _history_head(chat_id, _messages(chat_id), upto)
    if applied is not None and turns:
        stripped = _without(turns[0]["content"], applied[0])
        if stripped != turns[0]["content"]:
            turns[0] = {**turns[0], "content": stripped}
            seed, held = applied[1], applied[3]
    skill = None if keep_skill else _last_skill(chat_id, ids[-1][-1] if ids else upto)
    if skill is not None and held is not None and skill[0] == held[0]:
        return turns, seed, held[1]                    # навык шапки — всё ещё последний: дословно в новой шапке
    out = False
    if skill is not None:
        for j, t in enumerate(turns):
            if skill[0] not in ids[j]:
                continue
            stripped = _without(t["content"], skill[1])
            if stripped != t["content"]:
                turns[j], out = {**t, "content": stripped}, True
                break
    if held is not None:                               # навык шапки больше не последний — его пересказывают
        turns.insert(0, {"role": "user", "content": held[1]})
    return turns, seed, skill[1] if out else None


def _touch_summary(chat_id: str, created: float, rowid: int) -> None:
    """Сообщение (`created`, `rowid`) меняется или удаляется: пересказ, чья строка `summary_upto` исчезла или стоит не
    раньше него, сбрасывается (спека п. 30). Звать до удаления строк."""
    state.DB.execute("UPDATE chats SET summary = NULL, summary_upto = NULL, summary_at = NULL WHERE id = ?"
                     " AND summary_upto IS NOT NULL AND NOT EXISTS (SELECT 1 FROM messages m WHERE"
                     " m.id = chats.summary_upto AND m.chat_id = chats.id AND (m.created, m.rowid) < (?, ?))",
                     (chat_id, created, rowid))


def compose(chat_id: str, upto: str, model: "str | None" = None,
            max_images: int = profiles.DEFAULT_MAX_IMAGES, excerpts: "dict | None" = None,
            replacement: "tuple[str, list] | None" = None, ids: "list | None" = None) -> list[dict]:
    """Сообщения OpenAI диалога до `upto` включительно: только `done` и `stopped` и из ответов — выбранный вариант
    (`_messages`); сообщения
    пользователя подряд сливаются, картинок — не больше `max_images` на весь запрос. Найденное «Интернетом»
    (`messages.tools` ответа) — блоками web.history_block в начале сообщения пользователя перед этим ответом,
    без ролей `tool` и `tool_calls`. Вложения сообщения, на которое модель хода (`model`) ответила ошибкой без
    единого слова (`_refused_turns`), не уходят снова — пометкой REFUSED: иначе фото, отклонённое текстовой моделью,
    запирало бы диалог; «Ответить заново» убирает ответ-ошибку (`_new_variant`) и шлёт их, другая модель — тоже. Синхронно и без
    файлов (идёт в транзакции хода): картинки — частями с id media, данные — fill_photos после COMMIT. Большие
    вложения — выдержками `excerpts` (_content, knowledge.for_turn). Результаты инструментов — выжимкой
    `_for_history`. Действующий пересказ (`_history_head`) заменяет строки по `summary_upto` включительно шапкой в
    начале первого сообщения. `ids` получает на каждое сообщение итога список id строк, из которых оно собрано."""
    atts = _attachments(chat_id)
    rows = _messages(chat_id)
    oversized_text = set()
    refused = _refused_turns(rows, model, oversized_text=oversized_text) - {upto}
    head = _history_head(chat_id, rows, upto)
    out, sources = [], []
    for n, row in enumerate(rows):
        if head is not None and n <= head[2]:
            continue                                   # пересказано (`chats.summary`)
        if row["status"] in ("done", "stopped"):
            if row["role"] == "user":
                if row["id"] == upto and replacement is not None:
                    content = _content(replacement[0], replacement[1], excerpts)
                elif row["id"] in refused:
                    marks = "".join(REFUSED.format(a["name"]) + "\n" for a in atts.get(row["id"], []))
                    text = ("[Предыдущий запрос превысил окно контекста и не был обработан.]"
                            if row["id"] in oversized_text else row["content"])
                    content = _content(marks + text, [])
                else:
                    content = _content(row["content"], atts.get(row["id"], []), excerpts)
                if out and out[-1]["role"] == "user":
                    out[-1]["content"] = _merge(out[-1]["content"], content)
                    sources[-1].append(row["id"])
                else:
                    out.append({"role": "user", "content": content})
                    sources.append([row["id"]])
            else:
                # заметка (`note`, урезанный список MCP) модели не нужна — у неё нет и текста
                steps = [s for s in json.loads(row["tools"] or "[]") if "note" not in s]
                # шаги внутри части (`part`) — нет: её итог идёт шагом самой части (chat_parts)
                steps = [s for s in steps if "part" not in s]
                # автоматический блок знаний (`auto`) — только источники под ответом: модель получила его в ходе
                steps = [s for s in steps if not s.get("auto")]
                if steps and out and out[-1]["role"] == "user":
                    out[-1]["content"] = _prefix(web.history_block(steps, _for_history), out[-1]["content"])
                    if not row["content"]:
                        sources[-1].append(row["id"])
                if row["content"]:
                    out.append({"role": "assistant", "content": row["content"]})
                    sources.append([row["id"]])
        if row["id"] == upto:
            break
    if head is not None:                               # после цикла — снаружи блоков <web>
        if out and out[0]["role"] == "user":
            out[0]["content"] = _prefix(head[0], out[0]["content"])
        else:
            out.insert(0, {"role": "user", "content": head[0]})
            sources.insert(0, [rows[head[2]]["id"]])
    _cap_images(out, max_images)
    if ids is not None:
        ids.extend(sources)
    return out


def _read_photos(paths: dict) -> dict:
    """id media → data: URL; файла (или строки) нет — None. Без базы — для asyncio.to_thread;
    прочая OSError (шара недоступна) — наружу."""
    urls = {}
    for media_id, path in paths.items():
        try:
            data = path.read_bytes() if path is not None else None
        except FileNotFoundError:
            data = None
        urls[media_id] = None if data is None else "data:image/png;base64," + base64.b64encode(data).decode("ascii")
    return urls


async def fill_photos(chat_id: str, user_id: int, messages: list[dict], refs: "dict | None" = None) -> list[dict]:
    """Картинки сообщений compose — data: URL; файлы читаются в потоке. Фото, которого нет на
    шаре, — короткая пометка текстом: иначе каждый следующий ход диалога падал бы. `refs` (StreamTask.photos)
    получает data: URL → id media: пауза хода хранит картинки ссылкой (`photo_refs`)."""
    ids = {p["media_id"] for m in messages if isinstance(m["content"], list) for p in m["content"] if "media_id" in p}
    if not ids:
        return messages
    paths = {}
    for media_id in ids:
        try:
            paths[media_id] = media.path(user_id, media_id)
        except HTTPException:                        # строки media нет
            paths[media_id] = None
    urls = await asyncio.to_thread(_read_photos, paths)
    for media_id in sorted(m for m in ids if urls[m] is None):
        log.warning("чат %s: фото %s нет в хранилище — вместо него пометка", chat_id[:8], media_id)
    if refs is not None:
        refs.update({url: media_id for media_id, url in urls.items() if url})

    def part(p):
        if "media_id" not in p:
            return p
        url = urls[p["media_id"]]
        return {"type": "image_url", "image_url": {"url": url}} if url else {"type": "text", "text": NO_PHOTO}

    return [{**m, "content": [part(p) for p in m["content"]]} if isinstance(m["content"], list) else m
            for m in messages]


def photo_refs(messages: list[dict], refs: dict) -> list[dict]:
    """Обратное fill_photos для payload паузы: картинки, прочитанные этим ходом (`refs`: data: URL → id media), —
    снова частями с id media; продолжение прочитает файлы заново."""
    def part(p):
        url = p.get("image_url", {}).get("url") if p.get("type") == "image_url" else None
        return {"type": "image_url", "media_id": refs[url]} if url in refs else p

    return [{**m, "content": [part(p) for p in m["content"]]} if isinstance(m.get("content"), list) else m
            for m in messages]


today_line = chat_system.today_line


def _role(user_id: int, role_id: "str | None") -> "dict | None":
    """Роль диалога (`chats.role_id`); удалённая — None (триггер и так обнуляет столбец)."""
    return roles.get(user_id, role_id) if role_id else None


def ratio(conn: "Connection | None", model: str) -> float:
    """Знаков на токен пары «подключение, модель» по наблюдениям (`model_facts.ratio`, `note_usage`); нет
    наблюдений или подключения — DEFAULT_RATIO."""
    if conn is None:
        return DEFAULT_RATIO
    row = state.DB.execute("SELECT ratio FROM model_facts WHERE connection_id = ? AND model = ?",
                           (conn.id, model)).fetchone()
    return row[0] if row is not None and row[0] is not None else DEFAULT_RATIO


def estimate_tokens(messages: list[dict], ratio: float = DEFAULT_RATIO) -> int:
    """Токены сообщений: знаки текста и аргументов вызовов / `ratio` плюс 1000 на картинку."""
    chars, pics = 0, 0
    for m in messages:
        content = m["content"]
        chars += sum(len(tc["function"]["arguments"]) for tc in m.get("tool_calls", []))
        if content is None:                      # ответ ассистента одними вызовами инструментов
            continue
        if isinstance(content, str):
            chars += len(content)
            continue
        for part in content:
            if part.get("type") == "text":
                chars += len(part["text"])
            elif part.get("type") == "image_url":
                pics += 1
    return math.ceil(chars / ratio) + 1000 * pics


def _for_model(step: dict) -> str:
    """Результат шага для модели (`role: tool`): повтор — DUPLICATE, встроенный инструмент — chat_tools.for_model
    (его ошибка — не про интернет), остальное — web.for_model."""
    import chat_tools
    if step["kind"] == "duplicate":
        return DUPLICATE
    return chat_tools.for_model(step) if step["kind"] in chat_tools.KINDS else web.for_model(step)


def _chat_streams(chat_id: str) -> list["StreamTask"]:
    return [st for st in STREAMS.values() if st.chat_id == chat_id]


class CalculationIn(BaseModel):
    source: str = Field(max_length=chat_tables.MAX_CHARS)
    corrections: str = Field("", max_length=chat_tables.MAX_CHARS)
    key: str = ""
    column: str = ""
    group: str = ""
    where: dict[str, str] = Field(default_factory=dict, max_length=8)
    model: str = Field("", max_length=chat_tables.MAX_CHARS)


class ModelParametersIn(BaseModel):
    connection_id: int
    model: str = Field(min_length=1, max_length=MODEL_MAX)


def _busy(chat_id: str) -> None:
    """Идёт ответ через сервер — его поток или строка `streaming` (поток ещё не запущен: ход читает
    фото) — или ответ из браузера, который вкладка ещё читает. Идёт «Сжать сейчас» (COMPACTING) — тоже."""
    if chat_id in COMPACTING:
        raise HTTPException(409, {"code": "busy", "message": COMPACTING_BUSY})
    if _chat_streams(chat_id) or state.DB.execute(
            "SELECT 1 FROM messages WHERE chat_id = ? AND status = 'streaming' AND via = 'server' LIMIT 1",
            (chat_id,)).fetchone():
        raise HTTPException(409, {"code": "busy", "message": "ответ ещё идёт — дождитесь или остановите"})
    if any(_alive(r) for r in state.DB.execute(
            "SELECT via, status, alive_at FROM messages WHERE chat_id = ? AND status = 'streaming'", (chat_id,))):
        raise HTTPException(409, {"code": "busy", "message": "ответ ещё идёт в другой вкладке — дождитесь его"})


def _last_user(chat_id: str):
    """Последнее сообщение пользователя: ответы после него — варианты последнего ответа."""
    return state.DB.execute("SELECT id, created, rowid, content FROM messages WHERE chat_id = ? AND role = 'user'"
                            " ORDER BY created DESC, rowid DESC LIMIT 1", (chat_id,)).fetchone()


class EstimateIn(BaseModel):
    text: str = Field("", max_length=TEXT_MAX)
    attachment_ids: list[str] = Field(default_factory=list, max_length=ATTACH_MAX)
    skill_id: str | None = Field(None, min_length=1, max_length=64)     # навык в поле ввода (chat_skills.preview)
