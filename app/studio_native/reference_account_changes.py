"""Расчёт последствий замены компьютера, отзыв доступов и планы очистки истории."""
import json


def agent_replacement_query(aid, now):
    return ("SELECT (SELECT coalesce(sum(json_array_length(tabs)),0) FROM code_tabs WHERE agent_id=?1 AND json_valid(tabs)) "
            "+ (SELECT coalesce(sum(json_array_length(tabs)),0) FROM code_member_tabs WHERE agent_id=?1 AND json_valid(tabs)) AS tabs, "
            "(SELECT count(*) FROM code_chats WHERE agent_id=?1) AS marks, "
            "(SELECT count(*) FROM project_members WHERE agent_id=?1 AND (expires IS NULL OR expires>?2)) AS members, "
            "(SELECT count(*) FROM mirror_copies WHERE agent=?1) AS mirrors, "
            "(SELECT count(*) FROM chat_shares WHERE agent_id=?1 AND (expires IS NULL OR expires>?2)) AS shares", (aid, now))


def agent_replacement_writes(aid, new):
    updates = [(f"UPDATE code_place SET {col} = ? WHERE {col} = ?", (aid, new["id"]))
               for col in ("panel_id", "agent_id")]
    updates.append(("DELETE FROM agents WHERE id = ?", (new["id"],)))
    updates.append(("UPDATE agents SET key_hash = ?, has_pin = ?, projects_root = ?, cc_version = ?, "
            "last_seen = ?, platform = COALESCE(?, platform) WHERE id = ?",
                    (new["key_hash"], new["has_pin"], new["projects_root"], new["cc_version"],
                     new["last_seen"], new["platform"], aid)))
    updates.append(("UPDATE mirror_pairs SET state_a = NULL, state_b = NULL, synced = NULL "
            "WHERE a IN (SELECT id FROM mirror_copies WHERE agent = ?) OR b IN (SELECT id FROM mirror_copies WHERE agent = ?)", (aid, aid)))
    updates.append(("UPDATE mirror_copies SET auto = 0, held = NULL, file_revisions = NULL WHERE agent = ?", (aid,)))
    return updates


def agent_key_write(uid, device, next_hash):
    return ("UPDATE agents SET key_hash = ? WHERE id = ? AND key_hash = ? AND user_id = ? "
            "AND EXISTS (SELECT 1 FROM users WHERE id = ? AND NOT disabled) "
            "AND NOT EXISTS (SELECT 1 FROM agents WHERE key_hash = ?) RETURNING id", (next_hash, device["id"], device["key_hash"], uid, uid, next_hash))


def cli_device_owners(rows, links, studio, allowed):
    if not studio:
        return set()
    owners = {r["user_id"] for r in rows if (link := links.get(r["id"])) is not None
              and link.hello.get("studio") is True}
    return {owner for owner in owners if allowed(owner)}


def agent_installer(header, now, lifetime, decrypt):
    scheme, _, token = header.partition(" ")
    if scheme.lower() != "bearer" or not token or len(token) > 512:
        raise ValueError
    purpose, digest, issued = json.loads(decrypt(token.encode()))
    if purpose != "linux-install" or not 0 <= now - issued < lifetime:
        raise ValueError
    return digest


def account_history_counts(uid, jobs):
    return ("SELECT (SELECT count(*) FROM chat_projects WHERE inbox=0 AND user_id=?1) AS projects, "
            "(SELECT count(*) FROM chat_project_members m JOIN chat_projects p ON p.id=m.project_id WHERE p.user_id=?1) AS access, "
            "(SELECT count(*) FROM media WHERE user_id=?1) AS files, "
            "(SELECT count(*) FROM chat_project_files f JOIN chat_projects p ON p.id=f.project_id WHERE p.user_id=?1 "
            "AND p.user_id!=f.user_id AND f.media_id IS NOT NULL AND p.inbox=0) AS moved, ?2 AS jobs, "
            "(SELECT count(*) FROM agents WHERE user_id=?1) AS agents, "
            "(SELECT count(*) FROM cleaner_deletions WHERE user_id=?1) AS external", (uid, jobs))


def account_export_selection(sections, selection):
    if selection is not None:
        return tuple(section for section in sections if section in selection.split(","))


def emergency_deletions(uid):
    return [(f"DELETE FROM {table} WHERE user_id = ?", (uid,))
            for table in ("chat_shares", "file_links", "project_links", "push_subs", "ntfy_devices", "ntfy_settings",
                          "email_tokens", "studio_cli_turns")]


def revoked_notices(projects, shares, files):
    events = []
    if projects:
        events.append(("project_member_remove", None))
    if shares:
        events.append(("share_revoke", "all"))
    if files:
        events.append(("file_link_revoke", "all"))
    return events


def history_deletions(uid):
    before = [(f"DELETE FROM {table} WHERE user_id = ?", (uid,)) for table in ("attachments", "chats", "chat_daily_usage")]
    before.append(("DELETE FROM cleaner_contexts WHERE resource = 'manual' AND user_id = ?", (uid,)))
    after = [("DELETE FROM chat_project_files WHERE user_id = ?", (uid,)),
             ("DELETE FROM project_file_trash WHERE user_id = ?", (uid,)),
             ("DELETE FROM chat_projects WHERE user_id = ? AND inbox = 0", (uid,)),
             ("UPDATE chat_projects SET description = '', context = '' WHERE user_id = ? AND inbox = 1", (uid,))]
    for table in ("chat_shares", "images", "videos", "transcripts", "voices", "speeches", "scans", "translations", "code_chats",
                      "code_tabs", "code_member_tabs", "code_place", "media", "user_memory", "file_links",
                      "kb_documents", "knowledge_bases", "kb_completed", "project_links", "mcp_section_jobs"):
        after.append((f"DELETE FROM {table} WHERE user_id = ?", (uid,)))
    for table in ("code_attention", "chat_shares"):
        after.append((f"DELETE FROM {table} WHERE agent_id IN (SELECT id FROM agents WHERE user_id = ?)", (uid,)))
    return before, after
