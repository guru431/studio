"""Projects preserve existing chats and files and isolate context at the model boundary."""
import io
import json
import zipfile
from contextlib import closing
from urllib.parse import quote

import db
import clock
import memory
import state
from conftest import T0, add_gateway, erase_history, make_user, signin
from historical_schema import install_schema
from http_checks import on_http
from test_chat import attach, messages, new_chat, png, sse, turn
from test_chat_pending import answer, pending_of
from test_chat_web import call
from test_takeout import download, save, unzip

BASE = "/api/chat-projects"


def project(studio, name, **data):
    response = studio.c.post(BASE, json={"name": name} | data)
    assert response.status_code == 201, response.text
    return response.json()["id"]


def test_project_preview_is_read_only_and_bulk_revocation_removes_the_grant(studio):
    make_user(studio, "project-owner")
    make_user(studio, "project-reader")
    signin(studio, "project-owner")
    add_gateway(studio)
    pid = project(studio, "Preview")
    base = f"{BASE}/{pid}/members"
    cid = new_chat(studio, project_id=pid)
    state.DB.execute("UPDATE chats SET title = 'Visible' WHERE id = ?", (cid,))
    body = {"login": "project-reader", "role": "viewer"}
    preview = studio.c.post(f"{base}/preview", json=body)
    assert preview.status_code == 200 and preview.json()["dialogs"] == [{"title": "Visible", "writable": 0}]
    assert studio.c.get(base).json()["items"] == []
    assert studio.c.post(base, json=body).status_code == 201
    assert studio.c.get("/api/me/access").json()["chat_members"][0]["project"] == pid
    assert studio.c.delete("/api/me/access").json()["members"] == 1
    signin(studio, "project-reader")
    assert studio.c.get(f"{BASE}/{pid}/chats/{cid}").status_code == 404


def test_temporary_chat_project_access_expires_and_moves_members_own_dialogs(studio, monkeypatch):
    now = [T0]
    monkeypatch.setattr(clock, "NOW", lambda: now[0])
    owner = make_user(studio, "term-owner")
    member = make_user(studio, "term-member")
    signin(studio, "term-owner")
    add_gateway(studio)
    pid = project(studio, "Temporary")
    own_chat = new_chat(studio, project_id=pid)
    base = f"{BASE}/{pid}/members"
    assert studio.c.post(base, json={"login": "term-member", "role": "editor", "term": "day"}).status_code == 201
    assert studio.c.get(base).json()["items"][0]["expires"] == T0 + 86400
    signin(studio, "term-member")
    add_gateway(studio)
    assert studio.c.get(f"{BASE}/{pid}/chats/{own_chat}").status_code == 200
    assert studio.c.put(f"{BASE}/{pid}/pin", json={"pinned": True}).status_code == 200
    cid = new_chat(studio, project_id=pid)
    now[0] += 86400
    signin(studio, "term-member")
    assert studio.c.get(f"/api/chats/{cid}").status_code == 200
    assert studio.c.get(f"{BASE}/{pid}/chats/{own_chat}").status_code == 404
    assert state.DB.execute("SELECT project_id FROM chats WHERE id = ?", (cid,)).fetchone()[0] == f"inbox-{member}"
    assert state.DB.execute("SELECT project_id FROM chats WHERE user_id = ?", (owner,)).fetchone()[0] == pid
    assert not state.DB.execute("SELECT 1 FROM chat_project_pins WHERE project_id = ?", (pid,)).fetchone()


def test_preview_only_names_material_visible_to_both_people_and_editor_can_leave(studio):
    make_user(studio, "preview-owner")
    member = make_user(studio, "preview-editor")
    signin(studio, "preview-owner")
    pid = project(studio, "Shared")
    base = f"{BASE}/{pid}"
    role = {"login": "preview-editor", "role": "editor"}
    assert studio.c.delete(f"{base}/membership").status_code == 404
    assert studio.c.post(f"{base}/members", json=role).status_code == 201
    signin(studio, "preview-editor")
    add_gateway(studio)
    assert studio.c.put(f"{base}/pin", json={"pinned": True}).status_code == 200
    private = new_chat(studio, project_id=pid)
    public = new_chat(studio, project_id=pid)
    attachment = attach(studio, "hidden.png", png(), "image/png")
    studio.gw.chat_script = [["Ready"]]
    assert sse(turn(studio, private, "Hidden", attachment_ids=[attachment["id"]]))[-1][0] == "done"
    mid = state.DB.execute("SELECT media_id FROM attachments WHERE id = ?", (attachment["id"],)).fetchone()[0]
    state.DB.execute("UPDATE chats SET title = 'Private', protected_used = 1 WHERE id = ?", (private,))
    state.DB.execute("UPDATE chats SET title = 'Public' WHERE id = ?", (public,))
    state.DB.execute("INSERT INTO chat_project_files(id, project_id, user_id, name, name_key, created, media_id)"
                     " VALUES ('alias', ?, ?, 'hidden-alias.png', 'hidden-alias.png', ?, ?)", (pid, member, T0, mid))
    assert studio.c.get(f"{base}/files/content/chat-{mid}").status_code == 200
    signin(studio, "preview-owner")
    preview = studio.c.post(f"{base}/members/preview", json=role).json()
    assert preview["dialogs"] == [{"title": "Public", "writable": 1}]
    assert preview["files"] == []
    assert preview["dialog_count"] == 1 and preview["file_count"] == 0
    signin(studio, "preview-editor")
    assert studio.c.delete(f"{base}/membership").status_code == 204
    assert studio.c.get(f"{base}/files").status_code == 404
    assert studio.c.get(f"/api/chats/{private}").json()["chat"]["project_id"] == f"inbox-{member}"
    assert state.DB.execute("SELECT id FROM chat_project_files WHERE id = 'alias'").fetchone()
    assert not state.DB.execute("SELECT 1 FROM chat_project_pins WHERE project_id = ?", (pid,)).fetchone()


def test_project_permission_preview_loads_files_in_pages_with_bounded_queries(studio):
    uid = make_user(studio, "preview-owner")
    make_user(studio, "preview-reader")
    signin(studio, "preview-owner")
    pid = project(studio, "Large project")
    mid = save(uid, b"example", "text/plain", "one.txt")
    state.DB.executemany("INSERT INTO chat_project_files(id, project_id, user_id, name, name_key, created, media_id,"
                         " source_section) VALUES (?, ?, ?, ?, ?, ?, ?, 'photo')",
                         [(f"{i:04d}", pid, uid, f"{i:04d}.txt", f"{i:04d}.txt", T0, mid) for i in range(1000)])
    statements = []
    preview = f"{BASE}/{pid}/members/preview"
    body = {"login": "preview-reader", "role": "viewer"}
    state.DB.set_trace_callback(statements.append)
    try:
        first = studio.c.post(preview, json=body).json()
        second = studio.c.post(preview, json=body | {"offset": 100}).json()
    finally:
        state.DB.set_trace_callback(None)
    assert first["file_count"] == second["file_count"] == 1000
    assert len(first["files"]) == len(second["files"]) == 100
    assert first["files"][0]["path"] == "0000.txt" and second["files"][0]["path"] == "0100.txt"
    assert len(statements) < 60
    state.DB.execute("UPDATE users SET screen_lock = 1, screen_lock_sections = '[\"photo\"]' WHERE id = ?", (uid,))
    assert studio.c.post("/api/lock/now").status_code == 204
    statements.clear()
    state.DB.set_trace_callback(statements.append)
    try:
        locked = studio.c.post(preview, json=body).json()
    finally:
        state.DB.set_trace_callback(None)
    assert locked["files"] == [] and locked["file_count"] == 0
    assert len(statements) < 60


def test_history_erase_preserves_foreign_branches_after_access_was_revoked(studio):
    make_user(studio, "tree-owner")
    editor = make_user(studio, "tree-editor")
    signin(studio, "tree-owner")
    pid = project(studio, "Mixed tree")
    url = f"{BASE}/{pid}"
    files = f"{url}/files"
    top = studio.c.post(f"{files}/folders", json={"name": "Top"}).json()["id"]
    assert studio.c.post(f"{url}/members", json={"login": "tree-editor", "role": "editor"}).status_code == 201
    signin(studio, "tree-editor")
    branch = studio.c.post(f"{files}/folders", json={"name": "Branch", "parent": top}).json()["id"]
    nested = studio.c.post(f"{files}/folders", json={"name": "Nested", "parent": branch}).json()["id"]
    signin(studio, "tree-owner")
    assert studio.c.post(f"{files}/upload", headers={"x-studio-folder": top, "x-studio-name": "note.txt"},
                         content=b"original").status_code == 201
    saved = studio.c.post(f"{files}/upload", headers={"x-studio-folder": nested, "x-studio-name": "note.txt"},
                          content=b"preserved").json()["id"]
    assert studio.c.delete(f"{url}/members/{editor}").status_code == 204
    signin(studio, "tree-editor")
    assert erase_history(studio).status_code in (200, 204)
    signin(studio, "tree-owner")
    entries = studio.c.get(files, params={"parent": top}).json()["entries"]
    assert {row["name"] for row in entries} == {"note.txt", "note (2).txt"}
    assert studio.c.get(f"{files}/content/{saved}").content == b"preserved"


def test_project_photo_access_follows_current_mcp_protection(studio):
    uid = make_user(studio, "source-owner")
    make_user(studio, "source-viewer")
    signin(studio, "source-owner")
    pid = project(studio, "MCP photo")
    url = f"{BASE}/{pid}"
    files = f"{url}/files"
    sid = state.DB.execute("INSERT INTO mcp_servers(user_id, name, url, secret_enc) VALUES (?, 'M', 'https://m.test', '')",
                           (uid,)).lastrowid
    mid = save(uid, png(), "image/png", "mcp.png")
    state.DB.execute("INSERT INTO mcp_section_jobs(id, user_id, section, server_id, server, tool, model, prompt,"
                     " created, stamp, status) VALUES ('photo-job', ?, 'photo', ?, 'M', 'image_generate', 'm', '',"
                     " ?, '', 'completed')", (uid, sid, T0))
    state.DB.execute("INSERT INTO mcp_section_files VALUES ('photo-job', ?, ?)", (uid, mid))
    added = studio.c.post(f"{files}/from-section", json={"media_id": mid, "section": "photo"})
    assert added.status_code == 201, added.text
    item = added.json()["id"]
    assert studio.c.post(f"{url}/members", json={"login": "source-viewer", "role": "viewer"}).status_code == 201
    signin(studio, "source-viewer")
    assert studio.c.get(f"{files}/content/{item}").content == png()
    state.DB.execute("DELETE FROM mcp_section_jobs WHERE id = 'photo-job'")
    state.DB.execute("UPDATE mcp_servers SET protected = 1 WHERE id = ?", (sid,))
    assert studio.c.get(files).json()["entries"] == []
    assert studio.c.get(f"{files}/content/{item}").status_code == 404
    assert studio.c.get(f"{files}/preview/{item}").status_code == 404
    with zipfile.ZipFile(io.BytesIO(studio.c.get(f"{files}/zip").content)) as archive:
        assert archive.namelist() == []


def test_import_preview_applies_the_upload_names_and_limits_without_writing(studio):
    make_user(studio, "import-owner")
    signin(studio, "import-owner")
    url = f"{BASE}/{project(studio, 'Import')}/files"
    assert studio.c.post(url + "/folders", json={"name": "Docs"}).status_code == 201
    result = studio.c.post(url + "/import-preview", json={"files": [
        {"path": "docs/Readme.txt", "size": 1}, {"path": "DOCS/readme.TXT", "size": 1},
        {"path": "docs/con.txt", "size": 1}, {"path": "docs/huge.txt", "size": (1 << 30) + 1},
    ]})
    assert result.status_code == 200
    assert result.json() == {"issues": [None, "exists", "invalid", "too_large"]}
    assert len(studio.c.get(url).json()["entries"]) == 1


def test_step_84_backfills_existing_and_future_users(tmp_path):
    with closing(db.connect(tmp_path / "studio.db")) as conn:
        install_schema(conn, 83)
        conn.execute("INSERT INTO users(id, login, name, pw_hash, created) VALUES (1, 'a', 'A', 'hash', ?)", (T0,))
        conn.execute("INSERT INTO chats(id, user_id, created, updated) VALUES ('old', 1, ?, ?)", (T0, T0))
        db.migrate(conn)
        db.migrate(conn)
        conn.execute("INSERT INTO users(id, login, name, pw_hash, created) VALUES (2, 'b', 'B', 'hash', ?)", (T0,))
        conn.execute("INSERT INTO chats(id, user_id, created, updated) VALUES ('new', 2, ?, ?)", (T0, T0))
        assert [tuple(r) for r in conn.execute("SELECT id, name, inbox FROM chat_projects ORDER BY id")] == [
            ("inbox-1", "Без проекта", 1), ("inbox-2", "Без проекта", 1)]
        assert [tuple(r) for r in conn.execute("SELECT id, project_id FROM chats ORDER BY user_id")] == [
            ("old", "inbox-1"), ("new", "inbox-2")]
        assert not conn.execute("PRAGMA foreign_key_check").fetchall()


def test_inbox_name_and_project_survive_changes(studio):
    make_user(studio, "inbox-owner")
    signin(studio, "inbox-owner")
    inbox = studio.c.get(BASE).json()["items"][0]
    path = f"{BASE}/{inbox['id']}"
    response = studio.c.put(path, json={"name": "Другое имя", "description": "Черновики"})
    assert response.status_code == 200, response.text
    saved = response.json()
    assert saved["name"] == inbox["name"]
    assert saved["description"] == "Черновики"
    assert studio.c.delete(path).status_code == 405
    assert studio.c.get(BASE).json()["items"][0] == {**saved, "member_count": 0, "pinned": False}


def test_project_pins_follow_the_account_and_do_not_grant_access(studio):
    make_user(studio, "pin-owner")
    signin(studio, "pin-owner")
    pid = project(studio, "First")
    other = project(studio, "Second")
    member = make_user(studio, "pin-member")
    inbox, *_ = studio.c.get(BASE).json()["items"]
    assert studio.c.put(f"{BASE}/{inbox['id']}/pin", json={"pinned": False}).status_code == 404
    assert studio.c.post(f"{BASE}/{pid}/members", json={"login": "pin-member", "role": "viewer"}).status_code == 201
    signin(studio, "pin-member")
    assert studio.c.put(f"{BASE}/{other}/pin", json={"pinned": True}).status_code == 404
    assert studio.c.put(f"{BASE}/{pid}/pin", json={"pinned": True}).json() == {"pinned": True}
    assert studio.c.put(f"{BASE}/{pid}/pin", json={"pinned": True}).json() == {"pinned": True}
    assert studio.c.get(BASE).json()["items"][-1]["pinned"] is True
    signin(studio, "pin-owner")
    assert next(item for item in studio.c.get(BASE).json()["items"] if item["id"] == pid)["pinned"] is False
    assert studio.c.put(f"{BASE}/{pid}/pin", json={"pinned": True}).json() == {"pinned": True}
    assert studio.c.get(BASE).json()["items"][1]["id"] == pid
    assert studio.c.put(f"{BASE}/{pid}/pin", json={"pinned": False}).json() == {"pinned": False}
    assert studio.c.delete(f"{BASE}/{pid}/members/{member}").status_code == 204
    signin(studio, "pin-member")
    assert all(item["id"] != pid for item in studio.c.get(BASE).json()["items"])


def test_project_instructions_and_confirmed_memory_are_used_only_in_its_chats(studio):
    add_gateway(studio)
    owner = studio.c.get("/api/me").json()["id"]
    inbox = studio.c.get(BASE).json()["items"][0]
    assert inbox["name"] == "Без проекта" and inbox["inbox"]
    first = project(studio, "Release", context="Deploy only after acceptance")
    other = project(studio, "Research", context="Cite primary sources")
    assert studio.c.get(BASE).json()["items"][0]["id"] == inbox["id"]
    chat = new_chat(studio, project_id=first)
    assert studio.c.get("/api/chats").json()["items"][0]["project_id"] == first
    studio.gw.chat_script = [{"tool_calls": [call("memory_save", text="Use the staging queue")]}, ["Saved"]]
    shown = pending_of(sse(turn(studio, chat, "Remember this for the release")))
    assert studio.c.patch(f"/api/chats/{chat}", json={"project_id": other}).status_code == 409
    assert sse(answer(studio, chat, shown["id"], "run"))[-1][0] == "done"
    assert studio.c.get("/api/memory").json()["items"] == []
    assert studio.c.get(f"{BASE}/{first}/memory").json()["items"][0]["text"] == "Use the staging queue"
    assert b"staging" not in state.DB.execute("SELECT text_enc FROM chat_project_memory").fetchone()[0]

    second = new_chat(studio, project_id=first)
    studio.gw.chat_script = [["OK"]]
    sse(turn(studio, second, "What are our instructions?"))
    system = studio.gw.chat_requests[-1]["messages"][0]["content"]
    assert "Deploy only after acceptance" in system and "Use the staging queue" in system

    assert studio.c.patch(f"/api/chats/{second}", json={"project_id": other}).json()["project_id"] == other
    studio.gw.chat_script = [["OK"]]
    sse(turn(studio, second, "What are our instructions now?"))
    system = studio.gw.chat_requests[-1]["messages"][0]["content"]
    assert "Cite primary sources" in system and "staging queue" not in system
    assert "Deploy only after acceptance" not in system

    make_user(studio, "other-project-owner")
    foreign = state.DB.execute("SELECT id FROM chat_projects WHERE inbox = 1 AND user_id != ?", (owner,)).fetchone()[0]
    assert studio.c.patch(f"/api/chats/{second}", json={"project_id": foreign}).status_code == 404
    signin(studio, "other-project-owner")
    assert studio.c.get(f"{BASE}/{first}/memory").status_code == 404


def test_empty_project_memory_does_not_offer_deletion_or_touch_personal_memory(studio):
    add_gateway(studio)
    studio.c.patch("/api/me", json={"memory_on": True})
    personal = studio.c.post("/api/memory", json={"text": "Личная запись"}).json()
    pid = project(studio, "Пустая память")
    cid = new_chat(studio, project_id=pid)
    studio.gw.chat_script = [{"tool_calls": [call("memory_forget", id=personal["id"][:8])]}, ["Удалять нечего."]]

    assert sse(turn(studio, cid, "Забудь это"))[-1] == ("done", {"status": "done"})
    request = studio.gw.chat_requests[0]
    tools = {t["function"]["name"] for t in request["tools"]}
    assert "memory_save" in tools and "memory_forget" not in tools
    assert "нет сохранённых записей" in request["messages"][0]["content"]
    assert messages(studio, cid)[-1]["tools"] == [
        {"kind": "memory", "action": "forget", "note": memory.EMPTY}
    ]
    assert studio.gw.chat_requests[-1]["messages"][-1]["content"].startswith(memory.EMPTY)
    assert studio.c.get("/api/memory").json()["items"] == [personal]


def test_project_grant_roles_protect_private_data_and_revoke_access(studio):
    owner_connection = add_gateway(studio)
    owner = studio.c.get("/api/me").json()["id"]
    member = make_user(studio, "project-member")
    state.DB.execute("UPDATE users SET email = ? WHERE id = ?", ("member@example.test", member))
    pid = project(studio, "Release", context="Private project instructions")
    base = f"{BASE}/{pid}"
    assert studio.c.post(f"{base}/memory", json={"text": "Private memory"}).status_code == 201
    chat_id = new_chat(studio, project_id=pid)
    private = new_chat(studio)
    assert studio.c.patch(f"/api/chats/{chat_id}", json={"title": "Release chat"}).status_code == 200
    studio.gw.chat_script = [["Visible answer"]]
    assert sse(turn(studio, chat_id, "Visible question"))[-1][0] == "done"
    file_row = studio.c.post(f"{base}/files/upload", headers={"x-studio-name": "readme.txt"}, content=b"notes").json()
    file_id = file_row["id"]
    assert studio.c.get(f"{base}/files/content/{file_id}").content == b"notes"
    assert studio.c.post(f"{BASE}/inbox-{owner}/members", json={"login": "project-member", "role": "viewer"}).status_code == 404
    assert studio.c.post(f"{base}/members", json={"login": "member@example.test", "role": "viewer"}).status_code == 201
    assert studio.c.get(f"{base}/members").json()["items"] == [
        {"id": member, "login": "project-member", "disabled": 0, "role": "viewer", "expires": None}]

    signin(studio, "project-member")
    member_connection = add_gateway(studio)
    shared = next(item for item in studio.c.get(BASE).json()["items"] if item["id"] == pid)
    assert shared["role"] == "viewer" and "context" not in shared and "memory_on" not in shared
    assert studio.c.get(f"{base}/memory").status_code == 404
    assert studio.c.get(f"{base}/members").status_code == 404
    assert studio.c.put(base, json={"name": "No"}).status_code == 404
    assert studio.c.get("/api/chats").json()["items"] == [
        {"id": chat_id, "title": "Release chat", "updated": T0, "project_id": pid, "readonly": True, "last_message_at": T0}]
    assert studio.c.get(f"/api/chats/{chat_id}").status_code == 404
    assert studio.c.get(f"{base}/chats/{private}").status_code == 404
    assert studio.c.get(f"{base}/chats/{chat_id}").json() == {"title": "Release chat", "messages": [
        {"role": "user", "content": "Visible question"}, {"role": "assistant", "content": "Visible answer"}]}
    for extra in ("", "Visible question"):
        state.DB.execute("UPDATE messages SET skill=?, content=? WHERE chat_id=? AND role='user'",
                         (json.dumps({"name": "Private skill", "chars": 6}), "SECRET" + ("\n\n" + extra if extra else ""), chat_id))
        shared_message = studio.c.get(f"{base}/chats/{chat_id}").json()["messages"][0]
        assert shared_message == {"role": "user", "content": extra, "skill": "Private skill"}
    entry = studio.c.get(f"{base}/files").json()["entries"][0]
    downloaded = studio.c.get(entry["download"])
    assert downloaded.content == b"notes" and downloaded.headers["cache-control"] == "no-store"
    assert studio.c.get(entry["preview"]["url"]).status_code == 200
    assert studio.c.delete(f"{base}/files/{file_id}").status_code == 403
    assert studio.c.post(f"{base}/files/delete-selection", json={"ids": [file_id]}).status_code == 403
    assert studio.c.post(f"{base}/files/folders", json={"name": "No"}).status_code == 403
    assert studio.c.post("/api/chats", json={"project_id": pid}).status_code == 403

    signin(studio, "owner")
    assert studio.c.patch(f"{base}/members/{member}", json={"role": "editor"}).status_code == 204
    journal = state.DB.execute("SELECT kind FROM security_events WHERE user_id = ? AND kind LIKE 'project_member_%'"
                               " ORDER BY id", (owner,)).fetchall()
    assert [row["kind"] for row in journal] == ["project_member_add", "project_member_change"]
    signin(studio, "project-member")
    editor_chat = studio.c.post("/api/chats", json={"project_id": pid, "connection_id": member_connection})
    assert editor_chat.status_code == 201, editor_chat.text
    assert editor_chat.json()["connection_id"] == member_connection != owner_connection
    own_chat = editor_chat.json()["id"]
    studio.gw.chat_script = [["Editor answer"]]
    assert sse(turn(studio, own_chat, "Editor question"))[-1][0] == "done"
    assert "Private" not in studio.gw.chat_requests[-1]["messages"][0]["content"]
    assert studio.c.patch(f"/api/chats/{chat_id}", json={"title": "No"}).status_code == 404
    assert studio.c.delete(f"{base}/files/{file_id}").status_code == 204
    contribution = studio.c.post(f"{base}/files/upload", headers={"x-studio-name": "editor.txt"}, content=b"edited").json()
    trashed_chat = new_chat(studio, project_id=pid)
    assert studio.c.delete(f"/api/chats/{trashed_chat}").status_code == 204

    signin(studio, "owner")
    assert studio.c.get(f"{base}/chats/{own_chat}").json()["messages"][-1]["content"] == "Editor answer"
    assert studio.c.patch(f"{base}/members/{member}", json={"role": "viewer"}).status_code == 204
    signin(studio, "project-member")
    assert studio.c.patch(f"/api/chats/{own_chat}", json={"title": "No"}).status_code == 403
    assert studio.c.post(f"/api/trash/chats/{trashed_chat}/restore").status_code == 403
    signin(studio, "owner")
    assert studio.c.delete(f"{base}/members/{member}").status_code == 204
    assert studio.c.get(f"{base}/files/content/{contribution['id']}").content == b"edited"
    signin(studio, "project-member")
    assert pid not in {item["id"] for item in studio.c.get(BASE).json()["items"]}
    assert studio.c.get(f"{base}/chats/{chat_id}").status_code == 404
    assert studio.c.get(f"{base}/files/content/{contribution['id']}").status_code == 404
    assert studio.c.get(f"/api/chats/{own_chat}").json()["chat"]["project_id"] == f"inbox-{member}"


def test_demoted_author_can_explicitly_end_a_pause_and_reclaim_their_chat(studio):
    add_gateway(studio)
    member = make_user(studio, "author")
    pid = project(studio, "Shared")
    members = f"{BASE}/{pid}/members"
    assert studio.c.post(members, json={"login": "author", "role": "editor"}).status_code == 201
    signin(studio, "author")
    add_gateway(studio)
    cid = new_chat(studio, project_id=pid)
    studio.gw.chat_script = [{"tool_calls": [call("ask_user", question="Choose", options=["A", "B"])]}]
    pending = pending_of(sse(turn(studio, cid, "Question")))
    signin(studio, "owner")
    assert studio.c.patch(f"{members}/{member}", json={"role": "viewer"}).status_code == 204
    signin(studio, "author")
    item = next(i for i in studio.c.get("/api/chats").json()["items"] if i["id"] == cid)
    assert item["readonly"] and item["can_reclaim"]
    url = f"/api/chats/{cid}"
    assert studio.c.patch(url, json={"project_id": None}).json()["detail"]["can_cancel_pending"]
    moved = studio.c.patch(url + "?cancel_pending=true", json={"project_id": None})
    assert moved.json()["project_id"] == f"inbox-{member}"
    assert state.DB.execute("SELECT outcome FROM chat_pending WHERE id=?", (pending["id"],)).fetchone()[0] == "superseded"
    assert len(studio.gw.chat_requests) == 1


def test_member_file_expires_in_shared_project(studio):
    add_gateway(studio)
    author = make_user(studio, "file-author")
    pid = project(studio, "Expiry")
    url = f"{BASE}/{pid}"
    assert studio.c.post(url + "/members", json={"login": "file-author", "role": "editor"}).status_code == 201
    signin(studio, "file-author")
    item = studio.c.post(url + "/files/upload", content=b"test", headers={"x-studio-name": "note.txt"}).json()["id"]
    assert studio.c.post(f"{url}/files/{item}/retention", json={"days": 1}).status_code == 404
    # Менять срок может только владелец проекта. Восстанавливаем запись с уже заданным сроком.
    state.DB.execute("UPDATE chat_project_files SET expires_at=?, ttl_days=1 WHERE id=?", (clock.NOW()+86400, item))
    studio.clock[0] += 86401
    signin(studio, "file-author")
    archived, = studio.c.get(url + "/files/trash").json()["items"]
    assert archived["name"] == "note.txt"
    assert not state.DB.execute("SELECT id FROM chat_project_files WHERE id=?", (item,)).fetchone()
    assert state.DB.execute("SELECT user_id FROM project_file_trash WHERE project_id=?", (pid,)).fetchone()[0] == author


def test_shared_project_hides_protected_chat_and_its_file_aliases(studio):
    add_gateway(studio)
    make_user(studio, "project-viewer")
    pid = project(studio, "Release")
    base = f"{BASE}/{pid}"
    files = f"{base}/files"
    chat_id = new_chat(studio, project_id=pid)
    attachment = attach(studio, "protected.png", png(), "image/png")
    studio.gw.chat_script = [["Hidden"]]
    assert sse(turn(studio, chat_id, "Hidden", attachment_ids=[attachment["id"]]))[-1][0] == "done"
    media_id, author = state.DB.execute("SELECT media_id, user_id FROM attachments WHERE id = ?",
                                        (attachment["id"],)).fetchone()
    state.DB.execute("UPDATE chats SET protected_used = 1 WHERE id = ?", (chat_id,))
    folder = studio.c.post(f"{files}/folders", json={"name": "Docs"}).json()["id"]
    state.DB.execute("INSERT INTO chat_project_files(id, project_id, user_id, parent_id, name, name_key, created, media_id)"
                     " VALUES ('alias', ?, ?, ?, 'alias.png', 'alias.png', ?, ?)", (pid, author, folder, T0, media_id))
    for query in ({"parent": folder, "check": True}, {"parent": folder}, {"item": folder}):
        response = studio.c.get(f"{files}/zip", params=query)
        assert response.status_code == 409 and response.json()["detail"]["code"] == "protected", response.text
    _, payload = download(studio, ["chat"])
    with unzip(payload) as export:
        names = {entry["name"] for entry in json.loads(export.read(f"projects/{pid}.json"))["files"]}
        assert names == {"Docs"}
        assert all(media_id not in name for name in export.namelist())
    assert studio.c.post(f"{base}/members", json={"login": "project-viewer", "role": "viewer"}).status_code == 201
    signin(studio, "project-viewer")
    assert studio.c.get("/api/chats").json()["items"] == []
    assert studio.c.get(f"{base}/chats/{chat_id}").status_code == 404
    visible = studio.c.get(files).json()["entries"]
    assert [(item["id"], item["files"], item["folders"], item["size"]) for item in visible] == [(folder, 0, 0, 0)]
    assert studio.c.get(files, params={"parent": folder}).json()["entries"] == []
    assert studio.c.get(f"{files}?parent=chats").json()["entries"] == []
    assert studio.c.get(f"{files}/content/chat-{media_id}").status_code == 404
    assert studio.c.get(f"{files}/content/alias").status_code == 404
    with zipfile.ZipFile(io.BytesIO(studio.c.get(f"{files}/zip").content)) as archive:
        assert archive.namelist() == ["Docs/"]


def test_project_files_follow_chats_and_zip_nested_storage(studio):
    add_gateway(studio)
    uid = studio.c.get("/api/me").json()["id"]
    inbox = studio.c.get(BASE).json()["items"][0]["id"]
    target = project(studio, "Delivery")
    files = f"{BASE}/{target}/files"
    chat = new_chat(studio)
    image = attach(studio, "old.png", png(), "image/png")
    studio.gw.chat_script = [["OK"]]
    sse(turn(studio, chat, attachment_ids=[image["id"]]))
    old_chat_files = f"{BASE}/{inbox}/files?parent=chats"
    assert [entry["name"] for entry in studio.c.get(old_chat_files).json()["entries"]] == ["old.png"]
    assert studio.c.patch(f"/api/chats/{chat}", json={"project_id": target}).status_code == 200
    assert studio.c.get(old_chat_files).json()["entries"] == []

    photo = save(uid, png(), "image/png", "photo.png")
    state.DB.execute("INSERT INTO images(id, user_id, kind, model, prompt, size, seed, media_id, state, detail, created)"
                     " VALUES (?, ?, 'generation', 'flux', 'Sample', '64x48', 1, ?, 'done', '', ?)", (photo, uid, photo, T0))
    output = studio.c.post("/api/my-files/0/list?section=photo", json={"path": ""}).json()["entries"]
    assert [entry["id"] for entry in output] == [photo]
    assert studio.c.post(f"{files}/from-section", json={"media_id": photo, "section": "photo"}).status_code == 201

    folder = studio.c.post(f"{files}/folders", json={"name": "Docs"}).json()["id"]
    child = studio.c.post(f"{files}/folders", json={"name": "Reports", "parent": folder}).json()["id"]
    headers = {"x-studio-folder": child, "x-studio-name": quote("отчёт.txt")}
    assert studio.c.post(f"{files}/upload", headers=headers, content=b"Report").status_code == 201
    assert studio.c.post(f"{files}/upload", headers=headers, content=b"Duplicate").status_code == 409
    assert studio.c.post(f"{files}/folders", json={"name": "..", "parent": child}).status_code == 422
    assert studio.c.delete(f"{files}/{folder}").status_code == 409
    with zipfile.ZipFile(io.BytesIO(studio.c.get(f"{files}/zip").content)) as archive:
        assert archive.testzip() is None
        assert archive.getinfo("Docs/Reports/").is_dir()
        assert archive.read("Docs/Reports/отчёт.txt") == b"Report"
        assert archive.read("photo.png") == png()
        assert archive.read("Файлы диалогов/old.png") == png()

    linked = next(entry for entry in studio.c.get(files).json()["entries"] if entry.get("name") == "photo.png")
    assert studio.c.post(f"{files}/delete-selection", json={"ids": [linked['id']]}).status_code == 204
    assert studio.c.get(f"/api/media/{photo}").status_code == 200
    state.DB.execute("UPDATE chats SET protected_used = 1 WHERE id = ?", (chat,))
    assert studio.c.get(f"{files}/zip").status_code == 409
    assert erase_history(studio).status_code in (200, 204)
    assert [item["id"] for item in studio.c.get(BASE).json()["items"]] == [inbox]


def test_project_folder_import_reuses_only_folders_and_bulk_actions_keep_the_tree(studio):
    add_gateway(studio)
    files = f"{BASE}/{project(studio, 'Import')}/files"
    other = f"{BASE}/{project(studio, 'Other')}/files"
    root = studio.c.post(f"{files}/folders", json={"name": "Import"}).json()["id"]
    reused = studio.c.post(f"{files}/folders", json={"name": "Import", "reuse": True})
    assert reused.status_code == 201 and reused.json()["id"] == root
    assert studio.c.post(f"{files}/folders", json={"name": "Import"}).status_code == 409
    child = studio.c.post(f"{files}/folders", json={"name": "Sub", "parent": root}).json()["id"]
    nested = {"x-studio-folder": child, "x-studio-name": "same.txt"}
    assert studio.c.post(f"{files}/upload", headers=nested, content=b"Nested").status_code == 201
    sibling = studio.c.post(f"{files}/upload", headers={"x-studio-name": "same.txt"}, content=b"Root").json()["id"]
    foreign = studio.c.post(f"{other}/folders", json={"name": "Foreign"}).json()["id"]
    assert studio.c.post(f"{files}/folders", json={"name": "same.txt", "reuse": True}).status_code == 409
    root_entry = next(entry for entry in studio.c.get(files).json()["entries"] if entry["id"] == root)
    assert (root_entry["size"], root_entry["files"], root_entry["folders"]) == (len(b"Nested"), 1, 1)
    child_entry = studio.c.get(files, params={"parent": root}).json()["entries"][0]
    assert (child_entry["size"], child_entry["files"], child_entry["folders"]) == (len(b"Nested"), 1, 0)

    response = studio.c.get(f"{files}/zip", params={"item": [root, sibling]})
    with zipfile.ZipFile(io.BytesIO(response.content)) as archive:
        assert archive.namelist() == ["Import/", "Import/Sub/", "Import/Sub/same.txt", "same.txt"]
        assert archive.read("Import/Sub/same.txt") == b"Nested" and archive.read("same.txt") == b"Root"
    selected = {"item": [root, sibling]}
    assert studio.c.get(f"{files}/zip", params={**selected, "check": True}).status_code == 200
    rel = state.DB.execute("SELECT rel_path FROM media WHERE id = (SELECT media_id FROM chat_project_files WHERE id = ?)",
                           (sibling,)).fetchone()[0]
    source = state.CFG.media_dir / rel
    source.unlink()
    assert studio.c.get(f"{files}/zip", params=selected).status_code == 409
    assert studio.c.get(f"{files}/zip", params={**selected, "check": True}).status_code == 409
    source.write_bytes(b"Root")
    assert studio.c.get(f"{files}/zip", params={"item": [root, foreign]}).status_code == 404
    assert studio.c.post(f"{files}/delete-selection", json={"ids": [root, foreign]}).status_code == 404
    assert len(studio.c.get(files).json()["entries"]) == 2

    content = studio.c.get(files, params={"parent": child}).json()["entries"][0]["download"]
    assert studio.c.post(f"{files}/delete-selection", json={"ids": [root, sibling]}).status_code == 204
    assert studio.c.get(files).json()["entries"] == []
    assert studio.c.get(content).status_code == 404
    import chat_project_files
    entries = studio.c.get(files + "/trash").json()["items"]
    root = next(entry["id"] for entry in entries if entry["name"] == "Import")
    sibling = next(entry["id"] for entry in entries if entry["name"] == "same.txt")
    assert {e["name"]: e["files"] for e in entries} == {"Import": 1, "same.txt": 1}
    assert studio.c.post(f"{other}/trash/{root}/restore").status_code == 404
    assert studio.c.post(files + "/folders", json={"name": "Import"}).status_code == 201
    restore = studio.c.post(f"{files}/trash/{root}/restore")
    assert restore.status_code == 200 and restore.json()["name"] == "Import (2)"
    assert restore.json()["id"] != root and studio.c.get(content).status_code == 404
    with zipfile.ZipFile(io.BytesIO(studio.c.get(files + "/zip").content)) as archive:
        assert archive.read("Import (2)/Sub/same.txt") == b"Nested"
    studio.clock[0] += 15 * 86400
    assert studio.c.get(files + "/trash").json()["items"] == []
    assert chat_project_files.purge_expired(studio.clock[0] - 14 * 86400) == 1
    assert studio.c.post(f"{files}/trash/{sibling}/restore").status_code == 404


def test_project_content_index_follows_grants_and_deletes_excerpts(studio):
    import chat_project_files

    make_user(studio, "index-owner")
    make_user(studio, "index-reader")
    signin(studio, "index-owner")
    pid = project(studio, "Indexed files")
    base = f"{BASE}/{pid}"
    files = base + "/files"
    c = studio.c
    upload = c.post(files + "/upload", headers={"x-studio-name": "memo.txt"}, content=b"Review the heliotrope section.")
    assert upload.status_code == 201, upload.text
    file_id = upload.json()["id"]
    query = {"query": "heliotrope"}
    assert c.post(files + "/search", json=query).json()["items"] == []
    assert c.put(files + "/index", json={"enabled": True}).json() == {"enabled": True}

    async def finish(_client):
        await chat_project_files.INDEXER

    on_http(studio, finish)
    assert c.post(base + "/members", json={"login": "index-reader", "role": "viewer"}).status_code == 201
    signin(studio, "index-reader")
    assert c.put(files + "/index", json={"enabled": False}).status_code == 404
    assert c.post(files + "/search", json=query).json() == {
        "items": [{"path": file_id, "label": "memo.txt", "text": "Review the heliotrope section."}],
        "more": False, "complete": True,
    }
    signin(studio, "index-owner")
    assert c.post(files + "/delete-selection", json={"ids": [file_id]}).status_code == 204
    assert state.DB.execute("SELECT count(*) FROM project_file_fts").fetchone()[0] == 0
    assert c.post(files + "/search", json=query).json()["items"] == []


def test_project_index_retries_when_document_slots_are_full(studio, monkeypatch):
    import chat_project_files
    import documents
    add_gateway(studio)
    files = f"{BASE}/{project(studio, 'Retry')}/files"
    assert studio.c.post(files + "/upload", headers={"x-studio-name": "memo.txt"}, content=b"sample").status_code == 201
    calls = []
    def extract(name, data):
        calls.append(name)
        if len(calls) == 1:
            raise documents.DocumentError("busy", 429)
        return "sample"
    monkeypatch.setattr(documents, "extract", extract)
    assert studio.c.put(files + "/index", json={"enabled": True}).status_code == 200
    async def finish(_client):
        await chat_project_files.INDEXER
    on_http(studio, finish)
    assert calls == ["memo.txt", "memo.txt"]
    assert not state.DB.execute("SELECT 1 FROM project_index_failures").fetchone()
    assert studio.c.post(files + "/search", json={"query": "sample"}).json()["items"][0]["label"] == "memo.txt"


def test_project_dates_preserve_source_mtime_and_track_folder_changes(studio):
    add_gateway(studio)
    files = f"{BASE}/{project(studio, 'Dates')}/files"
    folder = studio.c.post(f"{files}/folders", json={"name": "Docs"}).json()["id"]

    def dates(parent=None):
        params = {"parent": parent} if parent else {}
        return {entry["name"]: (entry["created"], entry["mtime"])
                for entry in studio.c.get(files, params=params).json()["entries"]}

    assert dates() == {"Docs": (T0, T0)}
    studio.clock[0] += 60
    original = T0 - 3600.25
    headers = {"x-studio-folder": folder, "x-studio-name": "new.txt", "x-studio-mtime": str(round(original * 1000))}
    uploaded = studio.c.post(f"{files}/upload", headers=headers, content=b"New")
    assert uploaded.status_code == 201, uploaded.text
    assert dates(folder) == {"new.txt": (T0 + 60, original)}
    with zipfile.ZipFile(io.BytesIO(studio.c.get(f"{files}/zip", params={"parent": folder}).content)) as archive:
        from datetime import datetime
        from zoneinfo import ZoneInfo
        expected = datetime.fromtimestamp(original, ZoneInfo("Europe/Moscow"))
        assert archive.getinfo("new.txt").date_time == (*expected.timetuple()[:5], expected.second // 2 * 2)
    assert dates() == {"Docs": (T0, T0 + 60)}

    studio.clock[0] += 60
    assert studio.c.post(f"{files}/upload", headers=headers, content=b"Duplicate").status_code == 409
    assert dates() == {"Docs": (T0, T0 + 60)}
    older_client = studio.c.post(f"{files}/upload", headers={"x-studio-folder": folder, "x-studio-name": "old.txt"}, content=b"Old")
    assert older_client.status_code == 201, older_client.text
    assert dates(folder)["old.txt"] == (T0 + 120, None)

    studio.clock[0] += 60
    assert studio.c.delete(f"{files}/{uploaded.json()['id']}").status_code == 204
    assert dates() == {"Docs": (T0, T0 + 180)}
    studio.clock[0] += 60
    assert studio.c.post(f"{files}/delete-selection", json={"ids": [older_client.json()["id"]]}).status_code == 204
    assert dates() == {"Docs": (T0, T0 + 240)}


def test_step_87_preserves_upload_dates_without_inventing_source_mtime(tmp_path):
    with closing(db.connect(tmp_path / "studio.db")) as conn:
        install_schema(conn, 86)
        conn.execute("INSERT INTO users(id, login, name, pw_hash, created) VALUES (1, 'a', 'A', 'hash', ?)", (T0,))
        conn.execute("INSERT INTO chat_project_files(id, project_id, user_id, name, name_key, created)"
                     " VALUES ('docs', 'inbox-1', 1, 'Docs', 'docs', ?)", (T0,))
        db.migrate(conn)
        assert tuple(conn.execute("SELECT created, mtime FROM chat_project_files WHERE id = 'docs'").fetchone()) == (T0, None)


def test_owner_erase_returns_editor_file_and_export_has_ancestor(studio):
    make_user(studio, "share-owner")
    uid = make_user(studio, "share-editor")
    c = studio.c
    signin(studio, "share-owner")
    pid = project(studio, "Team")
    url = f"{BASE}/{pid}"
    folder = c.post(url + "/files/folders", json={"name": "Private label"}).json()["id"]
    assert c.post(url + "/members", json={"login": "share-editor", "role": "editor"}).status_code == 201
    signin(studio, "share-editor")
    headers = {"x-studio-name": "note.txt"}
    personal = f"{BASE}/inbox-{uid}/files"
    assert c.post(personal + "/upload", headers=headers, content=b"existing").status_code == 201
    entry = c.post(url + "/files/upload", headers=headers | {"x-studio-folder": folder}, content=b"shared").json()["id"]
    with unzip(download(studio)[1]) as archive:
        tree = json.loads(archive.read(f"projects/{pid}.json"))
        assert {file["id"] for file in tree["files"]} == {entry, folder}
        assert "Private label" not in str(tree)
    signin(studio, "share-owner")
    assert c.get("/api/history").json()["moved"] == 1
    assert erase_history(studio).status_code == 200
    signin(studio, "share-editor")
    assert c.get(personal + "/content/" + entry).content == b"shared"
    assert {row["name"] for row in c.get(personal).json()["entries"]} >= {"note.txt", "note (2).txt"}


def test_broken_document_is_not_a_complete_empty_index(studio):
    import chat_project_files
    add_gateway(studio)
    url = f"{BASE}/{project(studio, 'Broken')}/files"
    assert studio.c.post(url + "/upload", headers={"x-studio-name": "bad.pdf"}, content=b"%PDF-error").status_code == 201
    studio.c.put(url + "/index", json={"enabled": True})

    async def finish(_client):
        await chat_project_files.INDEXER

    on_http(studio, finish)
    result = studio.c.post(url + "/search", json={"query": "hello"}).json()
    assert not result["complete"] and result["index"]["failed"] == 1
    on_http(studio, lambda _: chat_project_files.stop_indexer())
    assert studio.c.post(url + "/search", json={"query": "other"}).json()["index"]["failed"] == 1
    assert chat_project_files.INDEXER is None
