"""Эталон хранилища настроек и удалённых контекстов Cleaner."""
from .reference_agent_json import json_decode, json_encode
from .reference_cleaner_context import cleaner_parent, cleaner_policy_value, cleaner_context_writes
from .reference_cleaner_data import cleaner_manual_chats
from .reference_cleaner_tickets import cleaner_retry_queries
from .reference_connection_rules import cleaner_policy, cleaner_config
from .reference_digests import sha256_hex


def cleaner_saved_policy(row):
    if row["policy"] is not None and isinstance(row["value"], bytes):
        try:
            policy = json_decode(row["policy"])
        except (TypeError, ValueError):
            return {}
        return cleaner_policy(policy, sha256_hex(row["value"]))
    return {}


def cleaner_read_settings(row, decrypt, invalid):
    result = {"base_url": "", "key": None, "forced": False, "web": False, "reenter": False}
    if row is None:
        return result
    try:
        saved = json_decode(decrypt(row["value"]))
        if not isinstance(saved, dict):
            raise ValueError("invalid Cleaner settings")
    except invalid:
        result.update(forced=True, web=True, reenter=True)
        result.update(cleaner_saved_policy(row))
    else:
        result.update(cleaner_config(saved))
    return result


def cleaner_store_settings(db, config, previous, settings_key, policy_key, encrypt):
    blob = encrypt(json_encode(config))
    db.execute("INSERT INTO settings(key, value) VALUES (?, ?), (?, ?)"
               " ON CONFLICT(key) DO UPDATE SET value = excluded.value",
               (settings_key, blob, policy_key, cleaner_policy_value(blob, config)))
    if (config["base_url"], config["key"]) != (previous["base_url"], previous["key"]):
        db.execute("DELETE FROM cleaner_contexts WHERE id IN (SELECT id FROM cleaner_route_contexts)")


def cleaner_manual_activate(db, uid, address, owner, encrypted):
    db.execute("UPDATE cleaner_manual_access SET active = 0 WHERE user_id = ? AND active = 1", (uid,))
    row = db.execute(
        "INSERT INTO cleaner_manual_access(user_id, base_url, remote_owner, token_enc) VALUES (?, ?, ?, ?)"
        " ON CONFLICT(user_id, base_url, remote_owner) DO UPDATE SET active = 1, token_enc = excluded.token_enc"
        " RETURNING id", (uid, address, owner, encrypted),
    ).fetchone()
    db.execute("UPDATE cleaner_contexts SET token_enc = ? WHERE user_id = ? AND resource = 'manual' AND connection_id = ?",
               (encrypted, uid, -row["id"]))


def cleaner_manual_list(db, uid, access):
    rows = db.execute("SELECT id, created FROM cleaner_contexts WHERE resource = 'manual' AND user_id = ?"
                      " ORDER BY created DESC, id DESC", (uid,))
    return cleaner_manual_chats(access, [dict(row) for row in rows], None)


def cleaner_context_existing(db, key, address, token, decrypt, route_error):
    if route_error is not None:
        row = db.execute("SELECT c.*, r.id IS NOT NULL AS route FROM cleaner_contexts c"
                         " LEFT JOIN cleaner_route_contexts r ON r.id = c.id"
                         " WHERE c.resource = ? AND c.item_id = ? AND c.connection_id = ?", key).fetchone()
    else:
        row = db.execute("SELECT * FROM cleaner_contexts WHERE resource = ? AND item_id = ?"
                         " AND connection_id = ?", key).fetchone()
    if row is not None:
        if (route_error is None or row["route"]) and row["base_url"] == address:
            try:
                if decrypt(row["token_enc"]) == token:
                    return row["remote_id"]
            except (route_error or ()):
                pass
        db.execute("DELETE FROM cleaner_contexts WHERE id = ?", (row["id"],))
    return None


def cleaner_commit_personal(db, key, conn, resource, source, handlers):
    identifier, remote = resource
    snapshot, token = source
    check, encrypt, now = handlers
    query = cleaner_parent(key[0], key[1], conn.user_id, False)
    parent = db.execute(*query).fetchone() if query else None
    changed = check(conn) != snapshot or parent is None
    values = conn.base_url, encrypt(token)
    for query in cleaner_context_writes(key, identifier, conn.user_id, remote, values, now(), (False, changed)):
        db.execute(*query)
    return not changed


def cleaner_commit_route(db, key, owner, resource, config, fresh, handlers):
    identifier, remote, now = resource
    check, encrypt = handlers
    changed = ((fresh["base_url"], fresh["key"]) != (config["base_url"], config["key"])
               or check(key[0], key[1]) is None)
    values = config["base_url"], encrypt(config["key"])
    for query in cleaner_context_writes(key, identifier, owner, remote, values, now, (True, changed)):
        db.execute(*query)
    return not changed


def cleaner_rejected_key(db, address, route, token, decrypt, invalid, retry):
    gone = []
    for row in db.execute("SELECT id, token_enc FROM cleaner_deletions WHERE route = ? AND base_url = ?",
                          (route, address)).fetchall():
        try:
            if decrypt(row["token_enc"]) == token:
                gone.append(row["id"])
        except invalid:
            continue
    now, seconds = retry
    for sql, args in cleaner_retry_queries(gone, bool(route), now() + seconds):
        db.execute(sql, args)
    return len(gone)
