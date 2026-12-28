"""Account ownership, local administration and session management."""


def account_label(db, label, digest, uid):
    db.execute("UPDATE sessions SET label = ? WHERE digest = ? AND user_id = ?", (label, digest, uid))


def account_dismiss_reset(db, uid):
    db.execute("UPDATE users SET password_reset = NULL WHERE id = ?", (uid,))


def account_disable(db, uid):
    db.execute("UPDATE users SET disabled = 1 WHERE id = ?", (uid,))


def account_delete(db, uid, sequence):
    from .reference_sqlite import retire_account_id

    db.execute("DELETE FROM settings WHERE key=?", (f"youtube_cookies:{uid}",))
    retire_account_id(db, sequence, uid)
    db.execute("DELETE FROM users WHERE id = ?", (uid,))


def account_last_admin(db, uid):
    return db.execute("SELECT 1 FROM users WHERE id = ? AND is_admin=1 AND disabled=0 AND ldap_guid IS NULL AND NOT "
               "EXISTS (SELECT 1 FROM users WHERE is_admin=1 AND disabled=0 AND ldap_guid IS NULL AND id != "
               "?)", (uid, uid)).fetchone()


def account_active_login(db, uid):
    return db.execute("SELECT login FROM users WHERE id = ? AND disabled = 0", (uid,)).fetchone()


def account_share_token(db, share_id, uid, now):
    return db.execute("SELECT token_enc FROM chat_shares WHERE id = ? AND user_id = ? AND (expires IS NULL OR "
               "expires > ?)", (share_id, uid, now)).fetchone()


def account_remove_share(db, share_id, uid):
    return db.execute("DELETE FROM chat_shares WHERE id = ? AND user_id = ? RETURNING agent_id, "
               "item_kind", (share_id, uid)).fetchone()


def account_link_count(db, uid, file_time, project_time):
    return db.execute("SELECT (SELECT COUNT(*) FROM file_links WHERE user_id = ? AND revoked IS NULL AND expires > "
               "?) + (SELECT COUNT(*) FROM project_links WHERE user_id=? AND expires>? AND "
               "coalesce(remaining,1)>0)", (uid, file_time, uid, project_time)).fetchone()[0]


def account_exa_key(db, key, uid):
    db.execute("UPDATE users SET exa_key = ? WHERE id = ?", (key, uid))


def account_queued_deletions(db, uid):
    return db.execute("SELECT COUNT(*) FROM cleaner_deletions WHERE user_id = ?", (uid,)).fetchone()[0]


def account_directory_guid(db, uid):
    return db.execute("SELECT ldap_guid FROM users WHERE id=?", (uid,)).fetchone()[0]


def admin_cli_result(db, kind, now, ok):
    db.execute("INSERT OR REPLACE INTO studio_android_checks(kind,checked,ok) VALUES(?,?,?)", (kind, now, ok))


def admin_save_allowlist(db, entries, comments):
    db.execute("INSERT INTO settings(key, value) VALUES ('allowlist', ?), ('allowlist_comments', ?) ON "
               "CONFLICT(key) DO UPDATE SET value = excluded.value", (entries, comments))


def admin_replace_policy(db, sid, rules):
    from .reference_admin_view import admin_policy_rows

    rows = admin_policy_rows(sid, rules)
    db.execute("DELETE FROM mcp_tool_policy WHERE server_id = ?", (sid,))
    db.executemany("INSERT INTO mcp_tool_policy(server_id, tool, open_world, confirm) VALUES (?, ?, ?, ?)", rows)
    return len(rows)


def admin_cli_checks(db):
    return {row["kind"]: {"ok": bool(row["ok"]), "checked": row["checked"]} for row in
            db.execute("SELECT kind, checked, ok FROM studio_android_checks")}


def admin_directory_row(db, uid):
    return db.execute("SELECT ldap_guid FROM users WHERE id=?", (uid,)).fetchone()


def _admin_present_users(db, now, since):
    return db.execute("SELECT DISTINCT user_id FROM sessions WHERE expires > ? AND present > "
               "?", (now, since))


def directory_enabled_accounts(db):
    return db.execute("SELECT id, ldap_guid FROM users WHERE ldap_guid IS NOT NULL AND disabled=0").fetchall()
