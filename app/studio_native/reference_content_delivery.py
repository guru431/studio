"""Подбор голоса, проверка источника при чтении, публикация и отзыв ссылок."""
from .reference_audio_dispatch import speech_translation_query
from .reference_audio_history import speech_dialog, speech_sample
from .reference_narration import voice_default
from .reference_owner_records import protected_record
from .reference_speech_history import speech_latest, speech_translation_routed


def reading_voice(db, uid, conn, model, order, presets, fallback):
    last = db.execute(*speech_latest(uid, conn, model, order)).fetchone()
    if conn.kind == "srvllm":
        return speech_sample(db, uid, last)
    return voice_default(presets(conn, model), last, conn.s06, fallback)


def reading_origin(db, uid, origin, dialog_routed, private_scan, connection_routed):
    if origin.kind == "chat":
        dialog, routed = speech_dialog(db, uid, origin.id)
        if routed or dialog_routed(uid, dialog):
            return "cleaner_dialog"
    if origin.kind in ("translate", "ocr"):
        table = "translations" if origin.kind == "translate" else "scans"
        if protected_record(db, table, uid, origin.id):
            return "protected"
        if origin.kind == "ocr":
            if db.execute("SELECT 1 FROM scans WHERE id=? AND user_id=?", (origin.id, uid)).fetchone() and private_scan(origin.id):
                return "cleaner_ocr"
        else:
            row = db.execute(*speech_translation_query(uid, origin.id)).fetchone()
            routed = speech_translation_routed(row)
            if routed is None:
                routed = connection_routed(uid, row["connection_id"])
            if routed:
                return "cleaner_translate"


def delivery_item(db, kind, row, galleries, require):
    if kind == "translations" and row["mcp_share_blocked"]:
        return "Перевод защищённого источника нельзя открыть по ссылке"
    if kind in ("transcripts", "scans", "speeches"):
        require(row)
    if kind == "speech_chats":
        for entry in row:
            require(entry)
    if kind in galleries and "mcp_server_id" in row.keys() and not db.execute(
            "SELECT 1 FROM mcp_servers WHERE id = ? AND protected = 0", (row["mcp_server_id"],)).fetchone():
        return "Файл защищённого источника нельзя открыть по ссылке"


def delivery_pin_failure(db, row, ip, detail, record, reserved, limits):
    maximum, pause = limits
    uid = row["user_id"]
    fails = db.execute("UPDATE chat_shares SET fails = fails + 1 WHERE id = ? RETURNING fails",
                       (row["id"],)).fetchone()[0]
    record(uid, "share_pin_fail", detail=detail, ip=ip)
    if fails >= maximum:
        db.execute("DELETE FROM chat_shares WHERE id = ?", (row["id"],))
        record(uid, "share_locked", detail="revoked", ip=ip)
        return fails
    if reserved == pause:
        record(uid, "share_locked", detail="pause", ip=ip)


def delivery_password_failure(db, row, request, ip, record, maximum):
    uid, lid = row["user_id"], row["id"]
    failures = db.execute(
        "INSERT INTO project_link_failures(link_id,failures) VALUES(?,1) ON CONFLICT(link_id) DO UPDATE"
        " SET failures=failures+1 RETURNING failures", (lid,)).fetchone()[0]
    record(uid, "file_link_password_fail", ip=ip(request))
    if failures >= maximum:
        db.execute("DELETE FROM project_links WHERE id=?", (lid,))
        record(uid, "file_link_revoke", ip=ip(request))
        return True
    return False
