"""Учёт файлов при потоковой выгрузке, план подсчёта и повторная проверка защиты."""
from .reference_export_state import takeout_manifest, takeout_media_entry


class ArchiveIndex:
    def __init__(self, uid, paths, protected):
        self.uid, self.paths, self.protected = uid, paths, protected
        self.watched, self.missing = set(), set()
        self.listed, self.entries, self.counts = [], [], {}

    def get(self, key):
        if key is not None and not self.protected(self.uid, key):
            self.watched.add(key)
            if key not in self.paths:
                self.missing.add(key)
            return self.paths.get(key)

    def absent(self, key):
        self.missing.add(key)

    def readable(self):
        return not any(self.protected(self.uid, mid) for mid in sorted(self.watched))

    def released(self):
        self.watched.clear()

    def file(self, row, size, digest):
        self.listed.append(takeout_media_entry(row, self.paths[row["id"]], size, digest))

    def entry(self, path, digest):
        self.entries.append({"path": path, "sha256": digest})

    def start(self, name):
        self.counts[name] = 0

    def page(self, name, n, size):
        self.counts[name] = self.counts.get(name, 0) + size
        return f"{name}/{n:04d}.json"

    def chats(self, ids):
        self.counts["chats"] = 0
        return [r["id"] for r in ids]

    def chat(self, chat_id):
        self.counts["chats"] += 1
        return f"chats/{chat_id}.json"

    def manifest(self, version, now, user, sections):
        visible = (mid for mid in sorted(self.missing) if not self.protected(self.uid, mid))
        result = takeout_manifest(version, now, user, sections, self.counts, self.listed, self.entries, visible)
        self.watched.update(item["media_id"] for item in self.listed)
        return result


def export_counts(tables, trash, filters, galleries):
    parts = ["(SELECT count(*) FROM chats WHERE user_id = ?1 AND deleted IS NULL)"]
    for section, (name, _) in tables.items():
        live = (" AND deleted IS NULL" if name in trash else "") + filters.get(name, "")
        expr = f"(SELECT count(*) FROM {name} WHERE user_id = ?1{live})"
        if section in galleries:
            expr += f" + (SELECT count(*) FROM ({galleries[section][1]}) WHERE user_id = ?1)"
        parts.append(expr)
    parts.append("(SELECT count(*) FROM chats WHERE user_id = ?1 AND deleted IS NULL AND protected_used = 1)")
    return "SELECT " + ", ".join(parts)


def export_info(token, rows, summary):
    return {"id": token, "files": len(rows), "bytes": sum(r["size"] for r in rows), "summary": summary}


def export_ticket(held, uid, now, limit):
    if held is not None and held[0] == uid and now() - held[2] <= limit:
        return held[1]
