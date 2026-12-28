"""Целостность связей разделов и совместимость со старыми версиями."""
from .reference_record_access import section_rows
from .reference_section_edits import adopt_links, legacy_links
from .reference_section_links import section_kept, section_first


def _rows(db, uid, section, include_shared=True):
    return db.execute(*section_rows(uid, section, include_shared, "1", ())).fetchall()


def _default_row(db, user_id: int | None, section: str):
    if user_id is None:
        return None
    return db.execute("SELECT connection_id, model FROM section_defaults WHERE user_id = ? AND section = ?",
                      (user_id, section)).fetchone()


def _link_row(db, user_id: int | None, section: str, conn_id: int):
    return db.execute("SELECT models FROM section_links WHERE user_id IS ? AND section = ? AND connection_id = ?",
                      (user_id, section, conn_id)).fetchone()


def _settle(db, user_id: int | None, section: str) -> None:
    if user_id is None:
        return
    row = _default_row(db, user_id, section)
    if row is not None and section_kept(row, _rows(db, user_id, section)):
        return
    db.execute("DELETE FROM section_defaults WHERE user_id = ? AND section = ?", (user_id, section))
    if first := section_first(_rows(db, user_id, section, include_shared=False)):
        db.execute("INSERT INTO section_defaults(user_id, section, connection_id, model) VALUES (?, ?, ?, ?)",
                   (user_id, section, *first))


def section_legacy(db, user_id, legacy):
    if user_id is None:
        return
    rows = db.execute("SELECT c.id, l.section FROM connections c LEFT JOIN section_links l"
                      " ON l.connection_id=c.id AND l.user_id=c.user_id WHERE c.user_id=? ORDER BY c.id",
                      (user_id,))
    db.executemany("UPDATE connections SET sections = ? WHERE id = ?", legacy_links(rows, legacy))
    chat = _default_row(db, user_id, "chat")
    if chat and _link_row(db, user_id, "chat", chat["connection_id"]) is None:
        chat = None  # The previous version only resolves personal connections.
    db.execute("UPDATE users SET default_connection_id = ?, default_model = ? WHERE id = ?",
               (chat["connection_id"] if chat else None, chat["model"] if chat else None, user_id))


def section_drop_strays(db, cleaner, legacy):
    affected = set()
    rows = db.execute(
        "SELECT l.user_id, l.section, l.connection_id FROM section_links l"
        " JOIN connections c ON c.id = l.connection_id AND c.user_id = l.user_id"
        f" WHERE c.cleaner = 1 AND l.section NOT IN ({', '.join('?' * len(cleaner))})", cleaner).fetchall()
    for row in rows:
        db.execute("DELETE FROM section_links WHERE user_id = ? AND section = ? AND connection_id = ?",
                   (row["user_id"], row["section"], row["connection_id"]))
        _settle(db, row["user_id"], row["section"])
        affected.add(row["user_id"])
    for uid in affected:
        section_legacy(db, uid, legacy)
    return len(rows)


def section_adopt(db, section, source, list_for, kinds):
    flag = f"adopted:{section}"
    moved = 0
    if db.execute("SELECT 1 FROM settings WHERE key = ?", (flag,)).fetchone() is not None:
        return
    users = [r[0] for r in db.execute(
        "SELECT DISTINCT user_id FROM section_links WHERE section = ? AND user_id IS NOT NULL", (source,)).fetchall()]
    for user_id in users:
        available = list_for(user_id)
        rows = db.execute("SELECT connection_id, models, created FROM section_links"
                          " WHERE user_id = ? AND section = ? ORDER BY created, rowid", (user_id, source))
        for query in adopt_links(user_id, section, available, rows, kinds):
            moved += db.execute(*query).rowcount
        chosen = _default_row(db, user_id, source)
        if chosen is not None and _link_row(db, user_id, section, chosen["connection_id"]) is not None:
            db.execute("INSERT INTO section_defaults(user_id, section, connection_id, model) VALUES (?, ?, ?, ?)"
                       " ON CONFLICT(user_id, section) DO UPDATE SET connection_id = excluded.connection_id,"
                       " model = excluded.model", (user_id, section, chosen["connection_id"], chosen["model"]))
        _settle(db, user_id, section)
    db.execute("INSERT INTO settings(key, value) VALUES (?, '1')", (flag,))
    return moved


def section_settle(db, uid, sections, legacy):
    for section in sections:
        _settle(db, uid, section)
    section_legacy(db, uid, legacy)
