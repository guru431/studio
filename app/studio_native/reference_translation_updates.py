"""Translation progress, source scans and ordered text for export."""


def translation_job_detail(db, stage, translation):
    db.execute("UPDATE translations SET detail = ? WHERE id = ? AND state = 'working'", (stage, translation))


def translation_set_origin(db, language, translation):
    db.execute("UPDATE translations SET detected_lang = ? WHERE id = ?", (language, translation))


def translation_target_language(db, language, translation):
    db.execute("UPDATE translations SET result_lang = ? WHERE id = ?", (language, translation))


def translation_page_states(db, scan_id):
    return db.execute("SELECT state, detail FROM scan_pages WHERE scan_id = ? ORDER BY n", (scan_id,)).fetchall()


def translation_job_record(db, translation):
    return db.execute("SELECT * FROM translations WHERE id = ?", (translation,)).fetchone()


def translation_waiting_parts(db, translation):
    return db.execute("SELECT n, source, box FROM translation_parts WHERE translation_id = ? AND state = 'waiting' "
               "ORDER BY n", (translation,)).fetchall()


def translation_first_box(db, translation):
    return db.execute("SELECT box FROM translation_parts WHERE translation_id=? AND n=1", (translation,)).fetchone()


def translation_export_parts(db, translation):
    return db.execute("SELECT state, source, text FROM translation_parts WHERE translation_id = ? ORDER BY "
               "n", (translation,))


def translation_scan_progress(db, scan_id, uid):
    return db.execute("SELECT state, detail FROM scans WHERE id = ? AND user_id = ?", (scan_id, uid)).fetchone()


def translation_source_boxes(db, translation):
    return db.execute("SELECT source, box FROM translation_parts WHERE translation_id = ? AND box IS NOT NULL ORDER "
               "BY n", (translation,))


def translation_export_pairs(db, translation):
    return db.execute("SELECT source, text FROM translation_parts WHERE translation_id=? ORDER BY "
               "n", (translation,)).fetchall()


def translation_repeat_source(db, translation):
    return db.execute("SELECT source FROM translations WHERE id = ?", (translation,)).fetchone()[0]
