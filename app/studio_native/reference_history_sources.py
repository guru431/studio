"""History ownership, linked sections, presets and export order."""


def chain_source_image(db, uid, media_id):
    return db.execute("SELECT * FROM images WHERE user_id = ? AND media_id = ?", (uid, media_id)).fetchone()


def chain_visible_server(db, sid):
    return db.execute("SELECT 1 FROM mcp_servers WHERE id = ? AND protected = 0", (sid,)).fetchone()


def board_active_chats(db, uid):
    return db.execute("SELECT m.id, m.chat_id, m.created, c.title FROM messages m JOIN chats c ON c.id = m.chat_id "
               "WHERE c.user_id = ? AND c.deleted IS NULL AND m.status = 'streaming' AND m.via = 'server' "
               "ORDER BY m.created DESC", (uid,)).fetchall()


def provider_presets(db, uid, section):
    return db.execute("SELECT * FROM presets WHERE user_id = ? AND section = ? ORDER BY created DESC, id "
               "DESC", (uid, section))


def provider_remove_preset(db, preset_id, uid, section):
    return db.execute("DELETE FROM presets WHERE id = ? AND user_id = ? AND section = ?", (preset_id, uid, section)).rowcount


def linked_section_rows(db, uid, connection):
    return db.execute("SELECT section FROM section_links WHERE user_id IS ? AND connection_id = "
               "?", (uid, connection))


def linked_model_options(db, options, connection):
    db.execute("UPDATE connections SET model_options = ? WHERE id = ?", (options, connection))


def linked_default(db, uid, section):
    return db.execute("SELECT connection_id, model FROM section_defaults WHERE user_id = ? AND section = "
               "?", (uid, section)).fetchone()


def linked_models(db, uid, section, connection):
    return db.execute("SELECT models FROM section_links WHERE user_id IS ? AND section = ? AND connection_id = "
               "?", (uid, section, connection)).fetchone()


def archive_project_rows(db, uid):
    return db.execute("SELECT id,name,description,context,memory_on,inbox,user_id FROM chat_projects WHERE "
               "user_id=? OR id IN (SELECT project_id FROM chat_project_files WHERE user_id=?) ORDER BY "
               "inbox DESC, created, id", (uid, uid)).fetchall()


def archive_dialog_ids(db, uid):
    return db.execute("SELECT id FROM chats WHERE user_id = ? AND deleted IS NULL ORDER BY created, "
               "id", (uid,))


def archive_media_location(db, media_id, uid):
    return db.execute("SELECT rel_path FROM media WHERE id = ? AND user_id = ?", (media_id, uid)).fetchone()


def recycle_daily_usage(db, cutoff):
    db.execute("DELETE FROM chat_daily_usage WHERE created < ?", (cutoff,))


def recycle_record_purge(db, key, value):
    db.execute("INSERT OR REPLACE INTO settings(key, value) VALUES (?, ?)", (key, value))


def recycle_dialog_project(db, chat_id, uid):
    return db.execute("SELECT project_id FROM chats WHERE id = ? AND user_id = ?", (chat_id, uid)).fetchone()[0]
