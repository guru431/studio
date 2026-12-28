"""Проверка записей между асинхронными операциями корзины."""
from .reference_recycle_queries import recycle_candidates, recycle_expired, recycle_restore


def recycle_reactivate(db, key, ids):
    changed = db.execute("UPDATE mcp_servers SET enabled = 1 WHERE protected = 1 AND enabled = 0"
                         " AND id IN (SELECT value FROM json_each(?))", (ids,)).rowcount
    db.execute("DELETE FROM settings WHERE key = ?", (key,))
    return changed


def recycle_reinstate(db, kind, uid, ids, index):
    if kind.restoring is not None:
        kind.restoring(uid, ids)
    db.execute(*recycle_restore(kind, uid, ids))
    if kind.search is not None:
        for ident in ids:
            index(kind.search, ident)


class RecycleBatch:
    def __init__(self, db, kind, name, uid, *, only=None, edge=None):
        self.db, self.kind, self.name, self.uid = db, kind, name, uid
        self.edge, self.only = edge, only is not None
        if edge is not None:
            query, self.recheck = recycle_expired(kind, edge)
            self.rows = iter(db.execute(*query).fetchall())
        else:
            if uid is None:
                raise ValueError("missing owner")
            self.recheck = f"SELECT 1 FROM {kind.table} WHERE id = ? AND user_id = ? AND deleted IS NOT NULL"
            self.rows = iter(only if self.only else db.execute(*recycle_candidates(kind, uid)).fetchall())

    def __iter__(self):
        return self

    def __next__(self):
        for row in self.rows:
            ident = row if self.only else row["id"]
            if self.edge is not None:
                if self.db.execute(self.recheck, (ident, self.edge)).fetchone():
                    return row["user_id"], ident, None
                continue
            if self.db.execute(self.recheck, (ident, self.uid)).fetchone() is None:
                continue
            key = None
            if not self.only:
                key = ((self.name, row[self.kind.group] or ident, row["deleted"]) if self.kind.group
                       else (self.name, ident))
            return self.uid, ident, key
        raise StopIteration
