"""Участники проектов чата и записи файлов. Проверка прав предшествует изменению состава."""
from .reference_share_folders import project_members


def dialog_project_owner(db, pid, uid):
    return db.execute("SELECT * FROM chat_projects WHERE id = ? AND user_id = ?", (pid, uid)).fetchone()


def dialog_project_scope(db, chat, uid):
    row = db.execute("SELECT p.id FROM chats c JOIN chat_projects p ON p.id = c.project_id"
                     " WHERE c.id = ? AND c.user_id = ? AND c.deleted IS NULL AND p.inbox = 0",
                     (chat, uid)).fetchone()
    return row["id"] if row else None


def dialog_project_create(db, pid, uid, fields, now):
    db.execute("INSERT INTO chat_projects(id, user_id, name, description, context, memory_on, created)"
               " VALUES (?, ?, ?, ?, ?, ?, ?)", (pid, uid, *fields, now))


def dialog_project_members(db, pid):
    return project_members(db.execute(
        "SELECT u.id, u.login, u.disabled, g.role, g.expires FROM chat_project_members g JOIN users u ON u.id = g.user_id"
        " WHERE g.project_id = ? ORDER BY u.login", (pid,)))


def dialog_project_recipient(db, uid, login):
    key = login.strip().lower()
    recipients = db.execute("SELECT id FROM users WHERE (login = ? OR email = ?) AND disabled = 0", (key, key)).fetchall()
    if len(recipients) == 1 and recipients[0]["id"] != uid:
        return recipients[0]["id"]


def dialog_project_grant(db, pid, member, role, expires):
    return db.execute(
        "INSERT INTO chat_project_members(project_id, user_id, role, expires) VALUES (?, ?, ?, ?) ON "
        "CONFLICT(project_id, user_id) DO NOTHING",
        (pid, member, role, expires)).rowcount


def dialog_project_role(db, role, pid, member):
    return db.execute(
        "UPDATE chat_project_members SET role = ? WHERE project_id = ? AND user_id = ?",
        (role, pid, member)).rowcount


def dialog_project_revoke(db, pid, member):
    return db.execute(
        "DELETE FROM chat_project_members WHERE project_id = ? AND user_id = ?",
        (pid, member)).rowcount


def dialog_folder_touch(db, when, parent, pid):
    db.execute(
        "UPDATE chat_project_files SET mtime = ? WHERE id = ? AND project_id = ? AND media_id IS NULL",
        (when, parent, pid))


def dialog_results_project(db, chat, uid):
    return db.execute(
        "SELECT project_id, protected_used FROM chats WHERE id=? AND user_id=? AND deleted IS NULL",
        (chat, uid)).fetchone()


def dialog_results_count(db, chat, uid, message):
    return db.execute(
        "SELECT c.protected_used, (SELECT count(*) FROM attachments WHERE message_id = msg.id AND kind "
        "= 'document') FROM chats c JOIN messages msg ON msg.chat_id = c.id WHERE c.id = ? AND "
        "c.user_id = ? AND c.deleted IS NULL AND msg.id = ? AND msg.status = 'streaming' AND msg.role "
        "= 'assistant'",
        (chat, uid, message)).fetchone()


def dialog_project_media(db, pid, mid, now):
    return db.execute(
        "SELECT id, name, parent_id, user_id FROM chat_project_files WHERE project_id = ? AND media_id "
        "= ? AND (expires_at IS NULL OR expires_at>?) ORDER BY created, id",
        (pid, mid, now))


def dialog_folder_match(db, pid, parent, key):
    return db.execute(
        "SELECT id FROM chat_project_files WHERE project_id = ? AND parent_id IS ? AND name_key = ? "
        "AND media_id IS NULL",
        (pid, parent, key)).fetchone()


def dialog_has_children(db, item):
    return db.execute("SELECT 1 FROM chat_project_files WHERE parent_id = ? LIMIT 1", (item,)).fetchone()
