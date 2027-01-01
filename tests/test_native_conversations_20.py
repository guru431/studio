"""Вызовы Rust на границе чатов, поиска и файлов проектов."""
import asyncio
import json
from contextlib import contextmanager
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

import chat_context
import chat_exports
import chat_info
import chat_native_tools
import chat_project_files
import chat_projects
import chat_records
import clock
from conftest import make_user
import history
import mcp_files
import my_files
import prompt_catalog
import search
import state
from studio_native import core, execute


def request(uid=12):
    return SimpleNamespace(state=SimpleNamespace(user=SimpleNamespace(id=uid), digest="test"))


def test_file_list_reuses_only_its_own_mcp_selection(monkeypatch):
    messages = []
    calls = []

    def execute_query(sql, args):
        assert args == ("chat",)
        return SimpleNamespace(fetchall=lambda: messages) if "SELECT id, tools" in sql else []

    def available(uid, row):
        calls.append((uid, row["id"]))
        return {}

    def result(uid, row, step, *, servers):
        assert uid == 12 and row["id"] == "chat"
        return {"files": [{"name": step["name"] + str(len(servers)), "mime": "text/plain"}]}

    monkeypatch.setattr(state, "DB", SimpleNamespace(execute=execute_query), raising=False)
    monkeypatch.setattr(mcp_files, "chat_result_servers", available)
    monkeypatch.setattr(mcp_files, "chat_result", result)
    row = {"id": "chat"}
    assert chat_info.file_items(12, row) == [] and not calls
    messages.append({"id": "message", "tools": '[{"name":"a"},null,{"name":"b"}]'})
    items = chat_info.file_items(12, row)
    assert [item["name"] for item in items] == ["a0", "b0"]
    assert items[-1]["url"] == "/api/chats/chat/messages/message/files/2/0"
    assert chat_info.file_items(12, row, servers={1: None})[0]["name"] == "a1"
    assert calls == [(12, "chat")]


def test_push_observes_completed_answer_and_expired_entries_are_pruned(monkeypatch):
    cache = {"old": (12, "chat", 3, "done")}
    observed = []

    def notify(uid, chat, mid, done):
        observed.append((uid, chat, mid, done, cache.copy()))

    monkeypatch.setattr(clock, "NOW", lambda: 10)
    monkeypatch.setattr(chat_context, "ANSWERED", cache)
    monkeypatch.setattr(chat_context, "ANSWERED_SEC", 7)
    monkeypatch.setattr(chat_context.push, "chat_answered", notify)
    chat_context._answered(SimpleNamespace(user_id=12, chat_id="chat", message_id="new"), "error")
    assert observed == [(12, "chat", "new", False, {"new": (12, "chat", 10, "error")})]


def test_project_search_checks_membership_even_without_search_words(monkeypatch):
    calls = []

    def reject(uid, pid):
        calls.append((uid, pid))
        raise chat_projects._gone()

    monkeypatch.setattr(chat_projects, "access", reject)
    monkeypatch.setattr(state, "DB", object(), raising=False)
    with pytest.raises(HTTPException) as exc:
        core.history_search(request(), search.SearchIn(project_id="other"))
    assert exc.value.status_code == 404 and calls == [(12, "other")]


def test_member_cannot_remove_selected_files_from_read_only_project(studio):
    owner = make_user(studio, "files-owner")
    reader = make_user(studio, "files-reader")
    pid = core.chat_project_save(request(owner), None, chat_projects.ProjectIn(name="Shared"))["id"]
    state.DB.execute("INSERT INTO chat_project_members(project_id,user_id,role,expires) VALUES (?,?,'viewer',NULL)",
                     (pid, reader))
    with pytest.raises(HTTPException) as exc:
        core.chat_project_remove_selected(request(reader), pid, ["unknown"])
    assert exc.value.status_code == 403 and exc.value.detail["code"] == "readonly"


def test_cancel_inside_personal_session_waits_for_close(monkeypatch):
    calls = []

    async def close():
        await asyncio.sleep(0)
        calls.append("closed")

    async def features(item, uid):
        assert item == "item" and uid == 12
        return SimpleNamespace(close=close), {"enabled": True}

    async def scenario():
        async with my_files._server(request(), 7) as (_, features):
            assert features["enabled"]
            raise asyncio.CancelledError("disconnect")

    monkeypatch.setattr(my_files.mcp, "row", lambda uid, sid: "item")
    monkeypatch.setattr(my_files, "_features", features)
    with pytest.raises(asyncio.CancelledError) as exc:
        asyncio.run(scenario())
    assert exc.value.args == ("disconnect",) and calls == ["closed"]


def test_upload_abort_does_not_close_file_while_storage_is_busy(monkeypatch):
    calls = []
    item = {"file": SimpleNamespace(close=lambda: calls.append("closed")), "busy": True,
            "timer": SimpleNamespace(cancel=lambda: calls.append("cancelled"))}
    monkeypatch.setattr(chat_project_files, "PARTIAL", {12: item})
    chat_project_files.stop_uploads(12)
    chat_project_files.stop_uploads(12)
    assert calls == ["cancelled"] and not chat_project_files.PARTIAL


def test_cancel_skill_input_does_not_seed_library(studio, monkeypatch):
    import skills

    uid = make_user(studio, "skill-reader")

    async def cancelled(*_):
        raise asyncio.CancelledError("aborted")

    monkeypatch.setattr(skills.forms, "read_body", cancelled)
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(execute(core.chat_skill_request(request(uid), None, "ru", False)))
    assert not state.DB.execute("SELECT 1 FROM skills WHERE user_id = ?", (uid,)).fetchone()
    assert state.DB.execute("SELECT skills_seeded FROM users WHERE id = ?", (uid,)).fetchone()[0] is None


def test_history_barrier_releases_on_cancellation_after_authorization(monkeypatch):
    trace = []

    @contextmanager
    def barrier(user_id):
        trace.append(("enter", user_id))
        try:
            yield
        finally:
            trace.append(("exit", user_id))

    async def erase(user_id, *, authorize):
        authorize()
        await asyncio.sleep(0)
        raise asyncio.CancelledError("cancelled")

    monkeypatch.setattr(history.operations, "barrier", barrier)
    monkeypatch.setattr(history, "_delete_all", erase)
    with pytest.raises(asyncio.CancelledError) as caught:
        asyncio.run(history.delete_all(23, authorize=lambda: trace.append("authorized")))
    assert caught.value.args == ("cancelled",)
    assert trace == [("enter", 23), "authorized", ("exit", 23)]


def test_direct_answer_does_not_finish_after_session_revocation(monkeypatch):
    trace = []

    def reject():
        trace.append("guard")
        raise HTTPException(423)

    monkeypatch.setattr(state, "DB", object(), raising=False)
    monkeypatch.setattr(chat_records, "_finish", lambda *args, **kw: pytest.fail("unexpected write"))
    operation = chat_records._finish_answer(8, "answer", "chat", "", "stopped", guard=reject)
    with pytest.raises(HTTPException) as caught:
        asyncio.run(operation)
    assert caught.value.status_code == 423 and trace == ["guard"]


def test_project_walk_preserves_depth_first_order_without_visiting_later_folders(monkeypatch):
    calls = []

    def children(pid, branch):
        calls.append((pid, branch))
        if branch is None:
            return [{"name": folder, "id": folder, "media_id": None} for folder in ("first", "later")]
        return [{"name": name, "media_id": name, "user_id": 13, "size": 20}
                for name in ("sealed", "hidden", "readable")]

    monkeypatch.setattr(chat_project_files, "_children", children)
    monkeypatch.setattr(chat_project_files, "_visible", lambda uid, mid: mid != "hidden")
    monkeypatch.setattr(chat_project_files, "protected_media", lambda uid, mid: mid == "sealed")
    walker = chat_native_tools.entries(13, "p")
    assert not calls
    assert next(walker)[0] == "first/readable"
    assert calls == [("p", None), ("p", "first")]


def test_chat_pdf_keeps_image_labels_without_their_addresses():
    html = chat_exports.file_pdf_html("![one & two](https://media.example/image.png)", markdown=True)
    assert "one &amp; two" in html
    assert "<img" not in html and "media.example" not in html
    chat_exports._printable(html)


def test_export_of_selected_agent_text_checks_again_after_conversion(monkeypatch):
    import claude_code

    trace = []

    async def history_request(req, aid, method, **options):
        assert method == "history" and options == {"project": "p", "chat": "c", "before": None, "limit": 1}
        trace.append("history")
        return {}

    async def convert(text, *, selection):
        assert selection and text == "<p>text</p>"
        trace.append("convert")
        return b"pdf"

    def check_owner(req, aid):
        trace.append("owner")
        if "convert" in trace:
            raise HTTPException(403)

    monkeypatch.setattr(claude_code, "own_agent", check_owner)
    monkeypatch.setattr(claude_code, "check_pid", lambda pid: None)
    monkeypatch.setattr(claude_code, "check_chat", lambda cid: None)
    monkeypatch.setattr(claude_code, "ask", history_request)
    monkeypatch.setattr(chat_exports, "render_pdf_async", convert)
    monkeypatch.setattr(chat_exports, "RUNNING", set())
    body = SimpleNamespace(selection="<p>text</p>", format="pdf", title="Agent")
    with pytest.raises(HTTPException) as caught:
        asyncio.run(chat_exports.export_agent_chat(1, "p", "c", body, request()))
    assert caught.value.status_code == 403
    assert trace == ["owner", "owner", "history", "convert", "owner"]
    assert not chat_exports.RUNNING


@pytest.mark.parametrize("audience", ["public", "selected"])
def test_file_cookie_only_reads_session_after_audience_check(monkeypatch, audience):
    events = []

    async def verified(body, req):
        events.append("verified")
        return {"id": "link", "audience": audience}, {}, {"chosen": {}}

    def digest(value):
        events.append("session")
        assert value == "session"
        return "reader"

    def seal(raw):
        expected = "reader" if audience == "selected" else None
        assert json.loads(raw) == [my_files.COOKIE, "link", 99, "chosen", expected]
        events.append("sealed")
        return b"cookie"

    req = request()
    if audience == "selected":
        req.cookies = {my_files.auth.COOKIE: "session"}
    monkeypatch.setattr(my_files, "_verified", verified)
    monkeypatch.setattr(my_files.security, "digest", digest)
    monkeypatch.setattr(my_files.security, "encrypt", seal)
    monkeypatch.setattr(clock, "NOW", lambda: 99)
    result = asyncio.run(my_files.open_link(SimpleNamespace(item="chosen"), req))
    assert result.status_code == 204 and "Path=/f/file" in result.headers["set-cookie"]
    assert events == (["verified", "session", "sealed"] if audience == "selected" else ["verified", "sealed"])


def test_prompt_catalog_only_publishes_operator_selected_templates(monkeypatch, tmp_path):
    monkeypatch.setenv("STUDIO_PROMPT_DIR", str(tmp_path))
    prompt_catalog.save("translate_text", "Target {lang}")
    prompt_catalog.save("protocol_notes", "Notes {part}")
    assert prompt_catalog.render("translate_text", lang="de") == "Target de"
    assert prompt_catalog.public() == {"tool_prompts": {"protocol_notes": "Notes {part}"}}
    with pytest.raises(ValueError):
        prompt_catalog.save("translate_text", "missing substitution")
    assert prompt_catalog.read("translate_text") == "Target {lang}"
