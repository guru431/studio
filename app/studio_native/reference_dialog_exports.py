"""Эталон экспорта, версий вложений и копирования истории."""
import hashlib
import zlib


def dialog_stats_queries(uid, by, now, start, projects, visible):
    names = None
    if by == "project":
        names = ("SELECT p.id, p.name" + projects + " WHERE " + visible + " AND p.inbox=0", {"uid": uid, "now": now})
    return names, (
        "WITH runs AS (SELECT m.created, m.model, m.usage, m.gen_ms, c.project_id,"
        " ROW_NUMBER() OVER (PARTITION BY coalesce(m.generation_origin, m.id)"
        " ORDER BY m.id IS NOT coalesce(m.generation_origin, m.id), m.created, m.rowid) AS copy"
        " FROM messages m JOIN chats c ON c.id = m.chat_id"
        " WHERE c.user_id = ? AND c.deleted IS NULL AND m.role = 'assistant' AND m.status <> 'streaming'"
        " AND m.created >= ?) SELECT * FROM runs WHERE copy=1", (uid, start))


def dialog_budget_query(uid, midnight, end):
    return ("SELECT chat_token_budget, (SELECT SUM(tokens) FROM chat_daily_usage WHERE user_id = ?"
            " AND created >= ? AND created < ?) FROM users WHERE id = ?", (uid, midnight, end, uid))


def dialog_file_queries(chat):
    return (("SELECT a.name, a.media_id, md.size, md.mime FROM attachments a JOIN messages m ON m.id = a.message_id"
             " JOIN media md ON md.id = a.media_id AND md.user_id = a.user_id WHERE m.chat_id = ? AND m.unchosen = 0"
             " ORDER BY m.created, m.rowid, a.created, a.rowid", (chat,)),
            ("SELECT name, size, mime, media_id FROM chat_media WHERE chat_id = ? AND deleted IS NULL"
             " ORDER BY created, rowid", (chat,)),
            ("SELECT id, tools FROM messages WHERE chat_id = ? AND role = 'assistant' AND unchosen = 0"
             " AND tools IS NOT NULL ORDER BY created, rowid", (chat,)))


def dialog_version_queries(chat, uid, limit):
    return (("SELECT a.name, a.artifact_name, md.id AS mid, md.mime, m.id AS message_id, m.created, m.rowid AS order_id FROM attachments a"
             " JOIN messages m ON m.id = a.message_id JOIN media md ON md.id = a.media_id AND md.user_id = a.user_id"
             " WHERE m.chat_id = ? AND m.role = 'assistant' AND m.unchosen = 0 AND a.user_id = ?"
             " ORDER BY m.created DESC, m.rowid DESC, a.rowid DESC LIMIT ?", (chat, uid, limit + 1)),
            ("SELECT id, tools, created, rowid FROM messages WHERE chat_id = ? AND role = 'assistant' AND unchosen = 0"
             " AND instr(tools, '\"local_media\"') > 0 ORDER BY created DESC, rowid DESC LIMIT ?", (chat, limit + 1)))


def dialog_archive_queries(chat, uid):
    return (("SELECT a.media_id FROM attachments a JOIN messages m ON m.id=a.message_id WHERE m.chat_id=? AND a.user_id=?"
             " UNION SELECT media_id FROM chat_media WHERE chat_id=? AND user_id=? AND deleted IS NULL", (chat, uid, chat, uid)),
            ("SELECT a.name, m.rel_path, m.size, a.created FROM attachments a JOIN messages g ON g.id = a.message_id"
             " LEFT JOIN media m ON m.id = a.media_id AND m.user_id = a.user_id"
             " WHERE g.chat_id = ? AND a.user_id = ? ORDER BY a.created, a.rowid", (chat, uid)),
            ("SELECT c.name, m.rel_path, m.size, c.created FROM chat_media c"
             " LEFT JOIN media m ON m.id = c.media_id AND m.user_id = c.user_id"
             " WHERE c.chat_id = ? AND c.user_id = ? AND c.deleted IS NULL ORDER BY c.created, c.rowid", (chat, uid)),
            ("SELECT tools FROM messages WHERE chat_id = ? AND unchosen = 0 ORDER BY created, rowid", (chat,)))


def dialog_archive_ready(local):
    return any(item[1] for item in local)


def dialog_archive_missing(names):
    return ("\n".join(names) + "\n").encode()


class ArchiveTransfer:
    def __init__(self, room):
        self.room, self.crc, self.size = room, 0, 0

    def append(self, chunk, live):
        self.size += len(chunk)
        if self.size > self.room or not live():
            return False
        self.crc = zlib.crc32(chunk, self.crc)
        return True


def dialog_word_setup(document, title, mm, pt):
    document.core_properties.title = title
    section = document.sections[0]
    section.page_width, section.page_height = mm(210), mm(297)
    section.left_margin = section.right_margin = mm(20)
    section.top_margin = section.bottom_margin = mm(20)
    normal = document.styles["Normal"]
    normal.font.name, normal.font.size = "Calibri", pt(11)
    normal.paragraph_format.space_after = pt(6)


def dialog_printable(tokens, document):
    return len(tokens) == 1 and tokens[0].type == "html_block" and tokens[0].content == document


def dialog_copy_queries(columns, source, point):
    if any(not c.isascii() or not c.isidentifier() for c in columns):
        raise ValueError("columns")
    fields = ", ".join(columns)
    marks = ", ".join("?" * len(columns))
    if point is not None:
        query = (f"SELECT id, generation_origin, {fields} FROM messages WHERE chat_id = ? AND unchosen = 0"
                 " AND (created, rowid) < (?, ?) ORDER BY created, rowid", (source, *point))
        insert = f"INSERT INTO messages(id, chat_id, generation_origin, {fields}) VALUES (?, ?, ?, {marks})"
    elif source is not None:
        keys = ", ".join("?" * len(source))
        query = (f"SELECT id, message_id, {fields} FROM attachments WHERE message_id IN ({keys})"
                 " ORDER BY created, rowid", tuple(source))
        insert = f"INSERT INTO attachments(id, user_id, message_id, {fields}) VALUES (?, ?, ?, {marks})"
    else:
        query = None
        insert = f"INSERT INTO attachments(id, user_id, {fields}) VALUES (?, ?, {marks})"
    return query, insert


def dialog_copy_ids(rows, uuid):
    return {row["id"]: uuid().hex for row in rows}


def project_block_finish(item, digest, end, size, root):
    if digest is not None:
        item["hashes"].append(digest)
        item["offset"] = end + 1
    if item["offset"] == size:
        if hashlib.sha256(b"".join(item["hashes"])).hexdigest() != root:
            return False
        item["busy"] = True
    return True


def project_file_write(item, uid, pid, parent, name, now, fields):
    mid, section, mtime = fields
    return ("INSERT INTO chat_project_files(id, project_id, user_id, parent_id, name, name_key, created,"
            " media_id, source_section, mtime) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (item, pid, uid, parent, name, name.casefold(), now, mid, section, now if mid is None else mtime))
