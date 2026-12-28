"""Подсчёт места, группировка корзины и массовое перемещение ошибок."""
from .reference_activity_queries import trash_query, storage_queries
from .reference_recycle import recycle_items, recycle_storage
from .reference_recycle_queries import (
    recycle_locked, recycle_exclusions, recycle_group, failed_counts, gallery_space, failed_writes,
)


def _entry(name: str, kind, row) -> tuple:
    title = kind.title(row) if kind.title else row[kind.column]
    return name, kind.section, row["id"], title, kind.fallback, kind.title is None


def _trash_rows(db, uid, hidden, kinds):
    for name, kind in kinds.items():
        if kind.section in hidden:
            continue
        locked, args = recycle_locked(kind, uid, hidden)
        sql = trash_query(kind, recycle_exclusions(kind, "id"), locked)
        for row in db.execute(sql, (uid, *args)):
            yield _entry(name, kind, row), row[kind.group or "id"], row["deleted"], row["bytes"]


def recycle_listing(db, uid, hidden, kinds, head):
    return recycle_items(_trash_rows(db, uid, hidden, kinds), head)


def recycle_usage(db, user_id, hidden, kinds, failed_tables, gallery, limits) -> dict:
    """`heaviest` — без разделов, закрытых блокировкой (названия — содержимое); медиа диалога — в весе диалога."""
    head, limit = limits
    photos, videos = gallery
    heaviest, trashed, failed = [], [], []
    for name, kind in kinds.items():
        visible = not kind.live and kind.section not in hidden
        locked, args = recycle_locked(kind, user_id, hidden) if visible else ("", ())
        top, total = storage_queries(kind, recycle_exclusions(kind, "t.id"), locked)
        if visible:
            heaviest.extend((_entry(name, kind, row), row["bytes"])
                            for row in db.execute(top, (user_id, *args, limit)))
        count, size = db.execute(total, (user_id,)).fetchone()
        trashed.append((kind.section, count, size))
    counts = db.execute(*failed_counts(failed_tables, user_id))
    for table, row in zip(failed_tables, counts, strict=True):
        failed.append((kinds[table].section, row[0]))
    for name, query, args in gallery_space(photos, videos, hidden, user_id, limit):
        for row in db.execute(query, args):
            heaviest.append((_entry(name, kinds[name + "_trash"], row), row["bytes"]))
    return recycle_storage(heaviest, trashed, failed, head, limit)


def recycle_move_failed(db, user_id, sections, failed_sections, failed_tables, now) -> int:
    """Неудачные и отменённые записи разделов без содержимого (failed_tables) — в корзину (кончившиеся: идущих среди них
    нет). Итог — сколько."""
    writes = failed_writes(sections, failed_sections, failed_tables, user_id, now)
    moved = sum(db.execute(*query).rowcount for query in writes)
    return moved


def recycle_members(db, kind, uid, item_id, live):
    return [row["id"] for row in db.execute(*recycle_group(kind, uid, item_id, live))]
