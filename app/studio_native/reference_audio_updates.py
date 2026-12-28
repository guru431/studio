"""Editing, recovery and soft deletion of speech and transcript records."""


def speech_move_chat(db, now, uid, chat):
    db.execute("UPDATE speeches SET deleted = ? WHERE user_id = ? AND chat_id = ? AND deleted IS "
               "NULL", (now, uid, chat))


def speech_move_to_trash(db, now, speech_id):
    db.execute("UPDATE speeches SET deleted = ? WHERE id = ?", (now, speech_id))


def transcript_rename(db, name, transcript):
    db.execute("UPDATE transcripts SET name = ? WHERE id = ?", (name, transcript))


def transcript_apply_edits(db, edits, text, transcript):
    db.execute("UPDATE transcripts SET edits = ?, text = ? WHERE id = ?", (edits, text, transcript))


def transcript_restore_text(db, text, transcript):
    db.execute("UPDATE transcripts SET edits = NULL, text = ? WHERE id = ?", (text, transcript))


def transcript_move_to_trash(db, now, transcript):
    db.execute("UPDATE transcripts SET deleted = ? WHERE id = ?", (now, transcript))


def transcript_interrupted(db, detail, now):
    return db.execute("UPDATE transcripts SET state = 'error', detail = ?, finished = ? WHERE state NOT IN ('done', "
               "'error', 'cancelled', 'queued')", (detail, now)).rowcount


def transcript_discard_edits(db, transcript):
    db.execute("UPDATE transcripts SET edits = NULL WHERE id = ?", (transcript,))


def transcript_duration(db, duration, transcript):
    db.execute("UPDATE transcripts SET duration = ? WHERE id = ?", (duration, transcript))


def transcript_legacy_result(db, transcript, uid):
    return db.execute("SELECT legacy_result FROM transcripts WHERE id = ? AND user_id = ?", (transcript, uid)).fetchone()


def voice_update_name(db, name, voice, uid):
    db.execute("UPDATE voices SET name = ? WHERE id = ? AND user_id = ?", (name, voice, uid))


def voice_move_to_trash(db, now, voice):
    db.execute("UPDATE voices SET deleted = ? WHERE id = ?", (now, voice))


def voice_medium_location(db, medium, uid):
    return db.execute("SELECT id, rel_path FROM media WHERE id = ? AND user_id = ?", (medium, uid)).fetchone()
