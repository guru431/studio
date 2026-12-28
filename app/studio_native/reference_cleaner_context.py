"""Эталон контекстов, очистки текста и очереди удаления Cleaner."""
from .reference_agent_json import json_encode
from .reference_digests import sha256_hex


def cleaner_context_writes(key, identifier, owner, remote, encrypted, now, flags):
    resource, item, connection = key
    address, token = encrypted
    route, changed = flags
    if changed:
        return [("INSERT INTO cleaner_deletions(id, user_id, remote_id, base_url, token_enc, queued, route)"
                 " VALUES (?, ?, ?, ?, ?, ?, ?)", (identifier, owner, remote, address, token, now, int(route)))]
    writes = [("INSERT INTO cleaner_contexts(id, user_id, resource, item_id, connection_id, remote_id,"
               " base_url, token_enc, created) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
               (identifier, owner, resource, item, connection, remote, address, token, now))]
    if route:
        writes.append(("INSERT INTO cleaner_route_contexts(id) VALUES (?)", (identifier,)))
    return writes


def cleaner_manual_rollback(identifier, uid, address, encrypted, created):
    return [("DELETE FROM cleaner_contexts WHERE id = ?", (identifier,)),
            ("INSERT OR IGNORE INTO cleaner_deletions(id, user_id, remote_id, base_url, token_enc, queued)"
             " VALUES (?, ?, ?, ?, ?, ?)", (identifier, uid, identifier, address, encrypted, created))]


def cleaner_parent(resource, item, uid, route):
    table = {"chat": "chats", "translate": "translations", "probe": "connections"}.get(resource)
    if route:
        if table is None:
            raise KeyError(resource)
        return f"SELECT user_id FROM {table} WHERE id = ?", (item,)
    if table is None or resource == "probe":
        return None
    return f"SELECT 1 FROM {table} WHERE id = ? AND user_id = ?", (item, uid)


def cleaner_route_lock(locks, key, factory):
    lock, users = locks.get(key) or (factory(), 0)
    locks[key] = (lock, users + 1)
    return lock


def cleaner_route_unlock(locks, key):
    lock, users = locks[key]
    if users == 1:
        del locks[key]
    else:
        locks[key] = (lock, users - 1)


def cleaner_policy_value(blob, config):
    return json_encode({"digest": sha256_hex(blob), "forced": config["forced"], "web": config["web"]})


def cleaner_should_route(conn, external, forced):
    if conn.kind != "openai" or conn.cleaner or conn.s06 or not external(conn):
        return False
    return conn.via_cleaner or forced()


def cleaner_redaction(result, job, deadline, now):
    if result.get("status") in ("queued", "running"):
        if not isinstance(job, str) or not job.isalnum():
            return "invalid", None
        if now() >= deadline:
            return "timeout", None
        return "wait", None
    if not result.get("deliverable") or not isinstance(result.get("sanitized"), str):
        return "blocked", None
    return "done", result["sanitized"]


def cleaner_stalls(rows):
    return [{"base_url": r["base_url"], "count": r["n"]} for r in rows]


class CleanerPurge:
    def __init__(self, budget, minimum, maximum, rejected):
        self.budget = budget
        self.minimum, self.maximum, self.rejected = minimum, maximum, rejected
        self.again = True
        self.postponed, self.refused = set(), set()

    def batch(self, now, count):
        if not self.again or self.budget <= 0:
            return None
        self.again = False
        return "SELECT * FROM cleaner_deletions WHERE retry_at <= ? ORDER BY queued LIMIT ?", (now(), count)

    def visit(self, row):
        return self.budget > 0 and row["base_url"] not in self.postponed

    def pending(self, db, now, count):
        query = self.batch(now, count)
        if query is not None:
            return db.execute(*query).fetchall()

    def defer(self, db, row, reason, now):
        db.execute(*self.later(row, reason, now))

    def prepare(self, db, row, decrypt, invalid, now):
        from .reference_cleaner_tickets import cleaner_cleanup_request
        if not self.visit(row):
            return None
        try:
            token = decrypt(row["token_enc"])
        except invalid:
            self.defer(db, row, "token", now)
            return None
        if self.begin(row, token):
            return token, *cleaner_cleanup_request(row, token)

    def complete(self, db, row, token, status, now, reject):
        from .reference_cleaner_tickets import cleaner_cleanup_status
        action = cleaner_cleanup_status(status, bool(row["route"]))
        if action == "done":
            db.execute("DELETE FROM cleaner_deletions WHERE id = ?", (row["id"],))
        elif action == "key":
            return reject(*self.refuse(row, token))
        else:
            self.defer(db, row, action, now)

    def begin(self, row, token):
        credential = row["base_url"], row["route"], token
        if credential in self.refused or not self.visit(row):
            return False
        self.budget -= 1
        return True

    def refuse(self, row, token):
        credential = row["base_url"], row["route"], token
        self.refused.add(credential)
        self.again = True
        return credential

    def later(self, row, reason, now):
        if reason in ("address", "token"):
            seconds = self.rejected
        elif reason == "throttle":
            seconds = 3600
        else:
            seconds = min(max(now() - row["queued"], self.minimum), self.maximum)
        if reason in ("address", "network", "throttle"):
            self.postponed.add(row["base_url"])
            return ("UPDATE cleaner_deletions SET retry_at = ? WHERE base_url = ? AND retry_at <= ?",
                    (now() + seconds, row["base_url"], now()))
        return "UPDATE cleaner_deletions SET retry_at = ? WHERE id = ?", (now() + seconds, row["id"])
