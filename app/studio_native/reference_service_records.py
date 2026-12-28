"""Service settings and local database maintenance."""


def service_put_setting(db, key, value):
    db.execute("INSERT INTO settings(key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = "
               "excluded.value", (key, value))


def service_init_setting(db, key, value):
    db.execute("INSERT OR IGNORE INTO settings(key, value) VALUES(?, ?)", (key, value))


def operator_account(db, login):
    return db.execute("SELECT id, pw_hash, ldap_guid FROM users WHERE login = ?", (login,)).fetchone()


def operator_create(db, uid, login, password_hash, now, email, theme):
    db.execute("INSERT INTO users(id, login, name, pw_hash, is_admin, created, email, theme) VALUES (?, ?, "
               "?, ?, 1, ?, ?, ?)", (uid, login, login, password_hash, now, email, theme))


def service_setting(db, key):
    return db.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()


def snapshot_media(db):
    return db.execute("SELECT user_id, id, rel_path, has_thumb FROM media")


def operator_account_id(db, login):
    return db.execute("SELECT id FROM users WHERE login=?", (login,)).fetchone()


def snapshot_schema(db):
    return db.execute("PRAGMA user_version").fetchone()[0]
