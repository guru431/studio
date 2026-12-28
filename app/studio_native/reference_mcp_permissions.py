"""Повторная проверка перед отправкой, согласие на инструмент и получение результата MCP."""
from .reference_agent_json import json_decode, json_encode
from .reference_download_tickets import section_ticket
from .reference_mcp_registry import mcp_catalog_rule
from .reference_mcp_exchange import mcp_reached_query
from .reference_mcp_session import mcp_review, mcp_signature, mcp_without_specs
from .reference_tool_policy import mcp_source_current


def mcp_confirm_contract(db, calls, name):
    if name not in calls:
        return None
    session, _, _, spec = calls[name]
    mode, approved, _ = mcp_catalog_rule(db, session.sid)
    if mcp_review(spec, mode, approved) == "confirm":
        return mcp_signature(spec)


def mcp_confirmation_hint(task, name, sources, message):
    if name not in task.calls:
        return None
    session, tool, _, spec = task.calls[name]
    rules = sources.policy(session.sid) if session.owner_id is None else {}
    hint = sources.effective(spec, rules.get(tool))
    if task.catalog_confirmation(name):
        hint["confirm"] = {"message": message, "when": []}
    return hint


def mcp_reached_private(db, reached, protected):
    if reached & protected:
        return True
    query = mcp_reached_query(reached)
    return query is not None and db.execute(*query).fetchone() is not None


def mcp_adopt_search(task, kinds):
    if task.web_search_name is None:
        return kinds
    task.specs = mcp_without_specs(task.specs, (task.web_search_name,))
    return kinds if "search" in kinds else ["search", *kinds]


def mcp_media_source_check(uid, section, source, item, checks):
    tools, allowed, stamp, has_url = checks
    sid, name = source["server_id"], source["tool"]
    if (not item["enabled"] or name not in tools(section) or not allowed(uid, sid, name)
            or not mcp_source_current(item, source, stamp)):
        return "changed"
    if item["protected"] and has_url(source["arguments"]):
        return "url"


def mcp_pin_source(source, item, stamp, maximum):
    try:
        packed = json_encode(source, allow_nan=False)
    except (ValueError, RecursionError):
        return None
    if len(packed) <= maximum:
        return {**source, "stamp": stamp(item["secret_enc"]), "protected": bool(item["protected"])}


def mcp_repeat_target(uid, table, id, target, media, policy, row):
    if not policy.record(table, uid, id) and not any(policy.media_is_protected(uid, mid) for mid in media if mid):
        return True
    if not target or not row(uid, target["server_id"])["protected"]:
        return False
    target["protected"] = True
    return True


def mcp_create_ticket(session, section, kind, payload, security, now):
    encrypt, digest = security
    stamp = digest(session.stamp.decode())
    fields = [session.uid, session.sid, stamp, section, kind, now(), *payload]
    return encrypt(json_encode(fields, ensure_ascii=False)).decode()


def mcp_read_ticket(uid, section, encoded, kind, clock, security, row):
    if len(encoded) > 1024:
        raise ValueError
    decrypt, digest = security
    fields = json_decode(decrypt(encoded.encode()))
    now, ttl = clock
    sid, stamp, payload = section_ticket(fields, uid, section, kind, now(), ttl)
    item = row(uid, sid)
    if not item["enabled"] or stamp != digest(item["secret_enc"].decode()):
        raise ValueError
    return item, payload
