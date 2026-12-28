"""Подписки устройств, фильтры уведомлений заданий и запросы ntfy."""
from .reference_delivery_rules import ntfy_previous


def job_notice_query(table, item_id, now, notices):
    if table not in notices:
        raise KeyError(table)
    visible = " AND j.origin IS NOT 'chat'" if table == "scans" else ""
    return (f"SELECT j.user_id, j.state FROM {table} j WHERE j.id = ? AND j.deleted IS NULL{visible} "
            "AND j.finished IS NOT NULL AND j.state IN ('done', 'error', 'failed') "
            "AND EXISTS (SELECT 1 FROM users u WHERE u.id = j.user_id AND u.disabled = 0) "
            "AND (EXISTS (SELECT 1 FROM push_subs p JOIN sessions s ON s.digest = p.digest "
            "WHERE p.user_id = j.user_id AND s.expires > ?2) "
            "OR EXISTS (SELECT 1 FROM ntfy_devices n JOIN sessions s ON s.digest = n.digest "
            "WHERE n.user_id = j.user_id AND n.enabled = 1 AND s.expires > ?2))", (item_id, now))


def job_notice(row, table, item, tag, failed, notices, unread):
    if row is not None:
        section, done, error = notices[table]
        ok = row["state"] == "done" and not failed and not (table == "scans" and unread([item]))
        return row["user_id"], done if ok else error, f"{section}?id={item}", tag or item


def unread_scans_query(scan_ids):
    ids = list(scan_ids)
    if ids:
        return (f"SELECT scan_id FROM scan_pages WHERE scan_id IN ({', '.join('?' * len(ids))}) GROUP BY scan_id"
                " HAVING SUM(state = 'failed') > 0 AND SUM(state IN ('done', 'layer')) = 0", ids)


def push_subscription(uid, digest, endpoint, keys, now, lang):
    return [("DELETE FROM push_subs WHERE digest = ? AND endpoint != ?", (digest, endpoint)),
            ("INSERT INTO push_subs(endpoint, user_id, digest, p256dh, auth, created, lang) VALUES (?, ?, ?, ?, ?, ?, ?) "
            "ON CONFLICT(endpoint) DO UPDATE SET user_id = excluded.user_id, digest = excluded.digest, "
            "p256dh = excluded.p256dh, auth = excluded.auth, created = excluded.created, lang = excluded.lang", (endpoint, uid, digest, *keys, now, lang))]


def ntfy_recipients(uid, now, test, digest):
    sql = ("SELECT n.* FROM ntfy_devices n JOIN sessions s ON s.digest = n.digest AND s.user_id = n.user_id"
           " JOIN users u ON u.id = n.user_id WHERE n.user_id = ? AND u.disabled = 0 AND s.expires > ?")
    if test:
        return sql + " AND n.digest = ?", (uid, now, digest)
    return sql + " AND n.enabled = 1", (uid, now)


def ntfy_write(uid, digest, server, body, old, encrypted, language):
    token = ntfy_previous(old, server) if body.token is None else encrypted
    return ("INSERT INTO ntfy_devices(digest, user_id, server, topic, enabled, token_enc, lang) "
            "VALUES (?, ?, ?, ?, ?, ?, ?) "
            "ON CONFLICT(digest) DO UPDATE SET server=excluded.server, topic=excluded.topic, "
            "enabled=excluded.enabled, token_enc=excluded.token_enc, lang=excluded.lang",
            (digest, uid, server, body.topic, int(body.enabled), token, body.lang or language(digest)))


def reminder_intervals(rows):
    return {row[0]: row[1] * 60 for row in rows}
