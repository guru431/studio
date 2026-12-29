"""Проверки перед отправкой инструментов, выбор получателя и продление заданий MCP."""
from .reference_mcp_activity import mcp_active_owner
from .reference_mcp_models import mcp_image_budget
from .reference_mcp_work import mcp_run_size
from .reference_mcp import chat_message_limit, chat_text_layout, fit_chat_text


def mcp_model_messages(tool, messages, limits, refused):
    maximum, image, total = limits
    if len(messages) > chat_message_limit(tool, maximum):
        raise refused("Контекст превышает предел модели MCP. Продолжите в новом диалоге", "too_large", 413)
    fitted = fit_chat_text(messages, chat_text_layout(tool, maximum))
    if fitted is None:
        raise refused("Текст сообщения превышает предел схемы модели MCP", "too_large", 413)
    if not mcp_image_budget(fitted, image, total):
        raise refused("Фото превышают предел модели MCP", "too_large", 413)
    return fitted


def mcp_model_recipient(sid, item, target, model, handlers):
    stamp, selection, refused = handlers
    if target != (item["url"], stamp(item["secret_enc"])):
        raise refused("Подключение MCP изменилось — отправьте запрос заново", "changed")
    chosen = selection(sid, "chat")
    if chosen is not None and model not in chosen:
        raise refused("Эта модель MCP недоступна для чата. Выберите другую модель.")


def mcp_model_current(uid, sid, current, item, allowed):
    return bool(current["enabled"] and allowed(uid, sid, "llm_ask") and current["secret_enc"] == item["secret_enc"]
                and current["url"] == item["url"])


def mcp_cancel_allowed(uid, sid, current, target, stamp, allowed):
    return bool(current["enabled"] and target == (current["url"], stamp(current["secret_enc"]))
                and allowed(uid, sid, "job_cancel"))


def mcp_section_invocation(session, name, args, section_tool, allow, allowed, mcp):
    if allow is not None and not allow():
        raise mcp.refused("Подключение или права MCP изменились")
    if section_tool and not allowed(session.uid, session.sid, name):
        raise mcp.refused("Нет доступа к инструменту MCP")
    if section_tool and mcp.row(session.uid, session.sid)["protected"] and mcp.has_url(args):
        raise mcp.refused(mcp.URL_REFUSED, "protected")


def mcp_section_request(section, identity, body, names, stamp, limits, handlers):
    uid, sid, item = identity
    mcp, fingerprint, source, allowed = handlers
    long_max, params_max = limits
    mcp.require_destination(item["url"])
    if stamp is not None and stamp != fingerprint(item["secret_enc"]):
        raise mcp.refused("Подключение или права MCP изменились")
    if body.origin is not None:
        if section != "speech" or body.record or body.files or body.voice_id:
            raise mcp.refused("Неверные параметры инструмента MCP", "invalid", 422)
        source(uid, body.origin, item["url"])
    try:
        measured = mcp_run_size(section, body.record, body.arguments, long_max)
    except (ValueError, RecursionError):
        raise mcp.refused("Неверные параметры инструмента MCP", "invalid", 422) from None
    if measured is None:
        raise mcp.refused("Текст озвучки больше 200 000 знаков", "too_big", 413)
    long_speech, size = measured
    if body.tool not in names or size > params_max or not allowed(uid, sid, body.tool):
        raise mcp.refused("Инструмент недоступен в этом разделе MCP", "invalid", 422)
    if item["protected"] and mcp.has_url(body.arguments):
        raise mcp.refused(mcp.URL_REFUSED, "protected")
    return long_speech


def mcp_history_target(db, row, now, timeout, handlers, finish):
    mcp, fingerprint, allowed, denied = handlers
    stop, end = finish
    rid, uid, sid = row["id"], row["user_id"], row["server_id"]
    if not mcp_active_owner(db, uid):
        stop(uid)
        return None
    if now() - row["created"] > timeout:
        end(rid, "failed", "Истекло время ожидания задания MCP")
        return None
    try:
        item = mcp.row(uid, sid)
        mcp.require_destination(item["url"])
        if item["enabled"] and row["stamp"] == fingerprint(item["secret_enc"]) and allowed(uid, sid, row["tool"]):
            return item
    except denied:
        pass
    end(rid, "failed", "Подключение или права MCP изменились")


def mcp_result_location(uid, server, tool, entry, rules, handlers):
    ids, types = rules
    allowed, valid = handlers
    if not allowed(uid, server["id"], tool):
        return None
    if "path" in entry:
        if not valid(entry["path"], tool):
            return None
        return entry["path"], None
    aid = entry.get("aid")
    if not isinstance(aid, str) or not ids.fullmatch(aid):
        return None
    mime = entry.get("mime")
    return aid, mime if mime in types else "application/octet-stream"
