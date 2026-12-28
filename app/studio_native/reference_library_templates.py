"""Выдача и правка библиотек ролей и навыков, личная и проектная память."""
from .reference_dialog_library import library_defaults_query, library_skills_query, library_role_update, library_skill_write
from .reference_knowledge_context import chat_memory_items, chat_memory_query, chat_memory_write
from .reference_personas import role_rows, skill_rows


def library_default_list(db, lang, skills):
    rows = db.execute(*library_defaults_query(lang, skills)).fetchall()
    return skill_rows(rows, True, True) if skills else role_rows(rows, True)


def library_account_roles(db, uid):
    rows = db.execute("SELECT * FROM chat_roles WHERE user_id = ? ORDER BY position, created, id", (uid,))
    return role_rows(rows, False)


def library_account_skills(db, uid, scope, scopes):
    rows = db.execute(*library_skills_query(uid, scope, scopes))
    return skill_rows(rows, False, False)


def library_account_role(db, uid, id):
    row = db.execute("SELECT * FROM chat_roles WHERE id = ? AND user_id = ?", (id, uid)).fetchone()
    return role_rows([row], False)[0] if row is not None else None


def library_account_skill(db, uid, id):
    row = db.execute("SELECT * FROM skills WHERE id = ? AND user_id = ?", (id, uid)).fetchone()
    return skill_rows([row], False, True)[0] if row is not None else None


def library_edit_role(db, row, name, text, now, id, default):
    db.execute(*library_role_update(row, name, text, now, id, default))


def library_edit_skill(db, body, id, uid, now):
    db.execute(*library_skill_write(body, id, uid, None, now))


def library_memory_items(db, uid, project, decrypt, invalid, fallback):
    rows = db.execute(*chat_memory_query(uid, project, "list"))
    return chat_memory_items(rows, decrypt, invalid, fallback)


def library_memory_ids(db, uid, project):
    return [row[0] for row in db.execute(*chat_memory_query(uid, project, "ids"))]


def library_memory_enabled(db, uid, project):
    row = db.execute(*chat_memory_query(uid, project, "enabled")).fetchone()
    return row is not None and bool(row[0])


def library_memory_forget(db, uid, project, id):
    return db.execute(*chat_memory_write(uid, project, id, None)).rowcount == 1


def library_default_role(db, id):
    return db.execute("SELECT * FROM role_defaults WHERE id = ?", (id,)).fetchone()


def library_remove_role_default(db, id):
    return db.execute("DELETE FROM role_defaults WHERE id = ?", (id,)).rowcount


def library_remove_role(db, id, uid):
    return db.execute("DELETE FROM chat_roles WHERE id = ? AND user_id = ?", (id, uid)).rowcount


def library_default_skill(db, id):
    return db.execute("SELECT * FROM skill_defaults WHERE id = ?", (id,)).fetchone()


def library_remove_skill_default(db, id):
    return db.execute("DELETE FROM skill_defaults WHERE id = ?", (id,)).rowcount


def library_remove_skill(db, id, uid):
    return db.execute("DELETE FROM skills WHERE id = ? AND user_id = ?", (id, uid)).rowcount


def library_memory_clear(db, uid):
    return db.execute("DELETE FROM user_memory WHERE user_id = ?", (uid,)).rowcount
