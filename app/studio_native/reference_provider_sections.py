"""Обзор разделов и параметров доступных моделей."""
from .reference_connection_state import thinking_models
from .reference_record_access import section_rows
from .reference_section_links import granted_capabilities, section_link_view, section_links
from .reference_section_tools import diarize_models
from .reference_sections import section_default


def provider_section_rows(db, owner, section, shared, clause, args):
    return db.execute(*section_rows(owner, section, shared, clause, args)).fetchall()


def provider_choice(available, row, dropped):
    eligible = (link for link in available if link.models and
                (not link.connection.shared or not dropped(link.connection)))
    return section_default(eligible, row)


def provider_overview_rows(db, uid, sections, gate, connections, link, dropped):
    result = []
    for section in sections:
        rows = provider_section_rows(db, uid, section, True, *gate)
        available = section_links(rows, connections(uid), section, link) if rows else []
        row = (db.execute("SELECT connection_id, model FROM section_defaults WHERE user_id = ? AND section = ?",
                          (uid, section)).fetchone() if uid is not None else None)
        result.append((section, available, provider_choice(available, row, dropped)))
    return result


def provider_link_card(user_id, section, link, passport, fields, chat):
    out, options_for, catalog, passport_of = fields
    transcript_local_models, url, profile, spark = chat
    conn = link.connection
    item = out(conn, passport)
    inherited = conn.shared and user_id is not None
    options = options_for(conn, section)
    result = section_link_view(conn, section, item, link.models, None if inherited else catalog(conn, section),
                                    inherited, options)
    if section == "transcribe":
        result["diarize_models"] = diarize_models(conn, link.models, options)
    if section == "chat":
        result["transcript_local_models"] = transcript_local_models(conn, link.models)
        result["thinking_models"] = thinking_models(
            conn, link.models, options, url(conn.base_url).host, profile(conn),
            conn.base_url == spark)
    if section == "chat" and passport:
        # Unverified models remain absent. Never expose the passport's routes, probes or ungranted model IDs.
        checked = passport_of(conn) if inherited else item.get("passport")
        result["capabilities"] = granted_capabilities(checked, link.models, options)
    return result
