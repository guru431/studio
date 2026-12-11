"""Окно HTML и SVG ответа «Чата» (п. 25 спеки 2026-11-25): документ — в памяти процесса, отдаётся своей учётке по
короткоживущему адресу с политикой содержимого без сети; защищённый диалог окна не получает (решение 17)."""
import asyncio
import io
import logging
from pathlib import Path
import zipfile

import chat_exports
import chat_artifacts
import chat_preview
import office_preview
import state
from pypdf import PdfWriter
from conftest import add_connection, add_gateway, make_user, signin
from test_chat import messages, new_chat, sse, turn
from test_chat_web import call
from test_mcp_dialog import name_of, setup
from test_protected_source import code_of, flags, protect

HTML = "<h1>Привет</h1><script>document.title = 'x'</script>"


def test_office_render_restarts_once_with_the_same_confined_profile(monkeypatch):
    starts = []

    class Process:
        returncode = None

        async def wait(self):
            if len(starts) == 1:
                self.returncode = office_preview.RESTART
            else:
                self.returncode = 0
                (Path(starts[-1][1]["cwd"]) / "source.pdf").write_bytes(b"%PDF-1.7")
            return self.returncode

    async def spawn(*command, **options):
        starts.append((command, options))
        return Process()

    monkeypatch.setattr(office_preview.asyncio, "create_subprocess_exec", spawn)
    assert asyncio.run(office_preview.render(b"fixture", ".rtf", "/bin/soffice.bin")) == b"%PDF-1.7"
    first, second = starts
    assert first == second
    command, options = first
    assert "--document" in command and "/bin/soffice.bin" in command
    assert options["env"]["OSL_SOCKET_PATH"] == options["cwd"]
    assert not Path(options["cwd"]).exists()


def post(s, cid, kind="html", text=HTML):
    return s.c.post(f"/api/chats/{cid}/preview", json={"kind": kind, "text": text})


def test_preview_lives_in_memory_and_is_served_sandboxed_without_network(studio, caplog):
    caplog.set_level(logging.INFO)
    add_gateway(studio)
    cid = new_chat(studio)
    first = post(studio, cid)
    assert first.status_code == 201, first.text
    page = studio.c.get(f"/api/chats/preview/{first.json()['token']}")
    assert page.status_code == 200 and page.headers["content-type"].startswith("text/html") and page.text == HTML
    csp = page.headers["content-security-policy"]
    assert csp == chat_preview.CSP and csp.startswith("default-src 'none'") and "sandbox allow-scripts" in csp
    assert not any(w in csp for w in ("allow-same-origin", "connect-src", "http", "*", "blob:"))   # сети нет вовсе
    assert csp.count("'self'") == 1 and "frame-ancestors 'self'" in csp
    assert (page.headers["cache-control"], page.headers["referrer-policy"]) == ("no-store", "no-referrer")
    second = post(studio, cid, "svg", "<svg xmlns='http://www.w3.org/2000/svg'><circle r='5'/></svg>").json()["token"]
    assert "<circle r='5'/>" in studio.c.get(f"/api/chats/preview/{second}").text
    assert studio.c.get(f"/api/chats/preview/{first.json()['token']}").status_code == 404   # одно окно на учётку
    assert chat_preview.PREVIEW_MAX == 2 * 1024 * 1024
    big = post(studio, cid, text="я" * (chat_preview.PREVIEW_MAX // 2 + 1))          # 2 МиБ — в байтах UTF-8
    assert (big.status_code, big.json()["detail"]["code"]) == (413, "preview_size")
    lone = studio.c.post(f"/api/chats/{cid}/preview", content='{"kind": "html", "text": "\\ud800"}',
                         headers={"content-type": "application/json"})               # одиночный суррогат — не UTF-8
    assert (lone.status_code, lone.json()["detail"]["code"]) == (413, "preview_size")
    assert post(studio, cid, kind="js").status_code == 422
    assert post(studio, cid, text="я" * (chat_preview.PREVIEW_MAX // 2)).status_code == 201
    studio.clock[0] += chat_preview.TTL_SEC + 1
    assert studio.c.get(f"/api/chats/preview/{second}").status_code == 404
    token = post(studio, cid).json()["token"]
    make_user(studio, "bob")
    signin(studio, "bob")
    assert post(studio, cid).status_code == 404 and studio.c.get(f"/api/chats/preview/{token}").status_code == 404
    assert "Привет" not in caplog.text and "circle" not in caplog.text
    assert "окно HTML" in caplog.text


def test_expired_windows_of_every_account_leave_memory_on_a_new_window(studio, caplog):
    """Ревью, п. 4–5: POST окна убирает истёкшие записи всех учёток (документ до 2 МиБ не живёт до следующего обращения
    своей учётки); журнал — короткий id диалога, как в остальном «Чате»."""
    caplog.set_level(logging.INFO)
    add_gateway(studio)
    cid = new_chat(studio)
    now = studio.clock[0]
    chat_preview.VIEWS[-1] = ("old", "digest", "other", "x" * 1000, now)                # истекла ровно сейчас
    chat_preview.VIEWS[-2] = ("live", "digest", "other", "y", now + 10)
    assert post(studio, cid).status_code == 201
    assert -1 not in chat_preview.VIEWS and -2 in chat_preview.VIEWS and len(chat_preview.VIEWS) == 2
    said = "\n".join(r.getMessage() for r in caplog.records if r.name == "studio")    # без адресов клиента тестов
    assert f"чат {cid[:8]}: окно HTML" in said and cid not in said


def test_preview_closes_with_the_dialog(studio):
    add_gateway(studio)
    cid = new_chat(studio)
    token = post(studio, cid).json()["token"]
    assert studio.c.delete(f"/api/chats/{cid}").status_code in (200, 204)          # в корзину
    got = studio.c.get(f"/api/chats/preview/{token}")
    assert (got.status_code, got.json()["detail"]["code"]) == (404, "gone")
    assert code_of(post(studio, cid), 404) == "gone"


def test_protected_dialog_has_no_preview(studio):                                    # Review Focus 3
    sid, calls, _ = setup(studio)
    protect(studio, sid)
    cid = new_chat(studio)
    token = post(studio, cid).json()["token"]                                        # выдано до срабатывания
    studio.gw.chat_script = [{"tool_calls": [call(name_of(sid), q="1")]}, ["Готово"]]
    sse(turn(studio, cid, "Use tool"))
    assert flags(cid)[0] == 1
    assert code_of(post(studio, cid)) == "protected"
    assert studio.c.get(f"/api/chats/preview/{token}").status_code == 404           # и выданное закрыто


def test_html_is_saved_once_as_a_project_file_and_previewed_from_the_attachment(studio, monkeypatch):
    pdf_calls = []
    monkeypatch.setattr(chat_exports, "render_pdf", lambda source: pdf_calls.append(source) or b"%PDF-1.4\n")
    add_gateway(studio)
    project = studio.c.post("/api/chat-projects", json={"name": "Визуализация"}).json()["id"]
    cid = new_chat(studio, project_id=project)
    html = f"<!doctype html><html><body>{HTML}</body></html>\n"
    response = f"```html\n{html}```\n\nФайл `visual.html`."
    studio.gw.chat_script = [{"tool_calls": [call("create_document", filename="Визуализация (visual.html)",
                                                  formats=["docx", "pdf"], markdown=response)]}, [response]]
    assert sse(turn(studio, cid, "Сохрани visual.html"))[-1][0] == "done"
    answer = messages(studio, cid)[-1]
    assert [a["name"] for a in answer["attachments"]] == ["visual.html"]
    assert pdf_calls == []
    base = f"/api/chat-projects/{project}/files"
    (folder,) = studio.c.get(base).json()["entries"]
    (file,) = studio.c.get(base, params={"parent": folder["id"]}).json()["entries"]
    assert file["name"] == "visual.html" and file["preview"]["kind"] == "html"
    assert studio.c.get(file["preview"]["url"]).text == html
    archive = studio.c.get(f"{base}/zip")
    with zipfile.ZipFile(io.BytesIO(archive.content)) as files:
        outputs = [name for name in files.namelist() if not name.endswith("/")]
        assert outputs == ["Результаты чата/visual.html"]
        assert files.read(outputs[0]).decode() == html
    attachment = answer["attachments"][0]
    url = f"/api/chats/{cid}/attachments/{attachment['id']}/preview"
    page = studio.c.get(url)
    assert page.status_code == 200, page.text
    assert page.text == html and page.headers["content-security-policy"] == chat_preview.CSP
    assert studio.c.get(f"/api/media/{attachment['media_id']}").headers["content-type"].startswith("text/plain")
    state.DB.execute("UPDATE chats SET protected_used = 1 WHERE id = ?", (cid,))
    assert code_of(studio.c.get(url)) == "protected"
    assert code_of(studio.c.get(file["preview"]["url"])) == "protected"
    make_user(studio, "artifact-visitor")
    signin(studio, "artifact-visitor")
    assert studio.c.get(url).status_code == 404


def test_direct_answer_saves_complete_named_files_and_retries_idempotently(studio):
    direct = add_connection(studio)
    cid = new_chat(studio, connection_id=direct)
    result = turn(studio, cid, "Сделай файлы").json()
    path = f"/api/chats/{cid}/messages/{result['assistant_message_id']}"
    content = ("```csv data.csv\nkey,value\nfish,2\n```\n\n"
               "```text ../outside.txt\nignore\n```\n\n"
               "```python\nprint('example')\n```\n\n"
               "```text unfinished.txt\nnot complete")
    body = {"content": content, "status": "done"}
    assert studio.c.put(path, json=body).status_code == 200
    assert studio.c.put(path, json=body).status_code == 200
    (item,) = messages(studio, cid)[-1]["attachments"]
    assert (item["name"], item["preview_kind"]) == ("data.csv", "text")
    shown = studio.c.get(f"/api/chats/{cid}/attachments/{item['id']}/preview")
    assert shown.json()["text"].strip() == "key,value\nfish,2"


def test_project_saves_explicit_file_attributes_and_requested_bare_filenames(studio):
    add_gateway(studio)
    cid = new_chat(studio)
    studio.gw.chat_reply = ['```studio file="audit.jsonl"\n{"revision":2}\n```\n'
                            '```plan.tsv\nitem\tunits\n```\n'
                            '### **notes.md**\n\n```markdown\nUpdated\n```\n'
                            '```node.js\nexample\n```\n'
                            '```plan.tsv.old\nwrong extension\n```']
    assert sse(turn(studio, cid, "Сдай plan.tsv, notes.md и audit.jsonl."))[-1][0] == "done"
    saved = {item["name"]: item for item in messages(studio, cid)[-1]["attachments"]}
    assert set(saved) == {"plan.tsv", "audit.jsonl", "notes.md"}
    for name, body in (("plan.tsv", "item\tunits"), ("audit.jsonl", '{"revision":2}')):
        got = studio.c.get(f"/api/chats/{cid}/attachments/{saved[name]['id']}/preview")
        assert got.json()["text"].strip() == body


def test_repeated_first_line_filename_convention_preserves_explicit_file_content():
    first = "```tsv\nplan.tsv\nsku\tprice\n```"
    second = "```jsonl\naudit.jsonl\n{}\n```"
    requested = "Сдай plan.tsv и audit.jsonl."
    assert chat_artifacts.collect(first, requested) == []
    assert chat_artifacts.collect(first + "\n" + second, "Сдай только plan.tsv.") == []
    assert [(n, b) for n, _, b in chat_artifacts.collect(first + "\n" + second, requested)] == [
        ("plan.tsv", b"sku\tprice\n"), ("audit.jsonl", b"{}\n")]
    explicit = "```tsv plan.tsv\nplan.tsv\noriginal\n```"
    assert chat_artifacts.collect(explicit + "\n" + first + "\n" + second, requested)[0][2] == b"plan.tsv\noriginal\n"


def test_downloads_requested_markdown_named_inside_a_mixed_file_delivery(studio):
    add_gateway(studio)
    cid = new_chat(studio)
    studio.gw.chat_reply = ["```csv result.csv\nsite,qty\nS,18\n```\n"
                            "```json manifest.json\n{}\n```\n"
                            "```markdown\nhandover.md\n\n# Final totals\nS: 18\n```"]
    assert sse(turn(studio, cid, "Сдай result.csv, manifest.json и handover.md."))[-1][0] == "done"
    saved = {item["name"]: item for item in messages(studio, cid)[-1]["attachments"]}
    assert set(saved) == {"result.csv", "manifest.json", "handover.md"}
    got = studio.c.get(f"/api/media/{saved['handover.md']['media_id']}", params={"download": "1"})
    assert got.status_code == 200 and got.content == b"\n# Final totals\nS: 18\n"


def test_requested_wrapped_files_are_downloadable_with_their_literal_contents(studio):
    add_gateway(studio)
    cid = new_chat(studio)
    studio.gw.chat_reply = ['<file name="plan.tsv">\nname\tqty\nAtlas\t23\n</file>\n\n'
                            '<studio:block name="audit.jsonl" format="jsonl">\n{"amount":23}\n</studio:block>']
    assert sse(turn(studio, cid, "Приложи plan.tsv и audit.jsonl."))[-1][0] == "done"
    saved = {item["name"]: item for item in messages(studio, cid)[-1]["attachments"]}
    assert set(saved) == {"plan.tsv", "audit.jsonl"}
    for name, body in (("plan.tsv", b"name\tqty\nAtlas\t23\n"), ("audit.jsonl", b'{"amount":23}\n')):
        got = studio.c.get(f"/api/media/{saved[name]['media_id']}", params={"download": "1"})
        assert got.status_code == 200 and got.content == body


def test_requested_files_with_claude_code_dash_labels_download_under_their_real_names(studio):
    add_gateway(studio)
    cid = new_chat(studio)
    files = {"result.csv": ("csv", "site,qty\nN,14\n"), "manifest.json": ("json", '{"total":44}\n'),
             "handover.md": ("markdown", "# Summary\n")}
    studio.gw.chat_reply = ["\n".join(f"```{lang} — {name}\n{text}```" for name, (lang, text) in files.items())]
    assert sse(turn(studio, cid, "Сдай result.csv, manifest.json и handover.md."))[-1][0] == "done"
    saved = {item["name"]: item for item in messages(studio, cid)[-1]["attachments"]}
    assert saved.keys() == files.keys()
    for name, (_, text) in files.items():
        response = studio.c.get(f"/api/media/{saved[name]['media_id']}", params={"download": "1"})
        assert response.status_code == 200 and response.content == text.encode()


def test_wrappers_require_a_complete_delivery_of_requested_text_files():
    known = '<file name="plan.tsv">\nA\t3\n</file>'
    assert chat_artifacts.collect(known, "plan.tsv") == [("plan.tsv", "text/plain", b"A\t3\n")]
    assert chat_artifacts.collect(known, "another.tsv") == []
    assert chat_artifacts.collect(known + '\n<file name="audit.jsonl">\n{}', "plan.tsv audit.jsonl") == []
    assert chat_artifacts.collect(known.replace("plan.tsv", "../plan.tsv"), "../plan.tsv") == []
    assert chat_artifacts.collect(known.replace("plan.tsv", "plan.pdf"), "plan.pdf") == []
    assert chat_artifacts.collect('Example:\n' + known, "plan.tsv") == []


def test_project_search_locates_an_office_file_and_previews_all_pages(studio, monkeypatch):
    document = PdfWriter()
    document.add_blank_page(width=320, height=480)
    document.add_blank_page(width=480, height=320)
    output = io.BytesIO()
    document.write(output)
    calls = []

    async def convert(data, suffix):
        calls.append((data, suffix))
        return output.getvalue()

    monkeypatch.setattr(office_preview, "convert", convert)
    add_gateway(studio)
    project = studio.c.post("/api/chat-projects", json={"name": "Документы"}).json()["id"]
    url = f"/api/chat-projects/{project}/files"
    parent = studio.c.post(f"{url}/folders", json={"name": "Отчёты"}).json()["id"]
    made = studio.c.post(f"{url}/upload", content=b"fake Office", headers={"X-Studio-Name": "word.docx",
                                                                          "X-Studio-Folder": parent})
    assert made.status_code == 201
    iid = made.json()["id"]
    mid = state.DB.execute("SELECT media_id FROM chat_project_files WHERE id = ?", (iid,)).fetchone()[0]
    location = {"path": f"{parent}/{iid}", "label": "Отчёты/word.docx"}
    assert studio.c.get(f"{url}/locate/{mid}").json() == location
    assert studio.c.post(f"{url}/search", json={"query": "WORD"}).json()["items"] == [location]
    (item,) = studio.c.get(url, params={"parent": parent}).json()["entries"]
    assert item["preview"]["kind"] == "office"
    preview = item["preview"]["url"]
    first, second = [studio.c.get(preview, params={"page": n}) for n in (1, 2)]
    assert first.status_code == second.status_code == 200 and first.content != second.content
    assert second.headers["x-studio-pages"] == "2" and calls == [(b"fake Office", ".docx")]
