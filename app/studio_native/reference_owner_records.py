"""Выборка состояния доступа и проверка происхождения данных."""
import hashlib
import json

from .reference_account_delivery import share_titles, account_share
from .reference_account_view import account_access, account_computers, account_profile
from .reference_record_visibility import restricted_assets
from .reference_source_policy import protected_source_sql, protected_record_sql


def owner_profile(db, uid, accents, managed):
    user = db.execute("SELECT id, login, name, is_admin, theme, timezone, views, screen_lock,"
                      " exa_key IS NOT NULL AS exa_key, pin_hash IS NOT NULL AS pin, code_defaults,"
                      " screen_lock_sections, screen_lock_timeout, computer_pin_timeout,"
                      " password_reset, email, email_codes, memory_on, login_notice, ldap_guid IS NOT NULL AS ldap"
                      " FROM users WHERE id = ?", (uid,)).fetchone()
    subject = db.execute("SELECT subject FROM cleaner_oidc_subjects WHERE user_id = ?", (uid,)).fetchone()[0]
    owner = hashlib.sha256(f"recorder:{subject}".encode()).hexdigest()
    return {**account_profile(user, accents, managed), "recording_owner": owner}


def owner_access_rows(db, uid, clock, registry, label):
    items, feeds, sections, owui = registry
    members = db.execute(
        "SELECT m.agent_id, a.name AS computer, m.project, m.user_id, u.login, u.disabled, m.created, m.role, m.expires"
        " FROM project_members m JOIN agents a ON a.id = m.agent_id JOIN users u ON u.id = m.user_id"
        " WHERE a.user_id = ? ORDER BY a.name, m.project, u.login", (uid,)).fetchall()
    shares = []
    for row in db.execute(
            "SELECT s.id, s.chat_id, s.agent_id, a.name AS computer, s.project, s.session_id, c.title, s.label, s.created,"
            " s.expires, c.deleted IS NOT NULL AS trashed, c.protected_used = 1 AS protected,"
            " s.views, s.viewed, s.fails, s.item_kind, s.item_id, s.user_id FROM chat_shares s LEFT JOIN chats c ON c.id = s.chat_id"
            " LEFT JOIN agents a ON a.id = s.agent_id WHERE s.user_id = ? AND (s.expires IS NULL OR s.expires > ?)"
            " ORDER BY s.created DESC", (uid, clock())):
        item = None
        for query in share_titles(row, items, feeds):
            item = db.execute(*query).fetchone()
            if item is not None:
                break
        shares.append(account_share(row, item, sections, owui, label))
    return members, shares, account_computers(members, shares)


def owner_access_view(db, uid, members, shares, names, count):
    chat_members = db.execute(
        "SELECT p.id AS project, p.name, u.id AS user_id, u.login, u.disabled, m.role, m.expires"
        " FROM chat_project_members m JOIN chat_projects p ON p.id = m.project_id"
        " JOIN users u ON u.id = m.user_id WHERE p.user_id = ? ORDER BY p.name, u.login", (uid,)).fetchall()
    return {**account_access(members, chat_members, shares, names), "file_links": count(uid)}


def restricted_media_rows(db, assets, closed, viewer, sources):
    query = restricted_assets(assets, closed, viewer, sources)
    return {tuple(row) for row in db.execute(*query)} if query else set()


def protected_dialog(db, uid: int, identifier: str, message_id) -> bool:
    match = "(id = ? OR id = (SELECT chat_id FROM messages WHERE id = ?))" if message_id else "id = ?"
    parameters = (identifier, identifier) if message_id else (identifier,)
    return db.execute(f"SELECT 1 FROM chats WHERE user_id = ? AND {match} AND protected_used = 1",
                            (uid, *parameters)).fetchone() is not None


def protected_mark(db, sid: int | None) -> None:
    """Protect dialogs for a reclassified server and legacy calls whose server cannot be established."""
    if sid is None and db.execute("SELECT 1 FROM mcp_servers WHERE protected LIMIT 1").fetchone() is None:
        return
    db.execute(
        "UPDATE chats SET protected_used = 1, web = 0 WHERE protected_used = 0 AND (mcp_model_sid = ? OR id IN ("
        "SELECT messages.chat_id FROM messages, json_each(CASE WHEN json_valid(messages.tools) THEN messages.tools END) step"
        " WHERE step.type = 'object' AND json_extract(step.value, '$.kind') = 'mcp'"
        " AND (json_extract(step.value, '$.sid') = ? OR (json_type(step.value, '$.sid') IS NULL"
        " AND json_type(step.value, '$.tool') = 'text'))))",
        (sid, sid))


def protected_source(db, raw: str | None) -> bool:
    return raw is not None and bool(db.execute(
        f"SELECT {protected_source_sql('mcp_source')} FROM (SELECT ? AS mcp_source)", (raw,)).fetchone()[0])


def protected_record(db, table: str, uid: int, record_id: str) -> bool:
    return db.execute(f"SELECT 1 FROM {table} WHERE user_id = ? AND id = ? AND {protected_record_sql(table)}",
                            (uid, record_id)).fetchone() is not None


def protected_medium(db, media, author, mid):
    return mid is not None and db.execute(
        "SELECT 1 FROM (" + media + ") WHERE media_id = ? AND user_id = ? LIMIT 1",
        (mid, author)).fetchone() is not None


def protected_media_batch(db, media, uid, ids):
    if len(ids) == 1:
        return protected_medium(db, media, uid, ids[0])
    return bool(ids) and db.execute(
        "SELECT 1 FROM (" + media + ") WHERE user_id=?"
        " AND media_id IN (SELECT value FROM json_each(?)) LIMIT 1", (uid, json.dumps(ids))).fetchone() is not None
