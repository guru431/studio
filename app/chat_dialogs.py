"""HTTP-маршруты списка, создания, изменения и удаления диалогов."""
import asyncio
import auth
import chat_projects
import chat_tables
import cleaner_client as cleaner
import cleaner_route
import clock
import connections
import json
import knowledge
import mcp_client
import mcp_sections
import mcp_sources
import media
import model_options
import operations
import profiles
import protected_policy
import re
import roles
import state
import uuid
from typing import Annotated, Any
from chat_context import _cancel, _stop_unstarted
from chat_core import (
    CalculationIn, ChatIn, ChatPatch, ChatsMoveIn, ModelParametersIn, _attachments, _busy, _chat_row,
    _chat_streams, _messages,
)
from chat_limits import NO_EFFORT, NO_THINKING, PROTECTED_OUT, PROTECTED_WEB, SUGGESTIONS_MAX, log
from chat_records import (
    _attachment_out, _chat_connection, _chat_out, _chat_pair, _chat_view, _message_out, _thinking_mode,
)
from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import Response

router = APIRouter()


@router.get("/chats", response_model=dict[str, Any])
async def list_chats(request: Request):
    import chat_list
    import chat_pending
    uid = request.state.user.id
    now = clock.NOW()
    chat_projects.expire(now)
    columns = ("c.id, c.user_id, c.title, c.connection_id, c.model, c.updated, c.protected_used,"
               " c.mcp_model_sid, c.pinned, c.project_id, c.seen, c.rowid AS sort_id")
    rows = state.DB.execute(
        "WITH visible AS MATERIALIZED (SELECT p.id, p.user_id, g.role" + chat_projects.PROJECTS +
        " WHERE " + chat_projects.VISIBLE + "), accessible AS ("
        f" SELECT {columns}, {chat_projects.DIALOG_WRITABLE} AS writable"
        f" FROM visible p JOIN chats c ON c.project_id = p.id WHERE {chat_projects.DIALOG_VISIBLE}"
        f" UNION ALL SELECT {columns}, 1 FROM chats c WHERE c.user_id = :uid AND c.project_id IS NULL AND c.deleted IS NULL)"
        " SELECT c.*, (SELECT MAX(created) FROM messages WHERE chat_id = c.id) AS last_message_at,"
        " m.role, m.status, m.via, m.alive_at, EXISTS (SELECT 1 FROM chat_pending p WHERE p.chat_id = c.id"
        " AND p.message_id = m.id AND p.resolved IS NULL AND p.created >= :since) AS asking"
        " FROM accessible c LEFT JOIN messages m ON m.rowid = (SELECT rowid FROM messages"
        " WHERE c.writable AND chat_id = c.id AND unchosen = 0 ORDER BY created DESC, rowid DESC LIMIT 1)"
        " ORDER BY c.updated DESC, c.sort_id DESC",
        {"uid": uid, "now": now, "since": now - chat_pending.PENDING_TTL_SEC})
    return {"items": [(_chat_out(row) | chat_list.marks(row) if row["writable"] else
                       {key: row[key] for key in ("id", "title", "updated", "project_id")} | {"readonly": True}
                       | ({"can_reclaim": True} if row["user_id"] == uid else {}))
                      | {"last_message_at": row["last_message_at"]} for row in rows]}


@router.post("/chats/check-table")
async def check_table(body: CalculationIn):
    try:
        return chat_tables.audit(**body.model_dump())
    except chat_tables.InputError as exc:
        raise HTTPException(422, {"code": "input", "message": str(exc)}) from None
    except (ValueError, RecursionError, chat_tables.csv.Error):
        raise HTTPException(422, {"code": "input", "message": "Проверьте имена столбцов, группы и условия отбора."}) from None


@router.post("/chats/model-parameters")
async def model_parameters(body: ModelParametersIn, request: Request):
    uid = request.state.user.id
    conn, model = _chat_pair(uid, body.connection_id, body.model)
    items = await connections.fetch_models(conn)
    wire = model_options.api_id(conn, "chat", model)
    item = next((item for item in items if item["id"] == wire), {})
    auth.recheck(request)
    _chat_pair(uid, body.connection_id, body.model)
    parameters = item.get("parameters", {})
    if not item or parameters:
        return parameters
    parameters = await connections.gateway_model_parameters(conn, wire)
    auth.recheck(request)
    _chat_pair(uid, body.connection_id, body.model)
    return parameters


@router.post("/chats", status_code=201)
async def create_chat(body: ChatIn, request: Request):
    operations.check(request.state.user.id)
    user = request.state.user
    if body.mcp_model_sid is not None:
        await mcp_sections.check_chat_model(user.id, body.mcp_model_sid, body.model)
        operations.check(user.id)
        cid, model = None, body.model
    else:
        conn, model = _chat_pair(user.id, body.connection_id, body.model)
        cid = conn.id
    thinking = body.thinking is not False
    pid = chat_projects.access(user.id, body.project_id, write=True)["id"] if body.project_id else chat_projects.inbox(user.id)
    chat_id, now = uuid.uuid4().hex, clock.NOW()
    sampling = body.sampling.model_dump_json(exclude_none=True) if body.sampling else None
    state.DB.execute("INSERT INTO chats(id, user_id, title, connection_id, model, created, updated, mcp_model_sid, seen,"
                     " project_id, sampling, thinking) VALUES (?, ?, NULL, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                     (chat_id, user.id, cid, model, now, now, body.mcp_model_sid, now, pid, sampling, thinking))
    log.info("чат %s: создан", chat_id[:8])
    return await _chat_view(user.id, _chat_row(user.id, chat_id))


async def _mcp_prompts(uid: int, ids: list[int]) -> list[dict]:
    """Подсказки (`prompts`) серверов набора `ids` по порядку — из кэша каталогов (`mcp_sources.catalog`), холодный
    ждёт `mcp_sources.DEFAULT_WAIT_SEC`; не ответивший сервер пропускается."""
    enabled = {item["id"]: item for item in mcp_client.servers(uid, enabled_only=True)}
    items = [enabled[sid] for sid in ids if sid in enabled]

    async def one(item):
        session = mcp_client.Session(item, uid=uid)
        try:
            return (await mcp_sources.catalog(session, mcp_sources.DEFAULT_WAIT_SEC)).prompts
        except (HTTPException, TimeoutError):
            return []
        except Exception as exc:                     # сбой одного сервера не роняет подсказки; текст — никуда
            log.warning("mcp %d: подсказки не прочитаны (%s)", item["id"], type(exc).__name__)
            return []
        finally:
            await session.close()

    found = await asyncio.gather(*(one(item) for item in items))
    return [{"title": p["title"] or p["name"], "text": p["description"], "source": "mcp", "server": item["name"],
             "prompt": {"sid": item["id"], "name": p["name"], "arguments": p["arguments"]}}
            for item, prompts in zip(items, found) for p in prompts]


@router.get("/chats/suggestions")
async def suggestions(request: Request, connection_id: "int | None" = None, model: str = "", chat_id: str = "",
                      mcp_model_sid: "int | None" = None):
    """Подсказки пустого экрана (не больше SUGGESTIONS_MAX): профиль подключения (`profiles.suggestions_of`), затем
    `prompts` MCP диалога; новый диалог (`chat_id` пуст) — подключение `connection_id` и MCP по умолчанию.
    Подсказка MCP несёт `prompt` — её текст страница берёт POST /api/mcp/{sid}/prompt. `model` — пара чипа, профиль
    один на подключение."""
    uid = request.state.user.id
    if chat_id:
        row = _chat_row(uid, chat_id)
        conn = _chat_connection(uid, row["connection_id"])
    else:
        row = {"mcp_ids": "[]", "mcp_off": "[]", "mcp_model_sid": mcp_model_sid}
        conn = _chat_connection(uid, connection_id)
    out = []
    if conn is None:
        _, model_tool = await mcp_sections.chat_source(uid, row["mcp_model_sid"])
        if not mcp_sections.chat_controls(model_tool)["mcp_ok"]:
            return out
    else:
        out = [{"title": s["title"], "text": s["text"], "source": "profile"} for s in profiles.suggestions_of(conn)]
    if len(out) < SUGGESTIONS_MAX:
        out += await _mcp_prompts(uid, mcp_sources.dialog_servers(uid, row, conn))
    return out[:SUGGESTIONS_MAX]


def _page(chat_id: str, limit: int, before: str | None, since: str | None):
    """Курсор — id вопроса. Время и rowid берём из того же диалога при каждом чтении."""
    bound, args = "", [chat_id]
    if before is not None or since is not None:
        point = state.DB.execute("SELECT created, rowid FROM messages WHERE chat_id = ? AND id = ?"
                                 " AND role = 'user' AND unchosen = 0",
                                 (chat_id, before if before is not None else since)).fetchone()
        if before is not None:
            if point is None:
                raise HTTPException(404, {"code": "gone", "message": "такого сообщения нет"})
            bound = " AND (created, rowid) < (?, ?)"
            args.extend(point)
        elif point is None:
            since = None  # первый загруженный ход удалили, открываем свежий конец
    result, count = [], 0
    rows = state.DB.execute("SELECT rowid, * FROM messages WHERE chat_id = ?" + bound +
                            " ORDER BY created DESC, rowid DESC", args)
    for row in rows:
        result.append(row)
        if not row["unchosen"]:
            count += 1
        if row["id"] == since:
            since = None
        if row["role"] == "user" and count >= limit and since is None:
            if next(rows, None) is not None:
                return result[::-1], row["id"]
            break
    return result[::-1], None


# Только публичные поля, которые читает projectSources в session-sources.js.
SOURCE_FIELDS = {"search": ("query",), "page": ("url", "title"), "youtube": ("url", "title"),
                 "knowledge": ("sources",), "mcp": ("server", "tool")}


def _prior(chat_id, start):
    """Сводка ранних ходов для счётчиков, источников, ожидания сканов и согласия на передачу файлов."""
    import ocr
    args = (chat_id, start["created"], start["rowid"])
    count, usage, tokens, sources = 0, {}, None, {}
    for m in state.DB.execute(
            "SELECT unchosen, role, usage, tools, status FROM messages WHERE chat_id = ?"
            " AND (created, rowid) < (?, ?) ORDER BY created, rowid", args):
        count += not m["unchosen"]
        if m["role"] != "assistant":
            continue
        if m["usage"] and m["status"] != "streaming":
            values = json.loads(m["usage"])
            for key in ("in", "out", "cached"):
                if isinstance(values.get(key), int):
                    usage[key] = usage.get(key, 0) + values[key]
            if isinstance(values.get("in"), int) and isinstance(values.get("out"), int):
                tokens = (tokens or 0) + values["in"] + values["out"]
        if m["tools"]:
            for step in json.loads(m["tools"]):
                if step.get("error") or step.get("refused") or step.get("waiting"):
                    continue
                fields = SOURCE_FIELDS.get(step.get("kind"))
                if fields:
                    source = {k: step[k] for k in ("kind", *fields) if k in step}
                    sources[json.dumps(source)] = source
    names, scans = [], []
    for a in state.DB.execute(
            "SELECT a.name, s.id, s.state FROM attachments a JOIN messages m ON m.id = a.message_id"
            " LEFT JOIN scans s ON s.attachment_id = a.id AND s.user_id = a.user_id AND s.deleted IS NULL"
            " AND a.kind = 'document' AND a.text IS NULL"
            " WHERE m.chat_id = ? AND (m.created, m.rowid) < (?, ?) AND m.unchosen = 0"
            " ORDER BY m.created, m.rowid, a.created, a.rowid", args):
        names.append(a["name"])
        if a["state"] in ocr.RUNNING:
            scans.append(a["id"])
    return {"count": count, "usage": usage, "tokens": tokens, "sources": list(sources.values()),
            "names": list(dict.fromkeys(names)), "scans": scans}


@router.get("/chats/{chat_id}", response_model=dict[str, Any])
async def get_chat(chat_id: str, request: Request, limit: Annotated[int | None, Query(ge=1, le=100)] = None,
                   before: str | None = None, since: str | None = None):
    import chat_info
    import chat_pending
    import mcp_files
    import ocr
    from my_files import stored_preview_kind

    uid = request.state.user.id
    row = _chat_row(uid, chat_id)
    if (before is not None and since is not None) or (limit is None and (before is not None or since is not None)):
        raise HTTPException(422, {"code": "invalid", "message": "неверная граница страницы"})
    if before is None:
        view = await _chat_view(uid, row)
        if row["mcp_model_sid"] is not None:
            auth.recheck(request)
            row = _chat_row(uid, chat_id)
    # Истечение паузы меняет шаг ответа в messages до чтения самой страницы.
    pending = chat_pending.open_views(chat_id)
    page = {}
    if limit is None:
        rows = _messages(chat_id, variants=True)
    else:
        rows, cursor = _page(chat_id, limit, before, since)
        page = {"before": cursor}
        if before is None and cursor:
            page["prior"] = _prior(chat_id, rows[0])
    atts = _attachments(chat_id, rows if limit is not None else None)
    all_atts = [a for group in atts.values() for a in group]
    scans, sources, rescan = {}, set(), set()
    docs = [a["id"] for a in all_atts if a["kind"] == "document"]
    if docs:
        # одним запросом: идущие сканы вложений (`ocr`) и кончившиеся с нераспознанными страницами (`rescan`)
        marks = ",".join("?" * len(docs))
        for scan in state.DB.execute(
                f"SELECT s.attachment_id, s.id, s.state, EXISTS (SELECT 1 FROM scan_pages p WHERE p.scan_id = s.id"
                f" AND p.state IN ('failed', 'waiting')) AS unread FROM scans s WHERE s.user_id = ? AND s.deleted IS NULL"
                f" AND s.attachment_id IN ({marks}) ORDER BY s.created, s.rowid", (uid, *docs)):
            if scan["state"] in ocr.RUNNING:
                scans.setdefault(scan["attachment_id"], []).append(scan["id"])
            elif scan["unread"]:
                rescan.add(scan["attachment_id"])
        rescan -= set(scans)
    linked = {a["source_transcript_id"] for a in all_atts if a["source_transcript_id"] is not None}
    if linked:
        marks = ",".join("?" * len(linked))
        sources = {r[0] for r in state.DB.execute(
            f"SELECT id FROM transcripts WHERE user_id = ? AND deleted IS NULL AND id IN ({marks})", (uid, *linked))}
    excerpts = set(knowledge.big_attachments(chat_id)) if docs else set()
    views = {a["id"]: _attachment_out(a, scans, sources, rescan, excerpts) for a in all_atts}
    for a in all_atts:
        if a["message_role"] != "assistant" or not a["mime"]:
            continue
        if a["artifact_name"]:
            views[a["id"]]["saved_to_project"] = True
        kind = stored_preview_kind(a["name"], a["mime"])
        if kind and not (kind in ("html", "svg") and row["protected_used"]):
            views[a["id"]]["preview_kind"] = kind
    servers = mcp_files.chat_result_servers(uid, row)
    def file_step(step):
        return mcp_files.chat_result(uid, row, step, servers=servers, with_previews=True)

    page["messages"] = _with_variants(rows, [_message_out(
        m, atts.get(m["id"], []), views, pending, file_step=file_step) for m in rows])
    if before is not None:
        return page
    return {**page, "chat": view, "media": mcp_files.media_of(chat_id),
            "file_count": len(chat_info.file_items(uid, row, servers=servers)),
            "knowledge": knowledge.chat_kbs(uid, chat_id),        # базы знаний диалога (чип «Знания»)
            # хранимый пересказ (отметка в ленте после сообщения `upto`); текст — GET …/summary
            "summary": {"upto": row["summary_upto"], "at": row["summary_at"]} if row["summary"] is not None else None}


def _with_variants(rows, out: list[dict]) -> list[dict]:
    """Выбранные сообщения для страницы; у ответа с вариантами (ответы ассистента после одного сообщения пользователя,
    невыбранные — `messages.unchosen`) — `variants`: все варианты по порядку, выбранный среди них."""
    shown, group = [], []

    def close():
        if len(group) > 1:
            variants = [dict(item) for _, item in group]
            for message, item in group:
                if not message["unchosen"]:
                    item["variants"] = variants
        group.clear()

    for message, item in zip(rows, out):
        if message["role"] == "user":
            close()
        else:
            group.append((message, item))
        if not message["unchosen"]:
            shown.append(item)
    close()
    return shown


def _tool_names(raw: dict) -> dict:
    """{sid: [имена]} из PATCH: ключ — id сервера, имена — по mcp_client.NAME, не больше 16×128."""
    if any(not re.fullmatch(r"[1-9][0-9]{0,17}", sid) or len(names) > mcp_client.MAX_TOOLS
           or any(not mcp_client.NAME.fullmatch(name) for name in names) for sid, names in raw.items()):
        raise mcp_client.refused("Неверный список инструментов MCP", "invalid", 422)
    return {sid: sorted(set(names)) for sid, names in raw.items() if names}


def _patch_mcp(uid: int, row, body: ChatPatch, changes: dict) -> None:
    """MCP диалога: `mcp_ids` (явно включённые; общий id снимается из `mcp_off`), `mcp_off`, `mcp_tools_off`,
    `mcp_tools_on` — полной заменой; явно включённые инструменты лежат в `chats.mcp_tools_off` под ключом
    `mcp_sources.ON`. Любая смена сбрасывает подтверждение «расшифровка и внешние сервисы» (`web_consent`)."""
    ids = json.loads(row["mcp_ids"])
    if body.mcp_ids is not None:
        mcp_client.selected(uid, body.mcp_ids)
        ids = body.mcp_ids
        changes["mcp_ids"] = json.dumps(ids)
    off = json.loads(row["mcp_off"])
    if body.mcp_off is not None:
        if any(type(sid) is not int for sid in body.mcp_off) or len(set(body.mcp_off)) != len(body.mcp_off):
            raise mcp_client.refused("Неверный список выключенных MCP", "invalid", 422)
        off = body.mcp_off
    if body.mcp_off is not None or body.mcp_ids is not None:
        changes["mcp_off"] = json.dumps(sorted(set(off) - set(ids)))
    tools = json.loads(row["mcp_tools_off"])
    on = tools.pop(mcp_sources.ON, {})
    if body.mcp_tools_off is not None or body.mcp_tools_on is not None:
        tools = _tool_names(body.mcp_tools_off) if body.mcp_tools_off is not None else tools
        on = _tool_names(body.mcp_tools_on) if body.mcp_tools_on is not None else on
        changes["mcp_tools_off"] = json.dumps({**tools, **({mcp_sources.ON: on} if on else {})}, sort_keys=True)
    if any(changes.get(key, row[key]) != row[key] for key in ("mcp_ids", "mcp_off", "mcp_tools_off")):
        changes["web_consent"] = None


@router.patch("/chats/{chat_id}")
async def patch_chat(chat_id: str, body: ChatPatch, request: Request, cancel_pending: bool = False):
    import chat_pending
    uid = request.state.user.id
    if body.model_fields_set == {"project_id"} and body.project_id in (None, chat_projects.inbox(uid)):
        row = _chat_row(uid, chat_id, write=False)
        if row["project_id"] != chat_projects.inbox(uid):
            _busy(chat_id)
            operations.check(uid)
            with state.transaction():
                if chat_pending.open_views(chat_id):
                    if not cancel_pending:
                        raise HTTPException(409, {"code": "busy", "can_cancel_pending": True,
                                                  "message": "сначала ответьте на вопрос или снимите паузу диалога"})
                    chat_pending.supersede(chat_id)
                state.DB.execute("UPDATE chats SET project_id=? WHERE id=? AND user_id=?",
                                 (chat_projects.inbox(uid), chat_id, uid))
        return await _chat_view(uid, _chat_row(uid, chat_id))
    _chat_row(uid, chat_id)
    sent, changes = body.model_fields_set, {}
    if "title" in sent:
        changes["title"] = (body.title or "").strip() or None
    if body.pinned is not None:
        changes["pinned"] = int(body.pinned)
    if body.mcp_model_sid is not None:
        row = _chat_row(uid, chat_id)
        conn = _chat_connection(uid, row["connection_id"])
        if conn is not None and (conn.cleaner or conn.routed):
            raise mcp_client.refused("Диалог с Cleaner нельзя переключить на MCP", "cleaner_forced")
        await mcp_sections.check_chat_model(uid, body.mcp_model_sid, body.model)
        operations.check(uid)
        current = _chat_row(uid, chat_id)
        if (current["connection_id"], current["model"], current["mcp_model_sid"], current["protected_used"]) != (
                row["connection_id"], row["model"], row["mcp_model_sid"], row["protected_used"]):
            raise mcp_client.refused("Диалог изменился — выберите модель заново", "changed")
        if current["protected_used"] and not protected_policy.mcp_model_trusted(mcp_client.row(uid, body.mcp_model_sid)):
            raise mcp_client.refused(PROTECTED_OUT, "protected")
        _busy(chat_id)
        changes.update(connection_id=None, model=body.model, mcp_model_sid=body.mcp_model_sid)
    elif ("connection_id" in sent and body.connection_id is not None) or ("model" in sent and (body.model or "").strip()):
        row = _chat_row(uid, chat_id)
        conn_id = body.connection_id if body.connection_id is not None else row["connection_id"]
        conn, model = _chat_pair(uid, conn_id, body.model if (body.model or "").strip() else row["model"])
        if row["protected_used"] and not protected_policy.api_model_trusted(conn):
            raise mcp_client.refused(PROTECTED_OUT, "protected")
        changes["connection_id"], changes["model"], changes["mcp_model_sid"] = conn.id, model, None
    row = _chat_row(uid, chat_id)
    destination = dict(row) | changes
    conn = _chat_connection(uid, destination["connection_id"])
    sid = destination["mcp_model_sid"]
    if sid is not None and (body.web or body.effort is not None or body.thinking is not None):
        item, model_tool = await mcp_sections.chat_source(uid, sid)
        auth.recheck(request)
        if dict(_chat_row(uid, chat_id)) != dict(row):
            raise mcp_client.refused("Диалог изменился — повторите настройку", "changed")
    else:
        item = model_tool = None
    controls = mcp_sections.chat_controls(model_tool)
    _patch_mcp(uid, row, body, changes)
    if body.web is not None:
        if body.web and conn is not None and conn.cleaner:
            raise cleaner.refused("Интернет недоступен в подключении Cleaner: поисковые запросы уходят отдельно")
        if body.web and (row["protected_used"] or (item is not None and item["protected"])):
            raise HTTPException(409, {"code": "protected", "message": PROTECTED_WEB})
        if body.web and not cleaner_route.web_allowed(conn):   # флажок администратора: веб — только через Cleaner
            raise HTTPException(409, {"code": "cleaner_web", "message": cleaner_route.WEB_ONLY})
        if body.web and sid is not None and not controls["mcp_ok"]:
            raise mcp_client.refused("Модель MCP не объявляет поддержку инструментов")
        changes["web"] = int(body.web)
    if body.thinking is not None:
        # по паре, какой она станет; смена пары кнопку не сбрасывает — у модели без поддержки она хранится
        model = destination["model"]
        if not (_thinking_mode(conn, model) if conn is not None else controls["thinking_ok"]):
            raise HTTPException(409, {"code": "no_thinking", "message": NO_THINKING})
        changes["thinking"] = int(body.thinking)
    if "effort" in sent:
        # по подключению, каким оно станет; null — сброс. Смена подключения или модели уровень не сбрасывает:
        # непринимающему подключению он не уходит (profiles.effort_params)
        effort_ok = profiles.effort_ok(conn) if conn is not None else body.effort in controls["effort_levels"]
        if body.effort is not None and not effort_ok:
            raise HTTPException(409, {"code": "no_effort", "message": NO_EFFORT})
        changes["effort"] = body.effort
    if "sampling" in sent:
        changes["sampling"] = body.sampling.model_dump_json(exclude_none=True) if body.sampling else None
    if "role_id" in sent:
        if body.role_id is not None and roles.get(uid, body.role_id) is None:
            raise HTTPException(404, roles.GONE)
        changes["role_id"] = body.role_id
    if "mcp_ids" in changes or "connection_id" in changes:
        row = _chat_row(uid, chat_id)
        ids = body.mcp_ids if body.mcp_ids is not None else mcp_client.present(uid, row["mcp_ids"])
        cid = changes.get("connection_id", row["connection_id"])
        conn = _chat_connection(uid, cid)
        if ids and not changes.get("mcp_model_sid", row["mcp_model_sid"]) and (conn is None or not conn.proxied or conn.cleaner):
            raise mcp_client.refused("MCP доступен для моделей через сервер, кроме Cleaner")
    if "project_id" in body.model_fields_set:
        operations.check(uid)
        pid = chat_projects.access(uid, body.project_id or chat_projects.inbox(uid), write=True)["id"]
        if pid != _chat_row(uid, chat_id)["project_id"]:
            _busy(chat_id)
            if chat_pending.open_views(chat_id):
                raise HTTPException(409, {"code": "busy", "message": "сначала ответьте на вопрос или снимите паузу диалога"})
            changes["project_id"] = pid
    if changes:
        cols = ", ".join(f"{k} = ?" for k in changes)        # имена — из кода выше, не из запроса
        state.DB.execute(f"UPDATE chats SET {cols} WHERE id = ?", (*changes.values(), chat_id))
    return await _chat_view(uid, _chat_row(uid, chat_id))


@router.post("/chats/move")
async def move_chats(body: ChatsMoveIn, request: Request):
    """Свои диалоги (кроме корзины) с подключения `from_connection_id` (null — удалённого) — одним `UPDATE` на пару
    раздела «Чат» (`sections.resolve`: чужое и закрытое группами — 404, неотмеченная модель — 422). Диалог с MCP на
    модель без MCP (прямую или Cleaner) не переводится — как PATCH диалога: `kept` — их число."""
    uid = request.state.user.id
    conn, model = _chat_pair(uid, body.connection_id, body.model)
    rows = state.DB.execute("SELECT id, mcp_ids, protected_used FROM chats WHERE user_id = ? AND deleted IS NULL"
                            " AND mcp_model_sid IS NULL AND connection_id IS ?", (uid, body.from_connection_id)).fetchall()
    mcp_ok = conn.proxied and not conn.cleaner
    trusted = protected_policy.api_model_trusted(conn)
    ids = [r["id"] for r in rows if (trusted or not r["protected_used"])
           and (mcp_ok or not mcp_client.present(uid, r["mcp_ids"]))]
    if ids:
        state.DB.execute(f"UPDATE chats SET connection_id = ?, model = ? WHERE user_id = ? AND id IN ({','.join('?' * len(ids))})",
                         (conn.id, model, uid, *ids))
    log.info("владелец %s: диалогов переведено %d, оставлено %d", uid, len(ids), len(rows) - len(ids))
    return {"moved": len(ids), "kept": len(rows) - len(ids)}


@router.delete("/chats/{chat_id}", status_code=204)
async def delete_chat(chat_id: str, request: Request, empty: str = ""):
    """Диалог — в корзину (`deleted`, trash.py): идущие ответы останавливаются, строки и файлы остаются до `purge`.
    `?empty=1` — только диалог без сообщений, сразу окончательно (страница убирает созданный под первый ход, который
    не прошёл), иначе 409 `not_empty`."""
    uid = request.state.user.id
    _chat_row(uid, chat_id)
    if empty == "1":                                 # проверка и удаление — без await между ними: ход не вклинится
        if state.DB.execute("DELETE FROM chats WHERE id = ? AND NOT EXISTS (SELECT 1 FROM messages WHERE chat_id = ?)",
                            (chat_id, chat_id)).rowcount != 1:
            raise HTTPException(409, {"code": "not_empty", "message": "в диалоге уже есть сообщения"})
        cleaner.forget(uid, chat_id)
        log.info("чат %s: удалён пустым", chat_id[:8])
        return Response(status_code=204)
    # сначала метка: новый ход, push и «В работе» диалог уже не видят; потом остановка идущих
    state.DB.execute("UPDATE chats SET deleted = ? WHERE id = ? AND user_id = ? AND deleted IS NULL",
                     (clock.NOW(), chat_id, uid))
    cleaner.forget(uid, chat_id)
    _stop_unstarted({chat_id})                       # ход, дочитав фото, модель уже не зовёт
    await _cancel(_chat_streams(chat_id))
    log.info("чат %s: в корзине", chat_id[:8])
    return Response(status_code=204)


async def purge(user_id: int, item_id: str) -> None:
    """Окончательно: диалог, его сообщения и вложения, медиа диалога (каскадом); файл, на который ссылается другая
    запись истории, остаётся. Диалога уже нет — ничего."""
    if state.DB.execute("SELECT 1 FROM chats WHERE id = ? AND user_id = ?", (item_id, user_id)).fetchone() is None:
        return
    cleaner.forget(user_id, item_id)
    _stop_unstarted({item_id})
    await _cancel(_chat_streams(item_id))
    media_ids = {r["media_id"] for r in state.DB.execute(
        "SELECT a.media_id FROM attachments a JOIN messages m ON m.id = a.message_id WHERE m.chat_id = ?"
        " UNION SELECT media_id FROM chat_media WHERE chat_id = ?", (item_id, item_id))}
    state.DB.execute("DELETE FROM chats WHERE id = ? AND user_id = ?", (item_id, user_id))   # всё прочее — каскадом
    for media_id in media_ids:
        if not media.referenced(user_id, media_id):
            await media.delete_async(user_id, media_id)
    log.info("чат %s: удалён", item_id[:8])
