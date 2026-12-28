"""Сохранение каталогов и отбор инструментов и моделей MCP для разделов."""
from .reference_mcp_session import mcp_section_tools
from .reference_mcp_pipeline import mcp_selected_models, mcp_model_settings
from .reference_mcp_exchange import mcp_saved_models, mcp_policy_rows
from .reference_dialog_rules import mcp_section_gate
from .reference_section_tools import section_offer
from .reference_agent_json import json_decode, json_encode


def mcp_model_selection(db, sid, section):
    saved = db.execute("SELECT models FROM mcp_section_models WHERE server_id=? AND section=?", (sid, section)).fetchone()
    return json_decode(saved["models"]) if saved is not None else None


def mcp_catalog_choices(db, sid, tools, sections):
    rows = db.execute("SELECT section, models FROM mcp_section_models WHERE server_id=?", (sid,))
    return mcp_model_settings(tools, sections, mcp_saved_models(rows))


def mcp_choose_models(db, sid, section, models, limit):
    if models is None:
        db.execute("DELETE FROM mcp_section_models WHERE server_id=? AND section=?", (sid, section))
    else:
        chosen = mcp_selected_models(models, section, limit)
        if chosen is None:
            return False
        db.execute("INSERT INTO mcp_section_models(server_id,section,models) VALUES(?,?,?)"
                   " ON CONFLICT(server_id,section) DO UPDATE SET models=excluded.models",
                   (sid, section, json_encode(chosen, ensure_ascii=False)))
    return True


def mcp_read_policy(db, sid):
    return mcp_policy_rows(db.execute("SELECT tool, open_world, confirm FROM mcp_tool_policy WHERE server_id = ?", (sid,)))


def mcp_rotated_stamp(db, prefix, digest):
    row = db.execute("SELECT value FROM settings WHERE key = ?", (prefix + digest,)).fetchone()
    return row[0] if row is not None else digest


def mcp_catalog_offers(section, tools, source, options, maximum, checks):
    uid, sid, item = source
    allowed_tools, fields, edits = options
    web_only, policy, allowed, effective = checks
    selected, upload, jobs = mcp_section_tools(tools, allowed_tools)
    closed = item is not None and web_only()
    rules = policy(item["id"]) if closed and item["user_id"] is None else {}
    out = []
    for declaration in mcp_section_gate(selected, uid, sid, closed, rules, allowed, effective):
        card = section_offer(section, declaration, fields, upload, jobs, edits, maximum)
        if card is not None:
            out.append(card)
    return out


def mcp_observe_catalog(db, sid, catalog):
    return db.execute(
        "INSERT INTO mcp_catalog_reviews(server_id, observed) VALUES (?, ?) ON CONFLICT(server_id) DO "
        "UPDATE SET observed = excluded.observed WHERE observed IS NOT excluded.observed",
        (sid, catalog)).rowcount


def mcp_approve_catalog(db, sid, catalog):
    db.execute(
        "INSERT INTO mcp_catalog_reviews(server_id, approved, observed) VALUES (?, ?, ?) ON "
        "CONFLICT(server_id) DO UPDATE SET approved = excluded.approved, observed = excluded.observed",
        (sid, catalog, catalog))


def mcp_delete_server(db, sid, uid):
    db.execute("DELETE FROM mcp_servers WHERE id=? AND user_id IS ?", (sid, uid))
