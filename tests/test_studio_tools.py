"""Round trips for the built-in tools, link audiences and document visibility."""
from email.message import EmailMessage
from io import BytesIO
import json
import shutil
import subprocess
from zipfile import ZipFile

import httpx
import pytest

import chat_project_files
from conftest import make_user, signin
import document_layout
import documents
import media
import office_tools
import state
from test_documents import docx, pdf
from test_knowledge import base, upload
from test_translate import add_gateway, start_file, wait_row

TOOLS = "/api/my-files/tools"


def run(studio, action, *files, **options):
    return studio.c.post(f"{TOOLS}/files/{action}", files=[
        ("file", (name, data, "application/octet-stream"))
        for name, data in [*files, ("options.json", json.dumps(options).encode())]])


def test_office_previews_and_exact_inputs(studio):
    from openpyxl import Workbook, load_workbook
    signin_as(studio)
    for source, expected in [(b"\tTeam\tCount\n1\tRed\t3", [None, "Team", "Count"]),
                             (b'"Team;name",Count\nRed,3', ["Team;name", "Count"])]:
        result = run(studio, "table", ("input.txt", source))
        assert list(load_workbook(BytesIO(result.content)).active.values)[0] == tuple(expected)
    book = Workbook()
    sheet = book.create_sheet("Totals")
    sheet.append(["Team", "Sum"])
    sheet.append(["Red", "=1+2"])
    data = BytesIO()
    book.save(data)
    source = ("source.xlsx", data.getvalue())
    assert run(studio, "sheets", source).json()["sheets"] == ["Sheet", "Totals"]
    report = run(studio, "report", source, sheet="Totals", group="Team", metric="Sum")
    assert report.status_code == 422 and "Totals" in report.text and "B2" in report.text
    template = ("template.docx", docx(["{{Task}}", "{{Date}}"]))
    values = ("data.txt", b"Task: Call\nTask: Write\nDate:")
    preview = run(studio, "fill", template, values, preview=True).json()
    assert preview["missing"] == ["Date"] and preview["duplicates"] == ["Task"]
    assert run(studio, "fill", template, values).status_code == 422
    msg = EmailMessage()
    msg.set_content("hi")
    msg.add_attachment(b"", maintype="application", subtype="octet-stream", filename="empty.bin")
    assert run(studio, "mail", ("test.eml", msg.as_bytes())).json()["files"][0]["data"] == ""


def test_extract_first_rows_preserves_row_and_column_boundaries(studio):
    signin_as(studio)
    book = office_tools.spreadsheet([["a\nb", "x\ty"], ["z", "w"]])
    assert run(studio, "extract", ("data.xlsx", book), first_rows=1).json()["text"] == "Sheet [1] a b\tx y"
    for name, sep in (("data.csv", ","), ("data.tsv", "\t")):
        data = f'"a\nb"{sep}"x\ty"\nz{sep}w'.encode()
        assert run(studio, "extract", (name, data), first_rows=1).json()["text"] == "a b\tx y"


def test_xlsx_merge_report_and_slide_text(studio):
    from openpyxl import load_workbook
    signin_as(studio)
    source = "Team;Count\nRed;3\nBlue;1\nRed;7".encode()
    report = run(studio, "table", ("input.txt", source))
    assert report.status_code == 200
    assert "Sheet [4] Red\t7" in documents.extract("book.xlsx", report.content)
    book = ("book.xlsx", report.content)
    invalid = run(studio, "report", book, group="Team", metric="Count", sort="Unknown")
    assert invalid.status_code == 422 and "столбец сортировки" in invalid.text
    result = run(studio, "report", book, group="Team", metric="Count", top=1)
    sheet = load_workbook(BytesIO(result.content)).active
    assert list(sheet.values) == [("Team", "Count"), ("Red", 10)]
    assert len(sheet._charts) == 1
    template = docx(["Team {{Te", "am}} ({{Count}})"])
    merged = run(studio, "merge", ("template.docx", template), book)
    with ZipFile(BytesIO(merged.content)) as archive:
        assert len(archive.namelist()) == 3
        assert documents.extract("out.docx", archive.read("002.docx")) == "Team Blue (1)"
    slides = run(studio, "slides", ("test.txt", b"# One\nHello\n# Two\nWorld"))
    assert "World" in documents.extract("out.pptx", slides.content)
    assert documents.extract("data.xlsx", office_tools.spreadsheet([["=A1"]])).endswith("=A1")


def test_native_documents_and_local_slide_images(studio, monkeypatch):
    import chat_exports
    from PIL import Image
    from pptx import Presentation
    signin_as(studio)
    sample = ("note.txt", b"# Heading\n\n**Text**")
    word = run(studio, "document", sample, format="docx")
    assert "Heading" in documents.extract("note.docx", word.content)
    def render(html):
        assert "<h1>" in html and "<strong>Text</strong>" in html
        chat_exports._printable(html)
        return b"%PDF-"
    monkeypatch.setattr(chat_exports, "render_pdf", render)
    assert run(studio, "document", sample, format="pdf").content == b"%PDF-"
    assert run(studio, "write", sample, ("text.txt", b"\nNext")).content == sample[1] + b"\nNext"
    with ZipFile(BytesIO(run(studio, "pack", sample, ("a.txt", b"body")).content)) as z:
        assert z.read("a.txt") == b"body"
    template = ("note.docx", docx(["Hello {{Name}}"]))
    data = ("names.csv", b"Name;Code\nAda;0123")
    with ZipFile(BytesIO(run(studio, "merge", template, data, pattern="{{Name}} {{Code}}").content)) as z:
        assert documents.extract("result.docx", z.read("Ada 0123.docx")) == "Hello Ada"
    photo = BytesIO()
    Image.new("RGB", (20, 10), "green").save(photo, format="PNG")
    source = ("input.txt", b"# First\n- Ready\n![Photo](plot.png)\n# Second")
    assert run(studio, "slides", source).status_code == 422
    deck = Presentation(BytesIO(run(studio, "slides", source, ("plot.png", photo.getvalue())).content))
    assert len(deck.slides) == 2 and deck.slides[0].shapes[-1].image.size == (20, 10)


def signin_as(studio):
    uid = make_user(studio, "tools")
    signin(studio, "tools")
    return uid


def test_revisions_template_and_attachment_files(studio):
    signin_as(studio)
    changes = run(studio, "compare", ("old.docx", docx(["Old"])), ("new.txt", b"New"))
    with ZipFile(BytesIO(changes.content)) as z:
        xml = z.read("word/document.xml")
        assert b"<w:delText>Old" in xml and b"<w:ins " in xml
    filled = run(studio, "fill", ("source.docx", docx(["{{Task}}"])), ("fields.txt", b"Task: Call"))
    assert documents.extract("filled.docx", filled.content) == "Call"
    letter = EmailMessage()
    letter["Subject"] = "Agenda"
    letter.set_content("Notes")
    letter.add_attachment(b"note", maintype="text", subtype="plain", filename="note.txt")
    result = run(studio, "mail", ("in.eml", letter.as_bytes())).json()
    assert "Notes" in result["text"] and result["files"][0]["data"] == "bm90ZQ=="
    zipped = office_tools.packed([("sub/report.txt", b"Report")])
    assert run(studio, "unpack", ("archive.zip", zipped)).json()["files"][0]["name"] == "sub/report.txt"
    with pytest.raises(documents.DocumentError):
        office_tools.packed([("../outside", b"data")])


def test_person_meeting_and_deadline_keep_hidden_values_out_of_search(studio):
    signin_as(studio)
    kb = base(studio)
    source = "Протокол встречи 01.01.2026\nИванов и Петров\nСрок 02.01.2026\nПароль: private-value"
    doc = upload(studio, kb, "minutes.txt", source)["id"]
    url = f"/api/knowledge/documents/{doc}"
    assert "private-value" not in studio.c.get(url).text
    assert studio.c.get(url + "/original").status_code == 404
    assert studio.c.post(url + "/show/1").json() == {"value": "private-value", "seconds": 120}
    for mode in ("person", "connections", "meetings", "deadlines"):
        got = studio.c.post("/api/knowledge/records", json={"mode": mode, "query": "Иванов"}).json()
        assert got["total"] == 1 and got["items"][0]["id"] == doc
    mark = got["items"][0]["key"]
    for value in (True, False):
        assert studio.c.put(url + "/deadline", json={"key": mark, "done": value}).status_code == 200
        assert studio.c.post("/api/knowledge/records", json={"mode": "deadlines"}).json()["items"][0]["done"] == value
    import operations
    uid = studio.c.get("/api/me").json()["id"]
    with operations.barrier(uid):
        assert studio.c.put(url + "/deadline", json={"key": mark, "done": True}).status_code == 409
        assert studio.c.post("/api/memory", json={"text": "example"}).status_code == 409
    plain = upload(studio, kb, "all.txt", "a" * 8000)["id"]
    assert studio.c.get(f"/api/knowledge/documents/{plain}/original").content == b"a" * 8000
    assert studio.c.get(f"/api/knowledge/documents/{plain}").json()["text"] == "a" * 8000
    import security
    for malformed in ('{"1":"text"}', '"string"', '[{"value":"text"}]'):
        state.DB.execute("UPDATE kb_originals SET secrets=? WHERE doc_id=?", (security.encrypt(malformed), doc))
        assert studio.c.post(url + "/show/1").status_code == 404
    make_user(studio, "reader")
    signin(studio, "reader")
    assert studio.c.get(url).status_code == studio.c.post(url + "/show/1").status_code == 404


def test_xlsx_source_row_and_secret_column_are_separate_from_the_index(studio):
    signin_as(studio)
    kb = base(studio)
    book = office_tools.spreadsheet([["ФИО", "Пароль", "Срок"], ["", "", ""], ["Петров", "sample-value", "2026-03-01"]])
    response = studio.c.post(f"/api/knowledge/{kb}/documents", content=book, headers={"x-studio-name": "team.xlsx"})
    assert response.status_code == 201
    doc = response.json()["id"]
    text = studio.c.get(f"/api/knowledge/documents/{doc}").json()["text"]
    assert "Sheet [3] Петров" in text and "sample-value" not in text
    assert "sample-value" not in "".join(r[0] for r in state.DB.execute("SELECT text FROM kb_chunks"))
    assert studio.c.post("/api/knowledge/records", json={"mode": "deadlines"}).json()["items"][0]["date"] == "2026-03-01"


def test_project_links_are_revoked_by_revoke_all_and_expiry(studio):
    uid = signin_as(studio)
    mid = media.save(uid, b"example", "text/plain", "notes.txt")
    fid = chat_project_files._insert(uid, f"inbox-{uid}", None, "notes.txt", mid)["id"]
    for action in ("expire", "revoke", "emergency"):
        link = studio.c.post("/api/my-files/project-links", json={"item": fid, "hours": 1, "audience": "public"}).json()
        token = {"token": link["url"].split("#")[1]}
        assert studio.c.get("/api/me/access").json()["file_links"] == 1
        assert studio.c.post("/f/open", json=token | {"item": fid}).status_code == 204
        if action == "expire":
            studio.clock[0] += 3601
        elif action == "revoke":
            assert studio.c.delete("/api/me/access").json()["file_links"] == 1
        else:
            assert studio.c.post("/api/me/emergency", json={"password": "password-123", "agents": False}).status_code == 204
        assert studio.c.post("/f/check", json=token).status_code == studio.c.get("/f/file").status_code == 404


def test_missing_json_cells_do_not_affect_numeric_statistics():
    import table_analysis

    rows = table_analysis.input_rows('[{"a": 0}, {"b": 1}, {"a": "2"}]', None)
    values = [row[0] for row in rows[1:]]
    stats = table_analysis.statistics(values)
    assert stats["missing"] == 1 and stats["mean"] == "1"
    assert table_analysis.aggregate(values, "sum") == 2


def test_project_link_charges_one_attempt_per_normalized_recipient(studio, monkeypatch):
    import email_accounts

    uid = signin_as(studio)
    item = chat_project_files._insert(uid, f"inbox-{uid}", None, "docs")["id"]
    charges = []
    monkeypatch.setattr(email_accounts, "limit_recipients", lambda request, count: charges.append(count))
    body = {"item": item, "audience": "selected", "logins": ["missing", " MISSING ", " "]}
    assert studio.c.post("/api/my-files/project-links", json=body).status_code == 422
    assert charges == [1]


def test_project_link_audience_protected_child_and_active_limit(studio, monkeypatch):
    import my_files
    uid = signin_as(studio)
    project = f"inbox-{uid}"
    folder = chat_project_files._insert(uid, project, None, "docs")["id"]
    for name in ("public.txt", "restricted.txt"):
        mid = media.save(uid, name.encode(), "text/plain", name)
        chat_project_files._insert(uid, project, folder, name, mid)
    state.DB.execute("INSERT INTO protected_chat_media(user_id,media_id) VALUES(?,?)", (uid, mid))
    path = "/api/my-files/project-links"
    assert studio.c.post(path, json={"item": folder, "audience": "selected", "logins": ["missing"]}).status_code == 422
    monkeypatch.setattr(my_files, "LINKS_MAX", 1)
    link = studio.c.post(path, json={"item": folder, "audience": "users"}).json()
    assert studio.c.post(path, json={"item": folder}).status_code == 409
    token = {"token": link["url"].split("#")[1]}
    reader = make_user(studio, "reader")
    signin(studio, "reader")
    assert [i["name"] for i in studio.c.post("/f/check", json=token).json()["items"]] == ["public.txt"]
    state.DB.execute("UPDATE users SET email=NULL WHERE id=?", (reader,))
    assert studio.c.post("/f/check", json=token).status_code == 404


def test_two_authorized_downloads_share_the_final_use(studio, monkeypatch):
    import asyncio
    from fastapi import HTTPException, Request, Response
    import project_links

    uid = signin_as(studio)
    mid = media.save(uid, b"example", "text/plain", "notes.txt")
    fid = chat_project_files._insert(uid, f"inbox-{uid}", None, "notes.txt", mid)["id"]
    link = studio.c.post("/api/my-files/project-links", json={"item": fid, "audience": "public", "limit": 1}).json()
    async def download_both():
        entered = 0
        ready = asyncio.Event()
        async def open_media(*args, **kwargs):
            nonlocal entered
            entered += 1
            if entered == 2:
                ready.set()
            await ready.wait()
            return Response(b"example")
        monkeypatch.setattr(media, "serve", open_media)
        request = Request({"type": "http", "headers": []})
        return await asyncio.gather(*(project_links.download(request, link["id"], fid) for _ in range(2)),
                                    return_exceptions=True)
    results = studio.c.portal.call(download_both)
    assert sorted(result.status_code for result in results) == [200, 404]
    assert sum(isinstance(result, HTTPException) for result in results) == 1
    assert state.DB.execute("SELECT remaining FROM project_links WHERE id=?", (link["id"],)).fetchone()[0] == 0


def test_folder_link_resolves_current_entries_and_enforces_every_download(studio, monkeypatch):
    uid = signin_as(studio)
    pid = f"inbox-{uid}"
    folder = chat_project_files._insert(uid, pid, None, "docs")["id"]
    path = "/api/my-files/project-links"
    response = studio.c.post(path, json={"item": folder, "limit": 1, "password": "sample-password", "audience": "public"})
    assert response.status_code == 200, response.text
    link = response.json()
    assert studio.c.get("/api/my-files/links").json()[0]["url"] == link["url"]
    token = {"token": link["url"].split("#")[1]}
    assert studio.c.post("/f/check", json=token).status_code == 403
    token["password"] = "sample-password"
    assert studio.c.post("/f/check", json=token).json()["items"] == []
    mid = media.save(uid, b"file", "text/plain", "new.txt")
    fid = chat_project_files._insert(uid, pid, folder, "new.txt", mid)["id"]
    assert studio.c.post("/f/check", json=token).json()["items"] == [{"name": "new.txt", "id": fid}]
    assert studio.c.post("/f/open", json=token | {"item": fid}).status_code == 204
    with monkeypatch.context() as patch:
        patch.setattr(chat_project_files, "_children", lambda *a: pytest.fail("download traversed the folder"))
        assert studio.c.get("/f/file").content == b"file"
    assert studio.c.get("/f/file").status_code == 404
    make_user(studio, "reader")
    shared = studio.c.post(path, json={"item": fid, "audience": "selected", "logins": ["reader"]}).json()
    token = {"token": shared["url"].split("#")[1], "item": fid}
    assert studio.c.post("/f/check", json=token).status_code == 404
    signin(studio, "reader")
    assert studio.c.post("/f/open", json=token).status_code == 204
    assert studio.c.get("/f/file").content == b"file"
    signin(studio, "tools")
    assert studio.c.delete("/api/my-files/links/" + shared["id"]).status_code == 204
    signin(studio, "reader")
    assert studio.c.post("/f/check", json=token).status_code == 404


def test_srt_reflow_and_export_translation_preserve_times(studio):
    add_gateway(studio)
    source = "1\n00:00:02,100 --> 00:00:05,200\n<i>Hello</i>\n"
    studio.gw.chat_script = [["Привет"]]
    tid = start_file(studio, "test.srt", source.encode())
    assert wait_row(studio, tid)["state"] == "done"
    response = studio.c.get(f"/api/translate/{tid}/export?format=layout")
    assert response.content.decode() == source.replace("Hello", "Привет")
    dual = studio.c.get(f"/api/translate/{tid}/export?format=bilingual_srt")
    assert dual.content.decode() == source + "<i>Привет</i>\n"
    inline = source.replace("<i>Hello</i>", "A <i>Hello</i> there!").encode()
    translated = document_layout.layout(".srt", inline, [("A", "А"), ("Hello", "привет"), ("there!", "мир!")])
    assert "А <i>привет</i> мир!" in translated.decode()
    fixed = document_layout.subtitles(source.replace("Hello", "Text " * 22), width=22)
    assert "00:00:02,100" in fixed and "00:00:05,200" in fixed and fixed.count("-->") > 1


@pytest.mark.parametrize("suffix", [".pdf", ".docx", ".xlsx"])
def test_layout_preserves_source_locations(suffix):
    source = {".pdf": pdf("Hello"), ".docx": docx(["Hello"]), ".xlsx": office_tools.spreadsheet([["Hello", 73]])}[suffix]
    units = document_layout.layout(suffix, source)
    assert [b["source"] for b in units] == ["Hello"]
    output = document_layout.layout(suffix, source, [("Hello", "Привет")])
    extracted = documents.extract("document" + suffix, output)
    assert "Привет" in extracted and "Hello" not in extracted
    if suffix == ".xlsx":
        assert "73" in extracted


def test_youtube_offers_both_tracks_and_video_info_without_downloading_video(studio, monkeypatch):
    import web
    from test_web import CANON, FakeYtDlp, INFO
    signin_as(studio)
    runner = FakeYtDlp(dict(INFO, formats=[None, {"height": False}, {"height": 720}, {"height": 1080}]))
    monkeypatch.setattr(web, "RUN", runner)
    url = TOOLS + "/reference/"
    info = studio.c.post(url + "video-info", json={"query": CANON}).json()
    assert info["quality"] == [720, 1080] and info["duration"] == 6602 and len(runner.calls) == 1
    tracks = studio.c.post(url + "youtube", json={"query": CANON}).json()
    assert "Давайте" in tracks["text"] and tracks["srt"].count("Давайте") == 1
    assert tracks["srt"].count(" --> ") == 3
    assert "--skip-download" in runner.calls[-1][0]
    assert "en" in info["automatic"]
    english = studio.c.post(url + "youtube", json={"query": CANON, "language": "en"}).json()
    assert english["language"] == "en" and english["automatic"]
    assert studio.c.post(url + "youtube", json={"query": CANON, "language": "es"}).status_code == 422
    assert studio.c.post(url + "youtube", json={"query": CANON, "language": "en/ru"}).status_code == 422


def test_books_are_read_in_spine_order_and_fb2_ignores_binary_data():
    book = office_tools.packed([
        ("META-INF/container.xml", b'<container><rootfile full-path="src/book.opf"/></container>'),
        ("src/book.opf", b'<package><manifest><item id="a" href="a.xhtml"/><item id="b" href="b.xhtml"/></manifest>'
                         b'<spine><itemref idref="b"/><itemref idref="a"/></spine></package>'),
        ("src/a.xhtml", b'<html><body><p>Second</p></body></html>'),
        ("src/b.xhtml", b'<html><body><p>First</p></body></html>')])
    assert documents.extract("book.epub", book) == "First\n\nSecond"
    broken = office_tools.packed([
        ("META-INF/container.xml", b'<container><rootfile full-path="src/book.opf"/></container>'),
        ("src/book.opf", b'<package><manifest/><spine><itemref idref="missing"/></spine></package>')])
    with pytest.raises(documents.DocumentError):
        documents.extract("book.epub", broken)
    assert documents.extract("book.fb2", b"<book><body><p>A</p><p>B</p></body><binary>skip</binary></book>") == "A\nB"


def test_compressed_fb2_and_office_read_fallback(studio, monkeypatch):
    import office_preview

    signin_as(studio)
    book = ("title.fb2", b"<book><body><p>Hello</p></body></book>")
    packed = ("book.fb2.zip", office_tools.packed([book]))
    assert run(studio, "extract", packed).json()["text"] == "Hello"
    duplicate = office_tools.packed([book, ("copy.fb2", book[1])])
    assert run(studio, "extract", ("two.fb2.zip", duplicate)).status_code == 422
    async def convert(raw, src, dest):
        assert (src, dest) in office_preview.PAIRS
        if src == ".odt":
            assert dest == ".docx"
            return docx(["Office"])
        assert raw == book[1] and (src, dest) == (".fb2", ".epub")
        return b"ebook"
    monkeypatch.setattr(office_preview, "convert", convert)
    assert run(studio, "extract", ("note.odt", b"office")).json()["text"] == "Office"
    assert run(studio, "convert", packed, target="epub").content == b"ebook"


def test_library_download_uses_a_fixed_origin_and_numeric_id(studio, monkeypatch):
    import office_preview
    signin_as(studio)
    calls = []

    def serve(request):
        calls.append(request)
        if request.url.host == "gutendex.com":
            return httpx.Response(200, json={"results": [{"id": 10, "authors": [{"name": "Author"}],
                 "title": "Title", "formats": {"application/epub+zip": "ignored"}}]})
        if request.url.host == "archive.org":
            return httpx.Response(200, json={"response": {"docs": [{"identifier": "film", "title": "Film"}]}})
        if "/404/" in request.url.path:
            return httpx.Response(404)
        if "/503/" in request.url.path:
            return httpx.Response(503)
        return httpx.Response(200, content=b"PK-book")
    monkeypatch.setattr(state, "HTTP", httpx.AsyncClient(transport=httpx.MockTransport(serve)))
    url = TOOLS + "/reference/"
    book = studio.c.post(url + "books", json={"query": "Title"}).json()["results"][0]
    assert studio.c.post(url + "book", json={"number": str(book["id"])}).content == b"PK-book"
    assert calls[-1].url.host == "www.gutenberg.org"
    assert studio.c.post(url + "book", json={"number": "404"}).status_code == 422
    assert studio.c.post(url + "book", json={"number": "503"}).status_code == 502
    async def convert(raw, src, dest):
        assert raw == b"PK-book" and (src, dest) == (".epub", ".fb2")
        return b"book-fb2"
    monkeypatch.setattr(office_preview, "convert", convert)
    assert studio.c.post(url + "book", json={"number": "10", "book_format": "fb2"}).content == b"book-fb2"
    assert studio.c.post(url + "book", json={"number": "10", "book_format": "html"}).status_code == 422
    entry = studio.c.post(url + "torrents", json={"query": "Film", "category": "movies", "limit": 4}).json()["results"][0]
    assert entry["torrent"].endswith("/film_archive.torrent")
    assert "mediatype:movies" in calls[-1].url.params["q"] and calls[-1].url.params["rows"] == "4"


def test_reference_endpoints_use_fixed_methods_and_export_statements(studio, monkeypatch):
    import upstream
    signin_as(studio)
    requests = []

    def serve(request):
        requests.append(request)
        if request.url.path.endswith("XML_dynamic.asp"):
            assert request.url.params["VAL_NM_RQ"] == "R01"
            return httpx.Response(200, content=b'<ValCurs><Record Date="01.01.2026"><Nominal>1</Nominal>'
                                  b'<Value>80,1</Value></Record><Record Date="03.01.2026"><Nominal>10</Nominal>'
                                  b'<Value>810</Value></Record></ValCurs>')
        if request.url.host == "www.cbr.ru":
            return httpx.Response(200, content=b'<ValCurs Date="01.01.2026"><Valute ID="R01"><CharCode>USD</CharCode>'
                                  b'<Nominal>1</Nominal><Value>81,2345</Value></Valute></ValCurs>')
        if request.url.host == "xmlcalendar.ru":
            return httpx.Response(200, json={"year": 2026, "months": [{"month": i, "days": "1+,2*+,3,4"}
                                                                      for i in range(1, 13)]})
        return httpx.Response(200, json={"events": [{"type": "income", "amount": 12}]})
    monkeypatch.setattr(state, "HTTP", httpx.AsyncClient(transport=httpx.MockTransport(serve)))
    url = TOOLS + "/reference/"
    dates = {"start": "2026-01-01", "end": "2026-01-05"}
    assert studio.c.post(url + "calendar", json=dates).json()["hours"] == 15
    year = studio.c.post(url + "calendar", json={**dates, "end": "2026-12-31"}).json()
    assert len(year["months"]) == 12 and sum(m["hours"] for m in year["months"]) == year["hours"]
    assert studio.c.post(url + "rates", json={}).json()["rates"]["USD"]["rub"] == "81,2345"
    dynamic = studio.c.post(url + "rates", json=dict(dates, query="доллар, USD")).json()["series"]
    assert dynamic["USD"]["change"] == "0.9" and len(dynamic["USD"]["rows"]) == 2
    q = dict(dates, number="70000000000", token="test-token")
    assert studio.c.post(url + "mts-balance", json=q).status_code == 403
    monkeypatch.setattr(upstream, "allowlist", lambda: {"api.mts.ru:443"})
    async def resolve(host, port):
        assert (host, port) == ("api.mts.ru", 443)
        return ["8.8.8.8"]
    monkeypatch.setattr(upstream, "RESOLVE", resolve)
    for action in ("balance", "packages", "plan", "services", "payments", "charges", "structure", "blocks"):
        assert studio.c.post(url + "mts-" + action, json=q).status_code == 200
        assert requests[-1].headers["authorization"] == "Bearer test-token"
        assert "test-token" not in str(requests[-1].url)
    for action in ("delivery", "promise", "status"):
        extra = {"number": "100000000000", "query": "999"}
        assert studio.c.post(url + "mts-" + action, json=q | extra).status_code == 200
    data = studio.c.post(url + "mts-statement", json=q | {"excel": True}).content
    assert "income" in documents.extract("statement.xlsx", data)
    async def refused(host, port):
        return []
    monkeypatch.setattr(upstream, "RESOLVE", refused)
    blocked = studio.c.post(url + "mts-balance", json=q)
    assert blocked.status_code == 403 and blocked.json()["detail"]["code"] == "reference"


@pytest.mark.integration
def test_7z_conversion_returns_only_in_memory_archive_members(tmp_path):
    tar = shutil.which("bsdtar") or shutil.which("tar")
    if not tar or b"bsdtar" not in subprocess.check_output([tar, "--version"], timeout=10):
        pytest.skip("requires libarchive")
    (tmp_path / "note.txt").write_bytes(b"example")
    subprocess.run([tar, "-cf", "source.7z", "--format=7zip", "note.txt"], cwd=tmp_path, check=True, timeout=10)
    subprocess.run([tar, "-cf", "source.tar", "--format=pax", "@source.7z"], cwd=tmp_path, check=True, timeout=10)
    assert office_tools.unpack("source.tar", (tmp_path / "source.tar").read_bytes()) == [("note.txt", b"example")]


@pytest.mark.integration
def test_actual_video_track_operations(tmp_path):
    import media_worker
    binary = shutil.which("ffmpeg")
    if not binary:
        pytest.skip("ffmpeg is not installed")
    (tmp_path / "output").mkdir()
    folder = tmp_path / "inputs"
    folder.mkdir()
    video = folder / "0-video.mp4"
    audio = folder / "1-track.wav"
    out = tmp_path / "output" / "video.mp4"

    def run(*cmd):
        return subprocess.run(cmd, check=True, capture_output=True, timeout=10)

    run(binary, "-f", "lavfi", "-i", "testsrc2=s=160x90:d=2", "-f", "lavfi", "-i", "sine=d=2", video)
    for accurate in (True, False):
        opts = {"operation": "cut", "ranges": "0:01-1.6; 0-0.4", "accurate": accurate}
        commands, _ = media_worker.track_plan(tmp_path, opts, binary)
        assert len(commands) == 3 and commands[0][commands[0].index("-ss") + 1] == "1.000"
        for cmd in commands:
            run(*cmd)
        result = tmp_path / "output" / ("clips.mp4" if accurate else "clips.mkv")
        info = run(binary, "-i", result, "-map", "0", "-c", "copy", "-f", "null", "-").stderr
        assert b"160x90" in info and b"Audio:" in info
        if accurate:
            assert b"Duration: 00:00:01.0" in info
    for mode in ("clip", "replace", "add", "mix"):
        if mode == "replace":
            run(binary, "-f", "lavfi", "-i", "sine=f=110:d=3", audio)
        opts = {"operation": mode, "track_speed": 1.5, "original_volume": 0.1, "track_language": "eng"}
        if mode == "clip":
            opts.update(start="00-00-01", length="00-00-01")
        commands, _ = media_worker.track_plan(tmp_path, opts, binary)
        if mode == "mix":
            assert "weights=0.1 1" in " ".join(commands[0])
        run(*commands[0])
        info = run(binary, "-i", out, "-map", "0", "-c", "copy", "-f", "null", "-").stderr
        assert info.count(b"Audio:") == (4 if mode == "add" else 2)
        assert b"160x90" in info
        if mode != "clip":
            assert b"(eng)" in info


def test_cut_ranges_keep_order_and_validate_before_queueing():
    import media_options

    assert media_options.cut_ranges("1:00:02.03-; 0-00:01.5") == [(3602030, None), (0, 1500)]
    for ranges in ("", "1:60-2:00", "2-1", "1.1-1.100", "1-foo", "0-1;" * 50 + "0-1"):
        with pytest.raises(ValueError):
            media_options.Edit(operation="cut", ranges=ranges)
