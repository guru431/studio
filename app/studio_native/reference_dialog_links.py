"""Проверка владельца ссылки, состояния снимка и доступа к вложениям."""
from .reference_agent_json import json_decode
from .reference_share_views import share_card
from .reference_snapshots import original_translation


def dialog_expire_links(db, now):
    db.execute("DELETE FROM chat_shares WHERE expires IS NOT NULL AND expires <= ?", (now,))


def dialog_disown_links(db):
    return db.execute(
        "DELETE FROM chat_shares WHERE agent_id IS NOT NULL AND user_id IS NOT (SELECT user_id FROM "
        "agents WHERE id = chat_shares.agent_id)").rowcount


def dialog_owned_link(db, uid, source, now):
    dialog_expire_links(db, now)
    return db.execute(
        "SELECT * FROM chat_shares WHERE user_id = ? AND chat_id IS ? AND agent_id IS ?"
        " AND project IS ? AND session_id IS ? AND engine IS ? AND item_kind IS ? AND item_id IS ?",
        (uid, *source)).fetchone()


def dialog_published(row, decrypt):
    return json_decode(row["snapshot"] if row["sealed"] is None else decrypt(row["sealed"]))


def dialog_link_card(row, request, decrypt, invalid, address, inventory):
    if row is None:
        return {"enabled": False}
    try:
        url = address(request, decrypt(row["token_enc"]))
        published = inventory(dialog_published(row, decrypt))
    except invalid:
        url = published = None
    return share_card(row, url, published)


def dialog_shared_media(db, uid, media):
    row = db.execute("SELECT id, mime, download_name FROM media WHERE id = ? AND user_id = ?",
                     (media, uid)).fetchone() if media else None
    return None if row is None else {"file": row["id"], "name": row["download_name"], "mime": row["mime"]}


def dialog_shared_translation(db, id):
    source = db.execute("SELECT source FROM translations WHERE id = ?", (id,)).fetchone()[0]
    if source is not None:
        return source
    parts = db.execute("SELECT source, sep FROM translation_parts WHERE translation_id = ? ORDER BY n", (id,))
    return original_translation(parts)


def dialog_public_link(db, live, hash, now):
    return db.execute("SELECT s.* FROM chat_shares s JOIN users u ON u.id = s.user_id"
                      " WHERE s.token_hash = ? AND u.disabled = 0 AND (s.expires IS NULL OR s.expires > ?)"
                      + live, (hash, now)).fetchone()


def dialog_snapshot_has_file(db, mid, uid):
    return db.execute("SELECT 1 FROM media WHERE id = ? AND user_id = ?", (mid, uid)).fetchone()


def dialog_revoke_chat_link(db, chat, uid):
    return db.execute("DELETE FROM chat_shares WHERE chat_id = ? AND user_id = ?", (chat, uid)).rowcount


def dialog_revoke_link(db, id):
    db.execute("DELETE FROM chat_shares WHERE id = ?", (id,))


def dialog_revoke_item_link(db, kind, item, uid):
    return db.execute(
        "DELETE FROM chat_shares WHERE item_kind = ? AND item_id = ? AND user_id = ?",
        (kind, item, uid)).rowcount


def dialog_visitor_file(db, share, file, uid):
    return db.execute(
        "SELECT m.* FROM chat_share_files f JOIN media m ON m.id = f.media_id WHERE f.share_id = ? AND "
        "m.id = ? AND m.user_id = ?",
        (share, file, uid)).fetchone()
