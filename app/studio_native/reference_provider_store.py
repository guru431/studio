"""Связанные записи подключений и разделов в транзакции сервера."""
import json

from .reference_connection_rules import connection_effects
from .reference_connection_state import connection_moved
from .reference_record_pages import section_update
from .reference_section_store import section_settle, section_legacy
from .reference_tool_models import preset_items


def provider_insert(db, uid, body, fields, now, chosen, set_sections):
    name, base, encrypted, listed = fields
    cid = db.execute(
        "INSERT INTO connections(user_id, name, kind, base_url, token_enc, sections, created, server_only, cleaner, s06,"
        " via_cleaner, local_models) VALUES (?, ?, ?, ?, ?, '[]', ?, ?, ?, ?, ?, ?)",
        (uid, name, body.kind, base, encrypted, now, int(listed), int(body.cleaner), int(body.s06),
         int(body.via_cleaner), int(body.local_models))).lastrowid
    set_sections(uid, cid, chosen)
    return cid


def provider_credentials(conn, after, body, changes, address, encrypt, admin):
    listed, same_address, kept = address
    has_token = "token" in body.model_fields_set and body.token is not None
    moved, same_protocol, reset_passport, reset_facts = connection_effects(
        conn, after, listed, same_address, kept, has_token)
    if has_token:
        changes["token_enc"] = encrypt(body.token)
        changes["server_only"] = int(after.proxied)
    elif moved:
        return None
    if moved:
        connection_moved(changes, conn, body.local_models, same_protocol, admin(conn.user_id))
    if reset_passport:
        changes["passport"] = None
    return reset_facts


def provider_update(db, uid, cid, changes, chosen, reset_facts, set_sections):
    db.execute(*section_update("connections", changes, cid, uid))
    set_sections(uid, cid, chosen)
    if reset_facts:
        db.execute("DELETE FROM model_facts WHERE connection_id = ?", (cid,))


def provider_remove(db, uid, cid, settle):
    db.execute("DELETE FROM connections WHERE id = ? AND user_id IS ?", (cid, uid))
    db.execute("UPDATE chats SET connection_id = NULL WHERE connection_id = ? AND (? IS NULL OR user_id = ?)",
               (cid, uid, uid))
    if uid is not None:
        settle(uid)


def provider_link(db, uid, section, cid, now, legacy):
    if db.execute("SELECT models FROM section_links WHERE user_id IS ? AND section = ? AND connection_id = ?",
                  (uid, section, cid)).fetchone() is not None:
        return False
    db.execute("INSERT INTO section_links(user_id, section, connection_id, models, created)"
               " VALUES (?, ?, ?, '[]', ?)", (uid, section, cid, now()))
    section_settle(db, uid, (section,), legacy)
    return True


def provider_unlink(db, uid, section, cid, legacy):
    db.execute("DELETE FROM section_links WHERE user_id IS ? AND section = ? AND connection_id = ?",
               (uid, section, cid))
    section_settle(db, uid, (section,), legacy)


def provider_models(db, uid, section, cid, models, legacy):
    db.execute("UPDATE section_links SET models = ? WHERE user_id IS ? AND section = ? AND connection_id = ?",
               (json.dumps(models), uid, section, cid))
    section_settle(db, uid, (section,), legacy)


def provider_default(db, uid, section, cid, model, legacy):
    db.execute("INSERT INTO section_defaults(user_id, section, connection_id, model) VALUES (?, ?, ?, ?)"
               " ON CONFLICT(user_id, section) DO UPDATE SET connection_id = excluded.connection_id,"
               " model = excluded.model", (uid, section, cid, model))
    section_legacy(db, uid, legacy)


def provider_preset(db, uid, section, name, fields, maximum, new_id):
    params, now = fields
    row = db.execute("SELECT id FROM presets WHERE user_id = ? AND section = ? AND name = ?",
                     (uid, section, name)).fetchone()
    if row is not None:
        preset_id = row["id"]
        db.execute("UPDATE presets SET params = ?, created = ? WHERE id = ?", (params, now, preset_id))
    else:
        count = db.execute("SELECT COUNT(*) FROM presets WHERE user_id = ? AND section = ?",
                           (uid, section)).fetchone()[0]
        if count >= maximum:
            return None
        preset_id = new_id()
        db.execute("INSERT INTO presets(id, user_id, section, name, params, created) VALUES (?, ?, ?, ?, ?, ?)",
                   (preset_id, uid, section, name, params, now))
    return preset_items(db.execute("SELECT * FROM presets WHERE id = ?", (preset_id,)).fetchall())[0]
