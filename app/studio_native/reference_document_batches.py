"""Строки рамок, пакеты субтитров, проверка ответов и выборка документов."""
import json

from .reference_layout_editor import translation_batch
from .reference_scan_jobs import scan_corrections
from .reference_translation_io import scan_notice, subtitle_updates
from .reference_translation_pieces import translation_glossary_rows


def scan_spot_lines(content, scale, line):
    from .reference_documents import spot_lines
    return [line(*row) for row in spot_lines(content, scale)]


def scan_spot_groups(lines, gap, heights):
    from .reference_documents import spot_blocks
    rows = [(line.text, line.box) for line in lines]
    return [{"source": text, "box": list(box)} for text, box in spot_blocks(rows, gap, heights)]


def scan_saved_boxes(content, scale):
    from .reference_documents import spot_lines
    return json.dumps([[text, *points] for text, points in spot_lines(content, scale)], ensure_ascii=False)


def scan_revision_rows(sid, pages, fresh, incomplete, warning):
    changes = scan_corrections(pages, fresh, incomplete, warning)
    return ("UPDATE scan_pages SET text = ?, recognized = coalesce(recognized, text), detail = ?"
            " WHERE scan_id = ? AND n = ?", [(text, words, sid, n) for text, words, n in changes])


def scan_coordinates_query(sid, wanted, probe):
    if probe:
        return f"SELECT 1 FROM scan_pages WHERE scan_id = ? AND {wanted} LIMIT 1", (sid,)
    return f"SELECT n, media_id FROM scan_pages WHERE scan_id = ? AND {wanted} ORDER BY n", (sid,)


def scan_waiting_count(pages):
    return sum(p["state"] == "waiting" for p in pages)


def translation_numbered(batch, parts):
    from .reference import numbered
    first, last, stage, sources = translation_batch(batch, parts)
    return first, last, stage, numbered(sources)


def translation_numbered_result(batch, answer):
    from .reference import parse_numbered
    texts = parse_numbered(answer, len(batch))
    if texts is not None:
        return [(p["n"], text) for p, text in zip(batch, texts)]


def translation_subtitle_updates(waiting, firsts, completed, lang):
    cached = {p["n"]: p["text"] for p in completed}
    return subtitle_updates(waiting, firsts, cached, lang)


def translation_scan_notice(source, scan, pages, review, unread):
    count, check = scan_notice(source, pages)
    return (review if check else unread).format(count, scan["pages"]) if count else None


def translation_set_glossary(uid, body):
    pairs = translation_glossary_rows(uid, body.glossary)
    return (("DELETE FROM translate_glossary WHERE user_id = ?", (uid,)),
            ("INSERT INTO translate_glossary(user_id, n, term, translation) VALUES (?, ?, ?, ?)", pairs),
            ("UPDATE users SET translate_tone = ? WHERE id = ?", (body.tone, uid)))


def translation_previews_query(ids):
    if ids:
        return ("SELECT translation_id, state, source, text, sep FROM translation_parts"
                " WHERE translation_id IN (SELECT value FROM json_each(?)) ORDER BY translation_id, n",
                (json.dumps(ids),))


def translation_restore_query(uid, ids, condition):
    return (f"SELECT id FROM scans WHERE user_id = ? AND deleted IS NOT NULL AND {condition} AND id IN"
            " (SELECT scan_id FROM translations WHERE id IN (SELECT value FROM json_each(?)))",
            (uid, json.dumps(ids)))


def translation_expired_scan(row, expires, terminal, error):
    if row is not None and expires is not None and row["deleted"] >= expires:
        row = None
    if row is not None and row["state"] not in terminal:
        raise error(409, {"code": "running", "message": "распознавание ещё останавливается — удалите чуть позже"})
    return row


def document_visible_query(uid, id, columns, translation):
    table = "translations" if translation else "scans"
    return f"SELECT {columns} FROM {table} WHERE id = ? AND user_id = ? AND deleted IS NULL", (id, uid)


def document_list_filter(hidden):
    return " AND deleted IS NULL" + (f" AND id NOT IN ({hidden})" if hidden else "")
