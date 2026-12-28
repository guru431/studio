"""Эталон заданий MCP, передачи файлов и выдачи результатов разделов."""
from .reference_agent_json import json_decode, json_encode


def mcp_run_size(section, record, arguments, maximum):
    long = section == "speech" and record and isinstance(arguments.get("text"), str)
    if long and len(arguments["text"]) > maximum:
        return None
    parameters = {k: v for k, v in arguments.items() if k != "text"} if long else arguments
    return long, len(json_encode(parameters, allow_nan=False))


def mcp_run_files(files, tool, args, voice):
    if not files.keys() <= tool["files"].keys():
        return "files"
    if files.get("mask_artifact_id") is not None and ("artifact_id" not in files or voice or args.get("n", 1) != 1):
        return "mask"
    return None


def mcp_upload_plan(section, body, video, photo):
    keep = section == "video" and body.tool in video or section == "photo" and body.tool in photo
    mask = body.files.get("mask_artifact_id")
    return [(key, file, key == "artifact_id" and (mask is not None or (body.record and keep)))
            for key, file in body.files.items() if key != "mask_artifact_id"]


def mcp_speech_batch(parts, args, tool):
    return {"parts": parts, "args": {key: val for key, val in args.items() if key != "text"}, "jobs": tool["jobs"]}


def mcp_speech_next(raw):
    batch = json_decode(raw)["speech_batch"]
    return {**batch["args"], "text": batch["parts"][0]}, batch["jobs"]


def mcp_history_start(rid, session, labels, output, now, stamp, remote):
    section, server, tool = labels
    model, prompt, metadata = output
    return ("INSERT INTO mcp_section_jobs(id, user_id, section, server_id, server, tool, model, prompt, "
            "created, stamp, remote_id, status, result) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            [rid, session.uid, section, session.sid, server, tool, model, prompt, now, stamp, remote,
             "queued" if remote else "saving", json_encode(metadata) if metadata else None])


def mcp_history_item_query(uid, section, rid):
    visible = (" AND NOT EXISTS (SELECT 1 FROM transcripts t WHERE t.id = j.id AND t.user_id = j.user_id"
               " AND t.deleted IS NOT NULL)" if section == "transcribe" else "")
    return "SELECT * FROM mcp_section_jobs j WHERE user_id = ? AND section = ? AND id = ?" + visible, (uid, section, rid)


def mcp_history_delete(uid, section, rid):
    queries = []
    kind = {"photo": "images", "video": "videos"}.get(section)
    if kind:
        queries.append(("DELETE FROM chat_shares WHERE user_id = ? AND item_kind = ? AND item_id IN"
                        " (SELECT media_id FROM mcp_section_files WHERE job_id = ?)", (uid, kind, rid)))
    queries.append(("DELETE FROM mcp_section_jobs WHERE id = ?", (rid,)))
    return queries


def mcp_gallery_delete(row, source, mask, share):
    uid, job, mid = row["user_id"], row["mcp_job_id"], row["media_id"]
    queries = [("DELETE FROM mcp_gallery_trash WHERE id = ? AND user_id = ?", (row["id"], uid))]
    if share and mid:
        queries.append(("DELETE FROM chat_shares WHERE user_id = ? AND item_kind = ? AND item_id = ?", (uid, share, mid)))
    queries.append(("DELETE FROM mcp_section_files WHERE job_id = ? AND user_id = ? AND media_id = ?", (job, uid, mid)))
    remaining = ("SELECT result FROM mcp_section_jobs WHERE id = ? AND EXISTS"
                 " (SELECT 1 FROM mcp_section_files WHERE job_id = ? AND media_id IS NOT ? AND media_id IS NOT ?)",
                 (job, job, source, mask))
    return queries, remaining


def mcp_gallery_update(remaining, job, mid):
    if remaining is None:
        return "DELETE FROM mcp_section_jobs WHERE id = ?", (job,)
    if remaining["result"]:
        result = json_decode(remaining["result"])
        result["files"] = [f for f in result.get("files", []) if f["url"] != f"/api/media/{mid}"]
        return "UPDATE mcp_section_jobs SET result = ? WHERE id = ?", (json_encode(result, ensure_ascii=False), job)


def mcp_track_files(job, uid, ids, alive):
    return [(job, uid, mid) for mid in dict.fromkeys(ids) if mid and alive(uid, mid)]


class McpDownloads:
    def __init__(self, section, batch, missing, remaining):
        self.section = section
        self.batch = batch
        self.missing = missing
        self.remaining = remaining
        self.saved, self.retryable, self.media_ids = [], [], []

    def failed(self, aid, mime, name):
        self.missing = True
        if aid and not self.batch and ((self.section == "photo" and mime.startswith("image/"))
                                      or (self.section == "video" and mime.startswith("video/"))):
            self.retryable.append({"id": aid, "mime": mime, "name": name})

    def add(self, mid, mime, name, size):
        self.remaining -= size
        self.media_ids.append(mid)
        self.saved.append({"mime": mime, "name": name, "url": f"/api/media/{mid}"})

    def required(self, tool, photos, videos):
        if self.section == "photo" and tool in photos:
            return "image/"
        if self.section == "video" and tool in videos:
            return "video/"


def mcp_transfer_candidates(chat, uid, count):
    return (("SELECT a.id, a.name, a.media_id, a.message_id, m.mime, m.size FROM attachments a"
             " JOIN messages g ON g.id = a.message_id JOIN media m ON m.id = a.media_id AND m.user_id = a.user_id"
             " WHERE g.chat_id = ? AND a.user_id = ? AND a.cleaner_used = 0 AND g.role = 'user'"
             " ORDER BY a.created DESC, a.rowid DESC", (chat, uid)),
            ("SELECT c.id, c.name, c.media_id, c.mime, c.size FROM chat_media c JOIN media m ON m.id = c.media_id"
             " AND m.user_id = c.user_id WHERE c.chat_id = ? AND c.user_id = ? AND c.deleted IS NULL"
             " ORDER BY c.created DESC, c.rowid DESC LIMIT ?", (chat, uid, count)))


def mcp_transfer_query(file, sid, stamp, now, done):
    table, key = file["table"], file["key"]
    if (table, key) not in (("mcp_uploads", "attachment_id"), ("mcp_media_uploads", "chat_media_id")):
        raise ValueError("MCP upload")
    if done is None:
        return (f"SELECT artifact_id, path FROM {table} WHERE {key} = ? AND server_id = ? AND stamp = ?"
                " AND created > ?", (file["id"], sid, stamp, now))
    return (f"INSERT OR REPLACE INTO {table}({key}, server_id, artifact_id, path, stamp, created) VALUES (?, ?, ?, ?, ?, ?)",
            (file["id"], sid, done["id"], done["path"], stamp, now))


def mcp_transfer_files(files, trusted, protected, uid, is_protected):
    return [f for f in files if trusted or not (protected or is_protected(uid, f["media_id"]))]


def mcp_transfer_tools(uid, sid, tools, off, allowed, blocked):
    return all(allowed(uid, sid, tool["name"]) and tool["name"] not in off.get(sid, ())
               and blocked(tool) is None for tool in tools)


def mcp_attachment_consent(consent, sid, stamp, allow, refused):
    consent[str(sid)] = stamp if allow else refused + stamp
    return json_encode(consent, sort_keys=True)


def mcp_segment_speakers(data):
    raw = data.get("segments") if isinstance(data, dict) else None
    return isinstance(raw, list) and any(isinstance(s, dict) and isinstance(s.get("speaker"), str) for s in raw)


def mcp_present_files(text, files, downloads, section, issue):
    for aid, mime, plain, info in downloads:
        token = issue(aid, mime, plain)
        files.append({**info, "url": f"/api/mcp-tools/{section}/files/{token}"})
    return {"text": text, "files": files}
