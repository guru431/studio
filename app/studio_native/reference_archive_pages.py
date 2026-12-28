"""Страницы выгрузки и сводка доступных разделов."""
from .reference_archive_index import export_counts
from .reference_export_state import takeout_tree
from .reference_record_pages import archive_page, archive_gallery_page


class ArchivePages:
    def __init__(self, db, uid, source, live, limit):
        self.db = db
        self.uid, self.source, self.live = uid, source, live
        self.limit, self.last = limit, None
        self.done = False

    def __iter__(self):
        return self

    def __next__(self):
        if self.done:
            raise StopIteration
        if self.live is None:
            query = archive_gallery_page(self.source, self.uid, self.last, self.limit)
        else:
            query = archive_page(self.source, self.uid, self.live, self.last, self.limit)
        rows = self.db.execute(*query).fetchall()
        if not rows:
            self.done = True
            if self.live is None or self.last is not None:
                raise StopIteration
        elif self.live is not None and len(rows) < self.limit:
            self.done = True
        else:
            self.last = rows[-1]
        return rows


def archive_summary(db, uid, selected, registry, storage, sections, projects):
    tables, trash, filters, galleries = registry
    query = export_counts(tables, trash, filters, galleries)
    *sizes, protected = db.execute(query, (uid,)).fetchone()
    counts = dict(zip(("chat", *tables), sizes, strict=True))
    trashed = sum(value["count"] for value in storage(uid, set(sections))["trash"].values())
    files = {r[0]: True for r in db.execute(
        "SELECT media_id FROM chat_project_files WHERE user_id=? AND media_id IS NOT NULL", (uid,))}
    tree = takeout_tree(projects(uid, files))
    return {"counts": counts, "selected": list(selected), "trash": trashed, "protected_chats": protected, "tree": tree}
