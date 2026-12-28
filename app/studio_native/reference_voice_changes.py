"""Применение правок образцов к текущей транзакции редактора голоса."""
from .reference_voice_editor import (
    voice_add, voice_drop, voice_order, voice_replace, voice_restore_allowed, voice_retired, voice_samples_index,
)
from .reference_voice_samples import (
    voice_archive, voice_batch_queries, voice_media, voice_restore_counts, voice_revision, voice_sample_title,
)


def _archive(db, sample, now, new_id):
    for query in voice_archive(sample, new_id().hex, now):
        db.execute(*query)


def voice_commit_batch(db, uid, voice, body, name, readers, clock):
    read, samples_of, prepare = readers
    now, new_id = clock
    creating = body.revision is None
    samples = [] if creating else samples_of(uid, voice)
    if not creating and body.revision != voice_revision(read(uid, voice), samples):
        return False
    old = voice_samples_index(samples)
    plan = prepare(uid, body, old, voice if creating else None)
    create, updates, retired = voice_batch_queries(uid, voice, name, plan, old, body.selected, creating)
    if create is not None and not db.execute(*create).rowcount:
        return False
    for archive, sql, args in updates:
        if archive is not None:
            _archive(db, archive, now(), new_id)
        db.execute(sql, args)
    if not creating:
        db.executemany(*voice_retired(retired, now()))
    return True


def voice_save_recording(db, uid, voice, recording, previous, readers, limits):
    sample_id, media, text, duration = recording
    read, sample_row, select = readers
    maximum, now, new_id = limits
    current = read(uid, voice)
    if previous is not None:
        sample = sample_row(uid, voice, sample_id)
        change = voice_replace(current, previous, sample, media, text, duration)
        if change is None:
            return None
        _archive(db, sample, now(), new_id)
        sql, args, active = change
        db.execute(sql, args)
        if active:
            select(uid, voice, sample_id)
    else:
        if current["sample_count"] >= maximum:
            return None
        sample_id = new_id().hex
        db.execute(*voice_add(uid, voice, sample_id, text, media, duration, now()))
    return sample_id


def voice_edit_text(db, uid, voice, sample, text, active, readers):
    read, select = readers
    db.execute("UPDATE voice_samples SET ref_text = ? WHERE id = ? AND user_id = ?", (text, sample["id"], uid))
    if active or read(uid, voice)["media_id"] == sample["media_id"]:
        select(uid, voice, sample["id"])
    return {"id": sample["id"], "text": text, "duration": sample["duration"]}


def voice_remove_member(db, uid, voice, sample, now, readers):
    read, samples_of, select = readers
    change = voice_drop(read(uid, voice), sample, now)
    if change is None:
        return False
    sql, args, active = change
    db.execute(sql, args)
    if active:
        select(uid, voice, samples_of(uid, voice)[0]["id"])
    return True


def voice_trash_title(db, row):
    title, position = voice_order(row)
    return voice_sample_title(db.execute(*title).fetchone(), db.execute(*position).fetchone()[0])


def voice_can_restore(db, uid, ids, read, maximum):
    counts = db.execute(*voice_restore_counts(uid, ids)).fetchall()
    return voice_restore_allowed(uid, counts, read, maximum)


def voice_purge(db, uid, ident, sample):
    table = "voice_samples" if sample else "voices"
    row = db.execute(f"SELECT media_id FROM {table} WHERE id = ? AND user_id = ?", (ident, uid)).fetchone()
    if row is None:
        return None
    samples = () if sample else db.execute("SELECT media_id FROM voice_samples WHERE voice_id = ? AND user_id = ?",
                                          (ident, uid))
    mids = voice_media(row, samples)
    db.execute(f"DELETE FROM {table} WHERE id = ? AND user_id = ?", (ident, uid))
    return mids
