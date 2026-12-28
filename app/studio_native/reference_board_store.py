"""История, счётчики очередей и результаты панели «В работе»."""
from .reference_activity_queries import history_queries, job_results, visible_jobs
from .reference_job_board import job_cards
from .reference_job_activity import activity_waiting
from .reference_jobs import job_lists


def board_queues(db, uid, hidden, ident, tables, queues, size):
    by_section = {}
    for section, counts, items, values in history_queries(uid, hidden, ident, tables):
        if queues is not None:
            total, queued = db.execute(counts, values).fetchone()
            queues[section] = {"queued": queued, "running": total - queued}
        by_section[section] = db.execute(items, (*values, size)).fetchall()
    return by_section


def board_result(db, uid, item, tables, access, readers):
    record, media_protected, require_media = access
    private, read_scan, joined = readers
    section, ident = item["section"], item["id"]
    table = tables.get(section)
    if not table or item["state"] != "done":
        return
    row = db.execute(f"SELECT * FROM {table} WHERE id=? AND user_id=? AND state='done' AND deleted IS NULL",
                           (ident, uid)).fetchone()
    if not row or section not in ("photo", "video") and record(table, uid, ident):
        return
    mids, text = [], ""
    if section in ("photo", "video", "speech"):
        mids = [row["media_id"]]
    elif section == "transcribe":
        text = row["text"] or ""
        mids = [r[0] for r in db.execute("SELECT media_id FROM transcript_files WHERE transcript_id=? AND user_id=?",
                                         (ident, uid))]
    elif section == "ocr" and not private(ident):
        text = read_scan(ident)
    elif section == "translate":
        text = joined(ident)
    files = []
    for mid in filter(None, mids):
        info = db.execute("SELECT download_name FROM media WHERE user_id=? AND id=?", (uid, mid)).fetchone()
        if info and not media_protected(uid, mid):
            require_media(uid, mid)
            files.append((mid, info[0]))
    job_results(item, text, files)


def board_waiting(db, uid, hidden, now, lifetime, sources, waiting):
    chats = ()
    if "chat" not in hidden:
        chats = db.execute(
                "SELECT c.id,c.title,min(p.created) FROM chat_pending p JOIN chats c ON c.id=p.chat_id"
                " JOIN messages m ON m.id=p.message_id WHERE c.user_id=? AND c.deleted IS NULL"
                " AND p.resolved IS NULL AND p.created>=? AND NOT m.unchosen GROUP BY c.id",
            (uid, now - lifetime))

    cards = job_cards(uid, hidden, *sources)
    return activity_waiting(uid, chats, cards, waiting, "owui" in hidden,
                                 now, lifetime)


def board_overview(db, uid, digest, items, hidden, chat, limit):
    visible = visible_jobs(items, hidden)
    running, finished = job_lists(visible, [] if "chat" in hidden else chat(uid), limit)
    subscribed = db.execute("SELECT 1 FROM push_subs WHERE digest = ? UNION ALL"
                            " SELECT 1 FROM ntfy_devices WHERE user_id = ? AND digest = ? AND enabled = 1",
                            (digest, uid, digest)).fetchone()
    return running, finished, subscribed is not None
