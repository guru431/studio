"""Эталон настроек диалога, отправки в браузер и возобновления после паузы."""
import hashlib
import json

from .reference_conversation import conversation_title
from .reference_dialogs import skill_mark


def turn_parameters(profile, raw, reasoning, keep_none):
    sampling = json.loads(raw or "{}")
    params = dict(profile)
    params.update({k: v for k, v in sampling.items() if k != "reasoning_effort"})
    params.update({k: v for k, v in reasoning.items() if keep_none or v is not None})
    return sampling, params


def browser_turn(ids, url, model, messages, params, sampling, thinking):
    user_mid, answer_id = ids
    return {"user_message_id": user_mid, "assistant_message_id": answer_id, "url": url, "model": model,
            "messages": messages, "params": params, "sampling": list(sampling)} | (
                {"thinking": thinking} if thinking is not None else {})


def browser_answer(row, body):
    if (row["role"], row["via"]) != ("assistant", "browser"):
        return "conflict"
    if (row["status"], row["content"]) == (body.status, body.content):
        return "saved"
    return "new" if row["status"] == "streaming" else "conflict"


def browser_answer_fields(body):
    return {"error": (body.error or "").strip() or None if body.status == "error" else None,
            "usage": body.usage.model_dump(by_alias=True, exclude_none=True) if body.usage else None,
            "gen_ms": body.gen_ms, "total_ms": body.total_ms,
            "applied_parameters": body.applied_parameters.model_dump(exclude_none=True) if body.applied_parameters else None}


def dialog_title(previous, body, raw, maximum):
    if previous or body.regenerate:
        return previous or None
    if title := conversation_title(body.text, maximum):
        return title
    mark = skill_mark(raw)
    return mark["name"] if mark is not None else None


def dialog_model_changed(current, previous, protection):
    keys = ("connection_id", "model", "mcp_model_sid") + (("protected_used",) if protection else ())
    return any(current[key] != previous[key] for key in keys)


def dialog_patch_fields(body):
    sent, changes = body.model_fields_set, {}
    if "title" in sent:
        changes["title"] = (body.title or "").strip() or None
    if body.pinned is not None:
        changes["pinned"] = int(body.pinned)
    return changes


def dialog_profile_fields(body):
    sent, changes = body.model_fields_set, {}
    for key in ("web", "thinking"):
        if (value := getattr(body, key)) is not None:
            changes[key] = int(value)
    if "effort" in sent:
        changes["effort"] = body.effort
    if "sampling" in sent:
        changes["sampling"] = body.sampling.model_dump_json(exclude_none=True) if body.sampling else None
    if "role_id" in sent:
        changes["role_id"] = body.role_id
    return changes


def dialog_page_view(page, row, view, media, count, knowledge):
    return {**page, "chat": view, "media": media, "file_count": count, "knowledge": knowledge,
            "summary": {"upto": row["summary_upto"], "at": row["summary_at"]} if row["summary"] is not None else None}


def dialog_source_flags(out, row, conn, local, dropped, consent_free):
    result = out.copy()
    result["closed_connection_id"] = row["connection_id"] if conn is None else None
    if conn is None:
        result["connection_id"] = None
    result.update(local=local, dropped=dropped, cleaner=conn is not None and conn.cleaner,
                  routed=conn is not None and conn.routed, transcript_consent_free=consent_free,
                  web=bool(row["web"]), proxied=conn is not None and conn.proxied)
    return result


def turn_history_policy(history, accepts):
    if not accepts and any(a["message_role"] == "user" for group in history.values() for a in group):
        return "attachments"
    if any(a["cleaner_used"] for group in history.values() for a in group):
        return "cleaner"


def pending_answer(view, raw):
    answer = (raw or "").strip()
    if answer and (view["allow_text"] or answer in view["options"]):
        return answer


def pending_signature(pending_id, body):
    raw = json.dumps(["pending", pending_id, body.action, body.answer], ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(raw.encode()).hexdigest()


def pending_resume_fields(message, payload, kind, action, answer):
    return {"messages": payload["messages"], "content": message["content"], "steps": payload["steps"],
            "reasoning": message["reasoning"] or "", "reasoning_sec": message["reasoning_sec"] or 0.0,
            "usage": json.loads(message["usage"] or "{}"),
            "gen_sec": None if message["gen_ms"] is None else message["gen_ms"] / 1000,
            "spent_ms": message["total_ms"] or 0,
            "resume": {"kind": kind, "action": action, "answer": answer, **payload}}


def chat_prompt_date(d, zone, weekdays, months):
    label = "Москва" if zone == "Europe/Moscow" else zone
    return f"Сегодня {weekdays[d.weekday()]}, {d.day} {months[d.month - 1]} {d.year} года ({label})."


def chat_tool_rounds(row, default, minimum, maximum):
    try:
        value = int(row[0]) if row is not None else default
    except (TypeError, ValueError):
        return default
    return min(max(value, minimum), maximum)


def chat_history_excerpt(text, maximum, cut):
    return text if len(text) <= maximum else text[:maximum] + cut


def chat_summary_head(summary, skill, template):
    return (skill + "\n\n" if skill else "") + template.format(summary)
