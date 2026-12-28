"""Ограничения связанных сканов, выдача поиска и восстановление индекса."""
import json

from .reference_history_queries import search_detail_query
from .reference_history_search import search_groups
from .reference_record_access import restricted_query
from .reference_screen import locked_item_kinds


def scope_scans(uid, identifier, shared):
    sql = ("SELECT s.origin, EXISTS(SELECT 1 FROM translations t WHERE t.user_id=s.user_id AND t.scan_id=s.id) "
           "FROM scans s WHERE s.user_id=?1 AND ")
    if shared is None:
        return sql + "s.id=?2", (uid, identifier)
    return (sql + "s.id IN (SELECT id FROM scans WHERE user_id=?1 AND source_media_id=?2 "
           "UNION SELECT scan_id FROM scan_pages WHERE user_id=?1 AND media_id=?2 "
           "UNION SELECT value FROM json_each(?3))", (uid, identifier, json.dumps(shared)))


def scan_origins(rows):
    result = set()
    for origin, translated in rows:
        result.add("ocr")
        if origin == "chat":
            result.add("chat")
        if translated:
            result.add("translate")
    return result


def restricted_assets(assets, closed, viewer, sources):
    if not closed:
        return
    selected = [(uid, mid) for uid, mid in assets if viewer is None or uid == viewer]
    if selected:
        kinds = locked_item_kinds(closed, sources)
        return restricted_query(closed, sources), {"assets": json.dumps(selected), "closed": json.dumps(list(closed)),
                                                   "item_kinds": json.dumps(sorted(kinds))}


def search_index_writes(titles, normalized):
    writes = [(f"DELETE FROM search_docs WHERE section = ? AND item IN"
               f" (SELECT id FROM {table} WHERE deleted IS NOT NULL)", (name,)) for name, (table, _) in titles.items()]
    writes.append(("INSERT INTO search(search) VALUES ('delete-all')", ()))
    writes.append((f"INSERT INTO search(rowid, body) SELECT id, {normalized} FROM search_docs", ()))
    return writes


def index_document(section, item_id, titles, docs):
    table = titles[section][0]
    delete = ("DELETE FROM search_docs WHERE section = ? AND item = ?", (section, item_id))
    live = (f"SELECT 1 FROM {table} WHERE id = ? AND deleted IS NULL", (item_id,))
    writes = [(f"INSERT INTO search_docs(section, item, part, user_id, model, created, body) {select}", (item_id,))
              for select in docs[section]]
    return delete, live, writes


def search_metadata_queries(rows, uid, titles, thumbnails):
    return [(search_detail_query(section, len(ids), titles, thumbnails), (uid, *ids))
            for section, ids in search_groups(rows, "doc").items()]


def search_metadata(groups, uid, hidden, sections):
    details = {}
    for rows in groups:
        for row in rows:
            meta = dict(row)
            if hidden and (thumbnail := meta.get("thumbnail")) and sections(uid, thumbnail).intersection(hidden):
                del meta["thumbnail"]
            details[row["doc"]] = meta
    return details
