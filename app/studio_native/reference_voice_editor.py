"""Подготовка записей голоса, проверка версии образца и снятие ссылок."""
from .reference_agent_json import json_encode
from .reference_voice_samples import _INSERT, _TRASH


def voice_query(uid, voice, live, many):
    count = f"(SELECT count(*) FROM voice_samples s WHERE s.voice_id = v.id AND {live}) AS sample_count"
    if many:
        return (f"SELECT v.*, {count} FROM voices v WHERE user_id = ? AND deleted IS NULL ORDER BY created, id",
                (uid,))
    return (f"SELECT v.*, {count} FROM voices v WHERE v.id = ? AND v.user_id = ? AND v.deleted IS NULL", (voice, uid))


def voice_sample_query(uid, voice, sample, live, many):
    if many:
        return (f"SELECT * FROM voice_samples s WHERE voice_id = ? AND user_id = ? AND {live} ORDER BY created, id",
                (voice, uid))
    return (f"SELECT * FROM voice_samples s WHERE id = ? AND voice_id = ? AND user_id = ? AND {live}",
            (sample, voice, uid))


def voice_activate(uid, voice, sample):
    return ("UPDATE voices SET media_id = ?, ref_text = ?, duration = ? WHERE id = ? AND user_id = ?",
            (sample["media_id"], sample["ref_text"], sample["duration"], voice, uid))


def voice_insert(voice, uid, name, text, media, duration, now):
    return ("INSERT INTO voices(id, user_id, name, ref_text, media_id, duration, created) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (voice, uid, name, text, media, duration, now))


def voice_draft_payload(uid, mid, duration, now, lifetime):
    return json_encode(["voice-draft", uid, mid, duration, now + lifetime])


def voice_live_draft(draft, uid, alive, referenced):
    if draft and alive(uid, draft[0]) and not referenced(uid, draft[0]):
        return draft


def voice_retirement(uid, media_ids, referenced, lookup):
    rows = []
    for mid in media_ids:
        if not referenced(uid, mid):
            row = lookup(mid, uid)
            if row is not None:
                rows.append(tuple(row))
    return rows, [(mid,) for mid, _ in rows]


def voice_samples_index(samples):
    return {s["id"]: s for s in samples}


def voice_retired(retired, now):
    return _TRASH, [(sid, now) for sid in retired]


def voice_replace(current, previous, sample, media, text, duration):
    if sample["media_id"] != previous["media_id"]:
        return None
    return ("UPDATE voice_samples SET media_id = ?, ref_text = ?, duration = ? WHERE id = ?",
            (media, text, duration, sample["id"]), current["media_id"] == previous["media_id"])


def voice_add(uid, voice, sample, text, media, duration, now):
    return _INSERT, (sample, voice, uid, text, media, duration, now)


def voice_drop(voice, sample, now):
    if voice["sample_count"] <= 1:
        return None
    return _TRASH, (sample["id"], now()), voice["media_id"] == sample["media_id"]


def voice_order(row):
    return (("SELECT name FROM voices WHERE id = ?", (row["voice_id"],)),
            ("SELECT count(*) FROM voice_samples o, voice_samples s WHERE s.id = ? AND o.voice_id = s.voice_id"
             " AND (o.created, o.id) <= (s.created, s.id)", (row["id"],)))


def voice_restore_allowed(uid, counts, lookup, maximum):
    return all(lookup(uid, voice)["sample_count"] + count <= maximum for voice, count in counts)


def voice_probe_error(conn, probing, uid):
    if conn.kind != "srvllm":
        return {"code": "voice", "message": "голос по образцу — у озвучки шлюза srvllm"}
    if uid in probing:
        return {"code": "busy", "message": "проба уже идёт — дождитесь её"}
