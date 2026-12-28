"""Эталон установки библиотек ролей и навыков в открытой транзакции."""
from .reference_chat_library import library_role_defaults, library_skill_defaults
from .reference_dialog_library import (
    library_defaults_query, library_position, library_prior_buttons, library_role_create, library_skill_write,
)
from .reference_personas import role_copies, skill_defaults, skill_extension, skill_legacy, skill_rows
from .reference_project_commands import builtin_button_sets, role_bindings, skill_bindings, skill_reorder


def library_seed_roles(db, key, builtin, now):
    if db.execute("SELECT 1 FROM settings WHERE key = ?", (key,)).fetchone() is not None:
        return None
    rows = library_role_defaults(builtin, now())
    db.executemany("INSERT INTO role_defaults(lang, name, text, position, builtin, created, updated)"
                   " VALUES (?, ?, ?, ?, ?, ?, ?)", rows)
    db.execute("INSERT INTO settings(key, value) VALUES (?, '1')", (key,))
    return len(rows)


def _origins(db, uid, table):
    return {r[0] for r in db.execute(f"SELECT origin FROM {table} WHERE user_id = ? AND origin IS NOT NULL", (uid,))}


def library_install_roles(db, uid, lang, refill, maximum, new_id, now):
    if not refill:
        row = db.execute("SELECT roles_seeded FROM users WHERE id = ?", (uid,)).fetchone()
        if row is None or row["roles_seeded"] is not None:
            return None
    skip = _origins(db, uid, "chat_roles") if refill else set()
    count, position = db.execute(*library_position(uid, False, False)).fetchone()
    stamp = now()
    rows = db.execute("SELECT id, name, text FROM role_defaults WHERE lang = ? ORDER BY position, id", (lang,))
    copies = role_copies(rows, skip, maximum - count)
    values = role_bindings(copies, [new_id() for _ in copies], uid, position, stamp)
    db.executemany("INSERT INTO chat_roles(id, user_id, name, text, position, origin, created, updated)"
                   " VALUES (?, ?, ?, ?, ?, ?, ?, ?)", values)
    db.execute("UPDATE users SET roles_seeded = ? WHERE id = ? AND roles_seeded IS NULL", (stamp, uid))
    return len(copies)


def library_insert_role(db, uid, lang, fields, maximum, new_id, now):
    name, text = fields
    count, position = db.execute(*library_position(lang if uid is None else uid, False, uid is None)).fetchone()
    if count >= maximum:
        return None
    role_id = lang if uid is None else new_id()
    row = db.execute(*library_role_create(uid, role_id, name, text, position, now()))
    return row.lastrowid if uid is None else role_id


def library_insert_skill(db, uid, body, maximum, new_id, now):
    count, position = db.execute(*library_position(body.lang if uid is None else uid, True, uid is None)).fetchone()
    if count >= maximum:
        return None
    skill_id = None if uid is None else new_id()
    row = db.execute(*library_skill_write(body, skill_id, uid, position, None if uid is None else now()))
    return row.lastrowid if uid is None else skill_id


def library_apply_order(db, uid, ids):
    own = db.execute("SELECT id FROM skills WHERE user_id = ?", (uid,))
    updates = skill_reorder(uid, ids, own)
    if updates is None:
        return False
    db.executemany("UPDATE skills SET position = ? WHERE id = ? AND user_id = ?", updates)
    return True


def _insert(db, uid, rows, maximum, new_id, now):
    count, position = db.execute(*library_position(uid, True, False)).fetchone()
    rows = rows[:max(0, maximum - count)]
    stamp = now()
    values = skill_bindings(rows, [new_id() for _ in rows], uid, position, stamp)
    db.executemany("INSERT INTO skills(id, user_id, origin, name, description, text, scope, quick, parts,"
                   " position, updated) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", values)
    return len(rows)


def _defaults(db, lang, skip, quick=True, names=(), only=None):
    rows = db.execute("SELECT * FROM skill_defaults WHERE lang = ? ORDER BY position, id", (lang,))
    return skill_defaults(rows, skip, quick, names, only)


def _buttons(db, lang, rows, keys):
    origins, names = library_prior_buttons(rows)
    return _defaults(db, lang, origins, True, names, keys)


def library_seed_skills(db, key, catalog, batches, maximum, new_id, now):
    langs, builtin, record = catalog
    row = db.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
    version = row[0] if row else None
    if version not in (None, "1", "2", "3"):
        return None
    keys = batches[1] + batches[2] if version == "1" else batches[2]
    added = 0
    for lang in langs:
        existing = skill_rows(db.execute(*library_defaults_query(lang, True)), True, True) if version else None
        rows = library_skill_defaults(lang, builtin[lang], existing, keys, maximum)
        db.executemany("INSERT INTO skill_defaults(builtin, lang, name, description, text, scope, quick, parts,"
                       " position) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)", rows)
        added += len(rows)
    if version:
        original, titles = builtin_button_sets(builtin, batches[0])
        for uid, legacy in db.execute("SELECT id, code_quick_actions IS NOT NULL FROM users WHERE skills_seeded IS NOT NULL"):
            rows = [record(*r) for r in db.execute("SELECT origin, name, description, text, scope, quick, parts"
                                                 " FROM skills WHERE user_id = ? ORDER BY position, id", (uid,))]
            plan = skill_extension(rows, version, bool(legacy), original, titles, batches)
            if plan is not None:
                lang, keys = plan
                _insert(db, uid, _buttons(db, lang, rows, keys), maximum, new_id, now)
    db.execute("INSERT OR REPLACE INTO settings(key, value) VALUES (?, '4')", (key,))
    return added


def library_install_skills(db, uid, lang, refill, legacy, maximum, stamps):
    new_id, now = stamps
    row = db.execute("SELECT skills_seeded, code_quick_actions FROM users WHERE id = ?", (uid,)).fetchone()
    if row is None or row["skills_seeded"] is not None:
        if not refill:
            return None
        rows = _defaults(db, lang, _origins(db, uid, "skills"))
        return _insert(db, uid, rows, maximum, new_id, now), None
    saved = row["code_quick_actions"]
    decode, defaults, batches = legacy
    rows, keys = skill_legacy(decode(saved) if saved is not None else [], defaults, batches)
    moved = len(rows)
    if keys:
        rows += _buttons(db, lang, rows, keys)
    rows += _defaults(db, lang, set(), quick=saved is None)
    added = _insert(db, uid, rows, maximum, new_id, now)
    db.execute("UPDATE users SET skills_seeded = ? WHERE id = ?", (now(), uid))
    return added, min(moved, added)
