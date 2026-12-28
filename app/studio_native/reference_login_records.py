"""Сроки почтовых кодов, ограничения попыток и объединение записей журнала."""
from .reference_record_access import event_prune


def mail_limit(now, last, key, cost, seconds, maximum):
    prune = None if 0 <= now - last < 3600 else ("DELETE FROM email_limits WHERE started < ?", (now - 86400,))
    cutoff = now - seconds
    reserve = ("INSERT INTO email_limits(key,started,count) VALUES (?, ?, ?) ON CONFLICT(key) DO UPDATE SET"
               " started = CASE WHEN started <= ? THEN excluded.started ELSE started END,"
               " count = CASE WHEN started <= ? THEN excluded.count ELSE count + excluded.count END"
               " WHERE started <= ? OR count + excluded.count <= ?", (key, now, cost, cutoff, cutoff, cutoff, maximum))
    return prune, reserve


def mail_token_valid(row, kind, now, attempts, digest):
    return not (row is None or row["expires"] <= now() or row["attempts"] >= attempts
                or (kind == "reset" and row["ldap_guid"] is not None)
                or row["password_stamp"] != digest(row["pw_hash"])
                or (kind in ("login", "bridge", "reset") and row["email"] != row["current_email"]))


def login_notice_query(uid, device, browser, ip, since):
    return ("SELECT EXISTS(SELECT 1 FROM security_events WHERE user_id=?1 AND kind='login' AND created>=?2)"
            " AND NOT EXISTS(SELECT 1 FROM security_events WHERE user_id=?1 AND kind='login' AND created>=?2"
            " AND device IS ?3 AND ip IS ?4 AND (detail IS NULL OR detail IS ?5))", (uid, since, device, ip, browser))


def event_match(uid, kind, detail, session, ip, now, limits, noisy):
    length, span = limits
    detail = detail[:length] if detail else None
    match = None
    if kind in noisy:
        match = ("SELECT id FROM security_events WHERE user_id = ? AND kind = ?"
                 " AND detail IS ? AND session IS ? AND ip IS ? AND created >= ? ORDER BY id DESC LIMIT 1",
                 (uid, kind, detail, session, ip, now - span))
    return detail, match


def event_writes(uid, kind, fields, now, previous, noisy, limits):
    if previous is not None:
        return [("UPDATE security_events SET count = count + 1, first = COALESCE(first, created),"
                 " created = ? WHERE id = ?", (now, previous["id"]))]
    maximum, keep, count = limits
    writes = [("INSERT INTO security_events(user_id, created, kind, detail, device, session, ip, count, first)"
               " SELECT ?, ?, ?, ?, ?, ?, ?, 1, NULL WHERE EXISTS (SELECT 1 FROM users WHERE id = ?)",
               (uid, now, kind, *fields, uid))]
    if kind in noisy:
        writes.append(event_prune(uid, noisy, maximum))
    writes.append(("DELETE FROM security_events WHERE user_id = ? AND (created < ? OR id <= (SELECT id FROM"
                   " security_events WHERE user_id = ? ORDER BY id DESC LIMIT 1 OFFSET ?))", (uid, now - keep, uid, count)))
    return writes
