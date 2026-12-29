"""Контракты файлов MCP, согласие владельца, проверка частичной загрузки и разбор сегментов речи."""
from .reference_binary import base64_data
from .reference_dialog_rules import mcp_upload_verified
from .reference_mcp import mcp_first_text, mcp_result_text
from .reference_mcp_activity import mcp_file_permission
from .reference_mcp_delivery import mcp_upload_ranges
from .reference_mcp_pipeline import mcp_clean_text
from .reference_mcp_registry import mcp_call_access
from .reference_mcp_session import mcp_cache_put
from .reference_mcp_work import mcp_attachment_consent


def mcp_check_invocation(state, request, checks, refused, off, web):
    selected = mcp_call_access(state, *request, checks)
    if selected == "server":
        raise refused("MCP выключен в этом диалоге")
    if selected == "off":
        raise refused(off)
    if selected == "denied":
        raise refused("Нет доступа к инструменту MCP")
    if selected == "protected":
        raise refused("Инструмент несовместим с защищённым источником", "protected")
    if selected == "web":
        raise refused(web)
    if selected == "search":
        raise refused("MCP недоступен для автоматического поиска")
    return selected


def mcp_allow_files(db, uid, row, body, labels, checks):
    upload, denied = labels
    mcp, routed, allowed, stamp, consent = checks
    sid = body.server_id
    item = mcp.row(uid, sid)
    if not item["enabled"]:
        raise mcp.refused("Подключение MCP не найдено", "not_found", 404)
    if body.allow and routed(uid, row["connection_id"]):
        raise mcp.refused("Вложения, защищённые Cleaner, нельзя передавать через MCP", "cleaner_forced")
    if body.allow and not allowed(uid, sid, upload):
        raise mcp.refused("Нет доступа к инструменту MCP")
    key = stamp(item["secret_enc"])
    data = mcp_attachment_consent(consent(row), sid, key, body.allow, denied)
    mcp_file_permission(db, data, row["id"])


def mcp_checked_bytes(value, maximum, refused):
    try:
        data = base64_data(value or "")
    except (ValueError, UnicodeError):
        raise refused("Неверные данные файла MCP", "invalid", 422) from None
    if not data or len(data) > maximum:
        raise refused(f"Файл MCP должен быть непустым и не больше {maximum >> 20} МиБ", "too_big", 413)
    return data


def mcp_prepare_file(session, kind, file, named, mcp, policy):
    if file.media_id is not None:
        item = mcp.row(session.uid, session.sid)
        policy.require_media(session.uid, policy.mcp_model_trusted(item), file.media_id)
        if kind != "image" or file.data is not None:
            raise mcp.refused("Выберите одно исходное фото", "invalid", 422)
        return None
    return file.name.strip() if named and isinstance(file.name, str) and file.name.strip() else None


def mcp_chunk_plan(plan, total, maximum, uploaded, refused):
    aid = uploaded(plan)["id"]
    ranges = mcp_upload_ranges(total, plan["structuredContent"].get("chunk_size"), maximum)
    if ranges is None:
        raise refused("MCP вернул неверные параметры загрузки")
    return aid, ranges


def mcp_chunk_receipt(code, part, aid, end, failed, refused):
    if code != 200:
        raise failed(code, part)
    if not mcp_upload_verified(part, aid, end):
        raise refused("MCP не подтвердил загрузку файла")


def mcp_transcript_source(result, speech, maximum):
    data = result.get("structuredContent")
    text = (mcp_result_text(data) if isinstance(data, dict) else "") or mcp_first_text(result, maximum)
    raw = speech._segments({"segments": data.get("segments")} if isinstance(data, dict) else {})
    if raw:
        parsed = [speech.Segment(s.start, s.end, s.speaker, mcp_clean_text(s.text, maximum)) for s in raw]
    else:
        parsed = speech.segments_from_srt(text) or speech.segments_from_labeled(text)
    return data if isinstance(data, dict) else None, text, parsed


def mcp_contract_headers(session, headers, content, content_type):
    result = {**session.headers(rpc=False), **(headers or {})}
    result["Accept"] = "application/json"
    if content is not None:
        result["Content-Type"] = content_type
    return result


def mcp_status_cached(cache, key, now, lifetime):
    hit = cache.get(key)
    if hit is not None and now() - hit[0] < lifetime:
        return hit[1]


def mcp_status_save(cache, key, value, now, maximum, failed):
    value = value or {"state": "down", "queue": 0, "message": failed}
    mcp_cache_put(cache, key, (now(), value), maximum)
    return value


def mcp_status_list(items, found):
    return {str(item["id"]): value for item, value in zip(items, found) if value is not None}
