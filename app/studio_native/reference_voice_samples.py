"""Редактор голосов, сверка ревизии и план изменения записей."""
from .reference_agent_json import json_encode
from .reference_digests import sha256_hex
from .reference_speech_records import voice_changes


def voice_revision(voice, samples):
    value = json_encode([voice["name"], voice["media_id"], [tuple(s) for s in samples]])
    return sha256_hex(value.encode("utf-8"))


def voice_asr_error(text, limit):
    if not text:
        return "в образце не удалось распознать речь — запишите ещё раз или введите текст вручную"
    if len(text) > limit:
        return f"распознанный текст длиннее {limit} знаков — выберите запись покороче"


def voice_title(value, maximum):
    name = value.strip()
    if not 1 <= len(name) <= maximum:
        raise ValueError("name", f"имя голоса — от 1 до {maximum} знаков")
    return name


def voice_batch_title(body, maximum, samples_max):
    name = voice_title(body.name, maximum)
    if body.selected >= len(body.samples) or len(body.samples) > samples_max:
        raise ValueError("samples", "неверный список образцов голоса")
    return name


def voice_draft_info(record, uid, now):
    purpose, owner, mid, duration, expires = record
    if purpose == "voice-draft" and owner == uid and now <= expires:
        return mid, duration


def voice_draft_ids(uploads, resolve):
    return {draft[0] for token in uploads if (draft := resolve(token))}


_INSERT = "INSERT INTO voice_samples(id,voice_id,user_id,ref_text,media_id,duration,created) VALUES (?, ?, ?, ?, ?, ?, ?)"
_TRASH = "INSERT INTO voice_sample_trash(id, deleted) VALUES (?, ?)"


def voice_archive(sample, archived, now):
    return ((_INSERT, (archived, sample["voice_id"], sample["user_id"], sample["ref_text"], sample["media_id"],
                       sample["duration"], now)), (_TRASH, (archived, now)))


def voice_batch_queries(uid, voice, name, plan, old, selected, creating):
    changes, active, retired = voice_changes(plan, old, selected, voice if creating else None)
    create = None
    if creating:
        _, text, mid, duration, created = plan[0]
        create = ("INSERT OR IGNORE INTO voices(id, user_id, name, ref_text, media_id, duration, created)"
                  " VALUES (?, ?, ?, ?, ?, ?, ?)", (voice, uid, name, text, mid, duration, created))
    updates = []
    for insert, archive, fields in changes:
        if insert:
            sid, text, mid, duration, created = fields
            updates.append((archive, _INSERT, (sid, voice, uid, text, mid, duration, created)))
        else:
            updates.append((archive, "UPDATE voice_samples SET ref_text = ?, media_id = ?, duration = ? WHERE id = ?", fields))
    if active is not None:
        updates.append((None, "UPDATE voices SET name = ?, ref_text = ?, media_id = ?, duration = ? WHERE id = ?",
                        (name, *active, voice)))
    return create, updates, retired


def voice_sample_title(voice, index):
    return f"{voice['name'] if voice else ''} · {index}"


def voice_restore_counts(uid, ids):
    return ("SELECT voice_id, count(*) FROM voice_samples WHERE user_id = ?"
            " AND id IN (SELECT value FROM json_each(?)) GROUP BY voice_id", (uid, json_encode(ids)))


def voice_media(row, samples):
    return {s[0] for s in samples} | {row["media_id"]}
