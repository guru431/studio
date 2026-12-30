"""Cross-module contracts of Studio's built-in actions."""
import httpx
import pytest

from conftest import make_user, signin
import mts_tools
import state
from test_studio_tools import TOOLS, run, signin_as


@pytest.mark.parametrize("admin", [False, True])
@pytest.mark.parametrize("full_catalog", [False, pytest.param(True, marks=pytest.mark.integration)],
                         ids=["representative", "catalog"])
def test_mts_catalog_access_and_masking(studio, monkeypatch, admin, full_catalog):
    import upstream

    make_user(studio, "subscriber", is_admin=admin)
    signin(studio, "subscriber")
    requests = []

    async def resolve(host, port):
        assert (host, port) == ("api.mts.ru", 443)
        return ["8.8.8.8"]

    def serve(request):
        assert request.headers["authorization"] == "Bearer example"
        assert "example" not in str(request.url)
        requests.append(request)
        return httpx.Response(200, json={"sim": {"iccid": "private", "simType": "eSIM"},
                                        "items": [{"name": "IMSI", "value": "private"}]})

    monkeypatch.setattr(upstream, "allowlist", lambda: {"api.mts.ru:443"})
    monkeypatch.setattr(upstream, "RESOLVE", resolve)
    monkeypatch.setattr(state, "HTTP", httpx.AsyncClient(transport=httpx.MockTransport(serve)))
    url = TOOLS + "/reference/mts-"
    for action, query, expected in (("codes", "1100", "валидации"), ("country", "ru", "Россия"),
                                    ("http", "204", "No Content"), ("block-codes", "", "BL0011")):
        assert expected in studio.c.post(url + action, json={"query": query}).text
    actions = ("balance bulk packages plan services payments charges structure blocks statement delivery promise "
               "status balance-account statement-account extended extended-account unpaid payments-account prices "
               "available-services available-blocks comments comments-account forwarding tariffs rental request requests "
               "operation structure-inn structure-contract structure-account structure-msisdn delivery-phone sim-type "
               "rules-account rules available-rules-account available-rules").split()
    assert len(set(actions) | mts_tools.ADMIN) + 4 == 49
    assert not requests
    checked_actions = [*actions, *sorted(mts_tools.ADMIN)] if full_catalog else ["balance", "personal-status"]
    for action in checked_actions:
        n = "100000000000" if action.endswith("-account") or action in ("delivery", "promise", "unpaid") else "70000000000"
        data = {"token": "example", "number": {"structure-sim": "1"*19, "structure-inn": "2"*10}.get(action, n),
                "query": "abc-123", "start": "2026-01-02", "end": "2026-01-02"}
        before = len(requests)
        response = studio.c.post(url + action, json=data)
        if action in mts_tools.ADMIN and not admin:
            assert response.status_code == 403 and len(requests) == before
            continue
        assert response.status_code == 200 and len(requests) == before + 1, (action, response.text)
        assert ("private" in response.text) == (action in mts_tools.ADMIN)
        assert "eSIM" in response.text
        if action == "personal-status":
            assert requests[-1].headers["x-soap-action"].endswith("GetOperationResult")
    before = len(requests)
    for action, invalid in (("bulk", {"number": "70000000000,invalid"}), ("requests", {"end": "2026-01-03"}),
                            ("unknown", {}), ("structure-inn", {"page_size": 1001})):
        assert studio.c.post(url + action, json={**data, **invalid}).status_code == 422
    assert len(requests) == before


def test_public_research_reads_top_with_turn_cache(monkeypatch):
    import asyncio
    import web
    import web_page

    urls = ["https://example.test/a", "https://example.test/b"]
    calls = []

    async def fetch(url):
        calls.append(url)
        if url == urls[1]:
            raise ValueError()
        return b"<table><tr><th>Cat</th><th>B</th></tr><tr><td>A</td><td>12</td></tr></table>", "text/html", None

    monkeypatch.setattr(web_page, "_fetch", fetch)
    monkeypatch.setattr(web, "ddgs_search", lambda q: {"provider": "ddgs", "results": [{"url": u} for u in urls]})
    cache = {}
    step = asyncio.run(web.call("web_search", '{"query":"test","read_top":2}', None, page_cache=cache))
    assert "| A | 12 |" in step["text"] and "[2] Только описание" in step["text"]
    answer = asyncio.run(web.call("read_page", '{"url":"https://example.test/a","max_chars":10}', None,
                                  known=web.found_links(step), page_cache=cache))
    assert len(answer["text"]) == 10 and calls == urls
    assert "error" in asyncio.run(web.call("read_page", '{"url":"https://example.test/a"}', None, known={}, page_cache=cache))


def test_calendar_fallback_and_relative_day(studio, monkeypatch):
    import clock
    import reference_tools

    signin_as(studio)
    monkeypatch.setattr(clock, "NOW", lambda: 1798113600)

    async def fetch(url, params=None, **kw):
        if "xmlcalendar" in url:
            raise httpx.ConnectError("unavailable")
        assert "isdayoff.ru" in url and params["month"] == 2
        return b"4200" + b"0"*24

    monkeypatch.setattr(reference_tools, "fetch", fetch)
    result = studio.c.post(TOOLS+"/reference/calendar", json={"when": "февраль 2026"}).json()
    assert result["hours"] == 215 and result["source"] == "isdayoff.ru"


def test_calendar_errors_keep_status_across_months(studio, monkeypatch):
    import reference_tools

    signin_as(studio)
    dates = {"start": "2026-01-01", "end": "2026-02-01"}
    months = []

    async def fetch(url, params=None, **kw):
        assert "xmlcalendar" in url
        return {"year": 2026, "months": months}

    monkeypatch.setattr(reference_tools, "fetch", fetch)
    path = TOOLS + "/reference/calendar"
    unavailable = studio.c.post(path, json=dates)
    assert unavailable.status_code == 422
    assert unavailable.json()["detail"]["message"] == "Календарь на этот год недоступен"
    months.extend({"month": n, "days": "1,2?"} for n in range(1, 13))
    invalid = studio.c.post(path, json=dates)
    assert invalid.status_code == 502
    assert invalid.json()["detail"]["message"] == "Неизвестный формат дня в календаре"


def test_pdf_selection_images_and_direct_text(studio):
    from io import BytesIO
    from PIL import Image
    from pypdf import PdfReader
    from openpyxl import load_workbook
    import web_page
    from test_documents import pdf

    signin_as(studio)
    path = "/api/ocr/pdf-tools/"
    source = pdf("name | total", "tea | 2,75")
    assert "tea" in web_page._extract(source, "application/pdf", None)[1]
    files = [("file", ("data.pdf", source))]
    assert studio.c.post(path+"text?pages=2&max_chars=3", files=files).content == b"tea"
    assert studio.c.post(path+"png?pages=2&dpi=60&single_png=true", files=files).content.startswith(b"\x89PNG")
    report = studio.c.post(path+"tables?pages=2", files=files)
    assert list(load_workbook(BytesIO(report.content)).active.values)[1] == (2, "tea", 2.75)
    buf = BytesIO()
    Image.new("RGB", (20, 10)).save(buf, "PNG")
    mixed = studio.c.post(path+"merge", files=[("file", ("img.png", buf.getvalue())), *files])
    assert len(PdfReader(BytesIO(mixed.content)).pages) == 3


def test_office_presentations_revisions_and_subtitles(studio):
    from io import BytesIO
    from zipfile import ZipFile
    from pptx import Presentation
    from test_documents import docx
    import document_layout
    import documents

    signin_as(studio)
    deck = run(studio, "slides", ("slide.txt", b"# Cover\n## Plan\n- parent\n  - child\n> Presenter")).content
    presentation = Presentation(BytesIO(deck))
    assert presentation.slide_width * 9 == pytest.approx(presentation.slide_height * 16)
    assert presentation.slides[1].placeholders[1].text_frame.paragraphs[1].level == 1
    assert "Presenter" in run(studio, "extract", ("deck.pptx", deck)).json()["text"]
    units = document_layout.layout(".pptx", deck)
    out = document_layout.layout(".pptx", deck, [(p["source"], "Test") for p in units])
    assert "Test" in documents.extract("slides.pptx", out)
    assert "Plan" not in documents.extract("slides.pptx", out)
    left, right = ("a.docm", docx(["Hello World"])), ("b.txt", b"Hello Sun")
    with ZipFile(BytesIO(run(studio, "compare", left, right).content)) as z:
        xml = z.read("word/document.xml")
        assert b"<w:delText>World" in xml and b"<w:t>Sun" in xml
    assert run(studio, "compare", left, left, summary=True).json()["changes"] == 0
    source = ("captions.vtt", b"WEBVTT\n\n00:01.000 --> 00:01.500\nOne\n\n00:01.550 --> 00:03.000\nTwo")
    report = run(studio, "subtitles", source, summary=True).json()
    assert report["before"]["short"] == 1 and report["after"]["cues"] == 1


def test_sheet_overview_merge_format_and_skipped_numbers(studio):
    from io import BytesIO
    from zipfile import ZipFile
    from openpyxl import Workbook
    from test_documents import docx

    signin_as(studio)
    book = Workbook()
    book.active.append(["Name", "Code"])
    book.active.append(["A", 12])
    book.active["B2"].number_format = "00000"
    book.create_sheet("Other").append(["Title"])
    raw = BytesIO()
    book.save(raw)
    source = ("data.xlsx", raw.getvalue())
    assert len(run(studio, "inspect", source, all_sheets=True).json()["reports"]) == 2
    merged = run(studio, "merge", ("d.docx", docx(["{{Name}}"])), source, pattern="{{Code}}")
    with ZipFile(BytesIO(merged.content)) as archive:
        assert archive.namelist() == ["00012.docx"]
    csv = ("info.csv", b"Team,Value\nRed,12\nBlue,n/a\nRed,3")
    result = run(studio, "report", csv, metric="Value", summary=True).json()
    assert result["preview"] == [["15"]] and result["skipped"] == 1 and result["examples"] == ["n/a"]


def test_playlist_options_and_download_flags(tmp_path, monkeypatch):
    import media_options
    import media_worker

    urls = ["https://example.test/playlist"]
    for items in ("0", "7-2", "3,4;", "1-100001", "4,-1"):
        with pytest.raises(ValueError):
            media_options.Download(urls=urls, playlist_items=items)
    tools = tmp_path / "tools"
    runner = tools / "yt-dlp" / media_worker.YTDLP
    runner.parent.mkdir(parents=True)
    runner.touch()
    monkeypatch.setattr(media_worker, "TOOLS", tools)
    opts = media_options.Download(urls=urls, playlist_items="1-5,8", full_playlist=True, max_height=900,
                                  trim_start="00-00-01.250", trim_end="00-00-03").model_dump()
    media_worker.download_plan(tmp_path, opts, "http://127.0.0.1:8000")
    command = (tmp_path / "yt-dlp").read_text(encoding="utf-8")
    for value in ("--playlist-items 1-5,8", "--yes-playlist", "height<=900", "*00:00:01.250-00:00:03"):
        assert value in command


def _ffmpeg(cwd, *argv):
    import subprocess

    done = subprocess.run(argv, cwd=cwd, timeout=15, capture_output=True)
    assert not done.returncode, done.stderr[-1500:]


@pytest.fixture(scope="module")
def media_sample(tmp_path_factory):
    import shutil

    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        pytest.skip("ffmpeg unavailable")
    root = tmp_path_factory.mktemp("clip")
    sample = root / "00-one.mp4"
    _ffmpeg(root, ffmpeg, "-f", "lavfi", "-i", "testsrc2=s=160x90:d=0.5",
            "-f", "lavfi", "-i", "anullsrc=d=0.5", "-c:v", "libx264", sample)
    return ffmpeg, sample


@pytest.mark.integration
@pytest.mark.parametrize("operation", ["frame_png", "webm", "gif", "wav_16k_mono", "mux_subs", "burn_subs", "join"])
def test_extra_media_profiles_run_in_ffmpeg(tmp_path, media_sample, operation):
    import media_worker
    import shutil
    import wave

    ffmpeg, sample = media_sample
    for name in ("inputs", "output", "run"):
        (tmp_path / name).mkdir()
    inputs = tmp_path / "inputs"
    shutil.copyfile(sample, inputs / sample.name)
    if operation in ("mux_subs", "burn_subs"):
        (inputs / "01-random name.srt").write_text("1\n00:00:00,000 --> 00:00:00,400\nTest\n", encoding="utf-8")
    elif operation == "join":
        _ffmpeg(tmp_path / "run", ffmpeg, "-f", "lavfi", "-i", "testsrc2=s=128x128:r=20:d=0.6",
                inputs / "01-silent.mkv")
    commands, _ = media_worker.track_plan(tmp_path, {"operation": operation, "frame_time": .15}, ffmpeg)
    for command in commands:
        _ffmpeg(tmp_path / "run", *command)
    result = tmp_path / "output" / commands[-1][-1]
    assert result.stat().st_size
    if operation == "wav_16k_mono":
        with wave.open(str(tmp_path / "output/speech.wav"), "rb") as wav:
            assert wav.getframerate() == 16000 and wav.getnchannels() == 1


def test_private_project_chat_commands_require_explicit_request(studio):
    from conftest import add_gateway
    from test_chat import messages, new_chat, sse, turn
    from test_chat_web import call
    from test_knowledge import base, upload
    from test_jobs import image
    import chat_project_files

    add_gateway(studio)
    cid = new_chat(studio)
    kb = base(studio)
    doc = upload(studio, kb, "staff.txt", "Info")["id"]
    secret = upload(studio, kb, "hidden.txt", "Password: private")["id"]

    def invoke(prompt, action, **opts):
        studio.gw.chat_script = [{"tool_calls": [call(action, **opts)]}, ["OK"]]
        assert sse(turn(studio, cid, prompt))[-1][0] == "done"
        return messages(studio, cid)[-1]

    assert invoke("Hello", "write_text_file", filename="report.txt", text="test")["tools"][0]["error"]
    result = invoke("write_text_file report.txt", "write_text_file", filename="report.txt", text="test")
    assert result["attachments"][0]["name"] == "report.txt"
    path = chat_project_files.RESULTS_FOLDER + "/report.txt"
    assert invoke("list_files *.txt", "list_files", mask="*.txt")["tools"] == [{"kind": "document"}]
    assert path in str(studio.gw.chat_requests[-1]["messages"])
    assert invoke("pack_archive ZIP", "pack_archive", filename="saved", paths=[path])["attachments"][0]["name"] == "saved.zip"
    assert invoke("kb_file " + secret, "kb_file", document_id=secret)["tools"][0]["error"]
    assert invoke("kb_file " + doc, "kb_file", document_id=doc)["attachments"][0]["name"] == "staff.txt"
    uid = studio.c.get("/api/me").json()["id"]
    image(uid, "test-history")
    assert studio.c.post("/api/jobs/history", json={"id": "test-history"}).json()["items"][0]["section"] == "photo"
    assert invoke("list_jobs", "list_jobs")["tools"] == [{"kind": "document"}]
    assert "test-history" in str(studio.gw.chat_requests[-1]["messages"])
    state.DB.execute("UPDATE chats SET protected_used=1 WHERE id=?", (cid,))
    assert invoke("list_files", "list_files")["tools"][0]["error"]


def test_kb_search_pages_and_assignee_totals(studio):
    from test_knowledge import base, upload
    from test_documents import pdf
    from types import SimpleNamespace
    import knowledge_records
    import office_tools

    uid = signin_as(studio)
    kb = base(studio)
    path = f"/api/knowledge/{kb}/documents"
    source = studio.c.post(path, content=pdf("North"), headers={"x-studio-name": "region-2026-03-14.pdf"}).json()["id"]
    upload(studio, kb, "region.txt", "North")
    task = SimpleNamespace(user_id=uid, knowledge_cache={})
    params = {"query": "North", "kind": "pdf", "start": "2026-03-01", "end": "2026-04-01", "source": "region"}
    result = studio.c.portal.call(knowledge_records.filtered, task, params, {"kb_ids": [kb]}, True)
    hit, = result["hits"]
    assert hit["id"] == source and hit["page"] == "1" and hit["date"] == "2026-03-14"
    params.update(document_id=source, part=1)
    assert "North" in studio.c.portal.call(knowledge_records.filtered, task, params, {"kb_ids": [kb]}, True)["text"]
    book = office_tools.spreadsheet([["Name", "A", "B"], ["Team", "+", "+"], ["Team", "x", ""]])
    did = studio.c.post(path, content=book, headers={"x-studio-name": "plan.xlsx"}).json()["id"]
    data = studio.c.post(f"/api/knowledge/documents/{did}/excel", json={"checks_columns": "B:C", "assignee_column": 1})
    assert data.json()["assignees"]["Team"] == {"rows": [2, 3], "checks": 3}


def test_multipage_tiff_non_contiguous_ranges_and_bmp(monkeypatch):
    from io import BytesIO
    from PIL import Image
    from test_documents import pdf
    import ocr
    import image_upload
    import images

    frames = [Image.new("RGB", (20, 10), color) for color in ("red", "green", "blue")]
    raw = BytesIO()
    frames[0].save(raw, "TIFF", save_all=True, append_images=frames[1:])
    files = [("book.tif", raw.getvalue())]
    assert ocr._inspect(files, selected="1,3") == ([1, 3], ["PNG", "PNG"])
    assert Image.open(BytesIO(files[1][1])).getpixel((0, 0)) == (0, 0, 255)
    assert ocr._inspect([("book.pdf", pdf("a", "b", "c"))], selected="1,3") == ([1, 3], [])
    monkeypatch.setenv("STUDIO_PHOTO_SERIES_MAX", "16")
    assert images.series_limit() == 16
    raw = BytesIO()
    frames[0].save(raw, "BMP")
    assert image_upload.normalize_image(raw.getvalue()).startswith(b"\x89PNG")


def test_catalogue_search_code_is_private_expiring_and_deduplicated(studio, monkeypatch):
    import json
    import library_search
    import clock

    signin_as(studio)
    source = {"identifier": "sample", "title": "Title", "creator": "Author", "year": "2000", "format": ["EPUB"]}
    monkeypatch.setenv("STUDIO_BOOK_ZLIB_URL", "https://books.example.test")
    monkeypatch.setenv("STUDIO_JACKETT_TRACKERS", "public,private")
    seen = []

    async def request(service, route, **kwargs):
        seen.append((service, route))
        if service == "jackett":
            return json.dumps({"Results": [{"TrackerType": "Private", "Category": [7000],
               "Title": "test", "Details": "https://tracker.example.test/private?key=private-data",
               "Link": "private-data", "MagnetUri": "magnet:?xt=urn:btih:" + "1"*40}]}).encode()
        if service == "zlib":
            return json.dumps({"books": [{"title": "Title", "author": "Author", "year": "2000",
                "id": 12, "hash": "abc", "extension": "epub"}], "user": {"downloads_limit": 10, "downloads_today": 2}}).encode()
        if service != "archive":
            raise ValueError()
        if route == "/advancedsearch.php":
            return json.dumps({"response": {"docs": [source, dict(source, title="Locked", **{
                "access-restricted-item": True})]}}).encode()
        if route == "/metadata/sample":
            return b'{"files":[{"name":"sample.epub"}]}'
        assert route == "/download/sample/sample.epub"
        return b"PK-book"

    monkeypatch.setattr(library_search, "request", request)
    url = TOOLS+"/reference/"
    search = {"query": "Title", "catalogues": True}
    result = studio.c.post(url+"books", json=search).json()
    assert len(result["results"]) == 1 and result["quota"] == 8
    code = {"search_id": result["search_id"]}
    assert studio.c.post(url+"catalogue-book", json=code).content == b"PK-book"
    data = studio.c.post(url+"torrents", json={**search, "trackers": "public,unknown"})
    assert data.json()["results"][0]["private"] and "private-data" not in data.text and "magnet:?" not in data.text
    assert not any("unknown" in route for _, route in seen)
    make_user(studio, "other")
    signin(studio, "other")
    assert studio.c.post(url+"books", json=code).status_code == 422
    signin(studio, "tools")
    old = clock.NOW()
    monkeypatch.setattr(clock, "NOW", lambda: old + 86401)
    assert studio.c.post(url+"catalogue-book", json=code).status_code == 422


def test_youtube_saved_cookie_scope_and_playlist_metadata(studio, monkeypatch):
    import media_proxy
    import media_options
    import web
    import json

    uid = signin_as(studio)
    raw = b"# Netscape HTTP Cookie File\n.youtube.com\tTRUE\t/\tTRUE\t2000000000\tID\tcookie-example\n"
    url = "/api/media-workbench/youtube-cookies"
    other = raw.replace(b"youtube.com", b"example.test")
    assert studio.c.put(url, content=other).status_code == 422
    assert studio.c.put(url, content=raw + other).status_code == 204
    assert media_proxy.youtube_cookies(uid).encode() == raw
    encrypted = state.DB.execute("SELECT value FROM settings WHERE key=?", (f"youtube_cookies:{uid}",)).fetchone()[0]
    assert b"cookie-example" not in encrypted
    with pytest.raises(ValueError):
        media_options.Download(urls=["https://example.test/x"], saved_cookies=True)
    assert studio.c.delete(url).status_code == 204 and not media_proxy.youtube_cookies(uid)

    async def run_yt(argv, timeout):
        assert argv[-1] == "https://www.youtube.com/playlist?list=PLabc"
        return 0, json.dumps({"title": "Test", "playlist_count": 45, "entries": [{"title": "One"}]*45}).encode(), b""

    monkeypatch.setattr(web, "RUN", run_yt)
    info = studio.c.post(TOOLS+"/reference/video-info", json={
        "playlist": True, "query": "https://www.youtube.com/watch?v=abc&list=PLabc"}).json()
    assert len(info["entries"]) == 30 and info["count"] == 45


def test_searchable_pdf_returns_companion_text(studio, monkeypatch):
    import base64
    import office_preview
    from test_documents import pdf

    signin_as(studio)

    async def convert(raw, suffix, target):
        assert suffix == ".pdf" and target == ".pdfa-both" and raw.startswith(b"%PDF")
        return pdf("Example")

    monkeypatch.setattr(office_preview, "convert", convert)
    files = run(studio, "searchable", ("scan.pdf", pdf())).json()["files"]
    assert files[0]["name"] == "searchable.pdf" and base64.b64decode(files[1]["data"]) == b"Example"


def test_audio_export_limits_and_cleanup(studio, fake_audio, monkeypatch):
    from conftest import add_gateway
    from test_speeches import voice, wait_sp
    import audio

    add_gateway(studio)
    sid = studio.c.post("/api/speeches", json={"text": "Test.", "voice": voice(studio, fake_audio)}).json()["id"]
    wait_sp(studio, sid, {"done"})
    outputs = []

    async def operate(operation, sources, dest, **kw):
        assert operation == "speech-wav" and kw["speed"] == 1.5
        outputs.append(dest)
        dest.write_bytes(b"test")

    monkeypatch.setattr(audio, "_operate", operate)
    url = f"/api/speeches/{sid}/export"
    body = {"format": "wav", "filename": "Example", "speed": 1.5}
    assert studio.c.post(url, json=dict(body, speed=4)).status_code == 422
    response = studio.c.post(url, json=body)
    assert response.content == b"test" and "Example.wav" in response.headers["content-disposition"]
    assert not outputs[0].exists()


def test_transcribe_generates_minutes_and_word_watermark(studio, fake_audio):
    import base64
    from io import BytesIO
    from zipfile import ZipFile
    from conftest import add_gateway
    from test_transcripts import wait_tr

    add_gateway(studio)
    headers = {"x-studio-name": "meeting.mp3", "content-type": "audio/mpeg", "x-studio-minutes": "meeting"}
    response = studio.c.post("/api/transcripts", headers=headers, content=bytes(1024))
    item = wait_tr(studio, response.json()["id"], {"done", "error"})
    assert [f["name"] for f in item["files"]] == ["minutes.md", "minutes.docx"]
    output = run(studio, "minutes", ("report.txt", "Решили одобрить. Срок 10 марта.".encode()), mark="draft").json()
    with ZipFile(BytesIO(base64.b64decode(output["files"][1]["data"]))) as doc:
        assert "Черновик" in doc.read("word/header1.xml").decode()
        assert "Срок 10 марта" in doc.read("word/document.xml").decode()


def test_python_action_requires_confirmation_and_fails_closed(studio, monkeypatch):
    import python_tool

    signin_as(studio)
    monkeypatch.delenv("STUDIO_PYTHON_IMAGE", raising=False)
    assert run(studio, "python", ("main.py", b"pass"), confirmed=True).status_code == 422
    with pytest.raises(ValueError):
        python_tool.decode(b'[0,"","",[["../input","Xw=="]]]')
    monkeypatch.setattr(python_tool, "command", lambda *args: pytest.fail("unconfirmed execution"))
    assert run(studio, "python", ("main.py", b"pass")).status_code == 422


def test_archive_worker_streams_and_refuses_unsafe_or_oversized_members(tmp_path):
    import media_unpack
    from zipfile import ZipFile

    source = tmp_path / "input.zip"
    dest = tmp_path / "result"
    dest.mkdir()
    with ZipFile(source, "w") as archive:
        archive.writestr("a/b.txt", b"test")
    media_unpack.unpack(source, dest, max_files=1, budget=4, reserve=0)
    assert (dest / "a/b.txt").read_bytes() == b"test"
    for entry in ("../escape.txt", "a/.hidden", "one.txt"):
        with ZipFile(source, "w") as archive:
            archive.writestr(entry, b"text")
        with pytest.raises(ValueError):
            media_unpack.unpack(source, dest, max_files=10, budget=3 if entry == "one.txt" else 10, reserve=0)
    assert not (tmp_path / "escape.txt").exists()


def test_project_resume_rechecks_content_and_does_not_replace(studio):
    import hashlib
    import chat_project_files

    uid = signin_as(studio)
    url = f"/api/chat-projects/inbox-{uid}/files/upload"
    one, last = b"x"*chat_project_files.BLOCK, b"end"
    size = len(one)+len(last)
    sha = hashlib.sha256(hashlib.sha256(one).digest()+hashlib.sha256(last).digest()).hexdigest()

    def send(start, part):
        return studio.c.post(url, content=part, headers={"x-studio-name": "x.txt",
            "x-studio-upload-checksum": sha, "content-range": f"bytes {start}-{start+len(part)-1}/{size}"})

    assert send(0, one).json() == {"done": False, "size": len(one)}
    assert send(0, b"z"*len(one)).status_code == 409
    assert send(len(one), b"bad").status_code == 409
    assert send(0, one).status_code == 201
    assert send(0, one).json()["size"] == len(one)
    completed = send(len(one), last).json()
    assert completed["done"] and completed["size"] == size
    assert uid not in chat_project_files.PARTIAL
    assert studio.c.post(url, content=b"other", headers={"x-studio-name": "x.txt"}).status_code == 409


def test_subtitles_cache_duplicate_cues_and_apply_individual_reading_limits(studio):
    from test_translate import add_gateway, start_file, wait_row

    add_gateway(studio)
    studio.gw.chat_script = [["В настоящее время"]]
    data = b"1\n00:00:00,000 --> 00:00:00,500\nNow\n\n2\n00:00:02,000 --> 00:00:05,000\nNow\n"
    tid = start_file(studio, "test.srt", data)
    assert wait_row(studio, tid)["state"] == "done"
    result = studio.c.get(f"/api/translate/{tid}/export?format=layout").content.decode()
    assert "Сейчас" in result and "В настоящее время" in result


def test_djvu_copies_existing_text_to_corresponding_pdf_pages(studio, monkeypatch):
    from test_documents import pdf
    import office_preview
    import documents

    signin_as(studio)
    async def convert(raw, suffix, target):
        assert suffix == ".djvu"
        if target == ".txt":
            return b"Hello\fWorld\f"
        assert target == ".images.pdf"
        return pdf("", "")

    monkeypatch.setattr(office_preview, "convert", convert)
    result = run(studio, "convert", ("source.djv", b"sample"), target="pdf")
    assert result.status_code == 200 and documents.pdf_page_texts(result.content) == ["Hello", "World"]
    assert "2 стр." in run(studio, "extract", ("source.djvu", b"sample")).json()["text"]


def test_extended_image_sizes_use_configured_api_mapping(studio, monkeypatch):
    from conftest import add_gateway
    from test_images import cloud_photo, start, wait_state
    from test_images import PNG_REAL
    import base64

    add_gateway(studio)
    cid = cloud_photo(studio, monkeypatch)
    options = {"image_sizes": {"1216x832": "1344x768", "1024x1024": "1280x1280"}}
    response = studio.c.put(f"/api/sections/photo/links/{cid}/model-options", json={
        "model": "gpt-image-1", "options": options})
    assert response.status_code == 200

    seen = []
    async def reply(request):
        import json
        seen.append(json.loads(request.content)["size"])
        return httpx.Response(200, json={"data": [{"b64_json": base64.b64encode(PNG_REAL).decode()}]})

    studio.gw.on["/v1/images/generations"] = reply
    for size in ("square", "landscape"):
        wait_state(studio, start(studio, model="gpt-image-1", connection_id=cid, size=size).json()["id"], {"done"})
    assert seen == ["1280x1280", "1344x768"]


def test_video_refinement_only_changes_gateway_prompt_and_first_frame(studio):
    from io import BytesIO
    from PIL import Image
    from conftest import add_gateway
    from test_videos import create_video

    add_gateway(studio)
    response = create_video(studio, orientation="portrait", refine_motion="true", prompt="Pan slowly.")
    assert response.status_code == 201
    fields, image, _ = studio.gw.video_forms[0]
    assert fields["prompt"].startswith("Pan slowly.") and "vertical" in fields["prompt"]
    assert "refine_motion" not in fields and "orientation" not in fields
    assert Image.open(BytesIO(image)).size == (720, 1280)


def test_common_deadlines_are_separate_and_admin_only(studio, monkeypatch):
    from test_knowledge import upload
    member = make_user(studio, "member")
    make_user(studio, "manager", is_admin=True)
    signin(studio, "manager")
    kb = studio.c.post("/api/admin/knowledge/bases", json={"name": "Shared"}).json()["id"]
    doc = upload(studio, kb, "plan.txt", "Срок 11.01.2026 Ответственный: Отдел", prefix="/api/admin/knowledge/bases")
    group = studio.c.post("/api/admin/groups", json={"name": "Readers"}).json()["id"]
    studio.c.put(f"/api/admin/groups/{group}/members", json={"user_ids": [member]})
    studio.c.put(f"/api/admin/knowledge/bases/{kb}/access", json={"groups": [group]})
    path = "/api/knowledge/records"
    query = {"mode": "deadlines", "shared": True}
    row, = studio.c.post(path, json=query).json()["items"]
    url = f"/api/knowledge/documents/{doc['id']}/deadline"
    mark = {"shared": True, "key": row["key"], "done": True}
    import knowledge_records
    with monkeypatch.context() as patch:
        patch.setattr(knowledge_records, "contents", lambda *args: pytest.fail("Повторное чтение документа"))
        assert studio.c.put(url, json=mark).status_code == 200
    assert studio.c.put(url, json=dict(mark, key="a" * 64)).status_code == 404
    signin(studio, "member")
    result = studio.c.post(path, json=query).json()
    assert result["items"][0]["done"] and not result["may_mark_shared"]
    assert not studio.c.post(path, json={"mode": "deadlines"}).json()["items"][0]["done"]
    assert studio.c.put(url, json=dict(mark, done=False)).status_code == 403


def test_torrent_result_is_limited_to_public_search_and_active_web(studio, monkeypatch):
    from conftest import add_gateway
    from test_chat import new_chat, messages, sse, turn
    from test_chat_web import call, patch
    import library_search
    import web_page

    add_gateway(studio)
    cid = new_chat(studio)
    uid = studio.c.get("/api/me").json()["id"]
    code = library_search.remember(uid, [{"torrent": "https://example.test/one.torrent"}, {"private": True}])
    calls = []

    async def fetch(url, *, torrent=False):
        assert torrent
        calls.append(url)
        return b"d4:infod4:name3:oneee", "application/x-bittorrent", None
    monkeypatch.setattr(web_page, "_fetch", fetch)

    def invoke(n):
        studio.gw.chat_script = [{"tool_calls": [call("torrent_file", search_id=code, row=n)]}, ["OK"]]
        assert sse(turn(studio, cid, f"torrent_file {code} {n}"))[-1][0] == "done"
        return messages(studio, cid)[-1]
    assert invoke(1)["tools"][0]["error"] and not calls
    patch(studio, cid, web=True)
    assert invoke(2)["tools"][0]["error"] and not calls
    assert invoke(1)["attachments"][0]["name"] == "download.torrent"
    assert calls == ["https://example.test/one.torrent"]


def test_download_resume_keeps_only_owner_matching_pieces_and_records(tmp_path):
    import media_worker
    import media_spool
    import media_options
    import media_library

    previous = tmp_path / ("a"*32)
    target = tmp_path / ("b"*32)
    (previous / "partial").mkdir(parents=True)
    (previous / "partial" / "part.mp4.part").write_bytes(b"partial")
    (previous / "partial" / "other.txt").write_bytes(b"private")
    (target / "output").mkdir(parents=True)
    (target / "run").mkdir()
    options = media_options.Download(urls=["https://example.test/list"], reuse=True).model_dump()
    old = {"owner": 1, "kind": "download", "download": options, "created": 10}
    media_spool.write(previous / "job.json", old)
    media_spool.write(previous / "status.json", {"state": "failed"})
    job = dict(old, owner=2, previous=previous.name)
    media_worker.download_archives(target, job, {})
    assert not list((target / "output").iterdir())
    job.update(owner=1, download=dict(options, quality="audio"))
    media_worker.download_archives(target, job, {})
    assert not list((target / "output").iterdir())
    job["download"] = options
    (previous / "output").mkdir()
    (previous / "output" / "item.mp4").write_bytes(b"data")
    media_library.publish(previous, old, ["item.mp4"])
    asset, = media_spool.read(previous / "assets.json")
    media_spool.write(previous / "downloaded.json", [[0, "portal example", asset]])
    archives = media_worker.download_archives(target, job, media_library.read(tmp_path, 1))
    assert 0 in archives and (target / "output" / "part.mp4.part").read_bytes() == b"partial"
    assert not (target / "output" / "other.txt").exists()


def test_operation_limits_are_checked_server_side(monkeypatch):
    from fastapi import HTTPException
    import media_options
    import media_workbench

    opts = media_options.Download(urls=["https://example.test/playlist"], playlist_items="1-5,8").model_dump()
    monkeypatch.setenv("STUDIO_PLAYLIST_CONFIRM_ITEMS", "6")
    with pytest.raises(HTTPException) as exc:
        media_workbench.limits(opts, False)
    assert exc.value.detail["code"] == "media_confirm"
    media_workbench.limits(opts, True)
    monkeypatch.setenv("STUDIO_PLAYLIST_MAX_ITEMS", "5")
    with pytest.raises(HTTPException) as exc:
        media_workbench.limits(opts, True)
    assert exc.value.status_code == 422


def test_site_metadata_does_not_publish_urls_or_tokens():
    import media_metadata

    result = media_metadata.summary({"title": "Sample", "formats": [{"height": 720, "url": "private"}],
                "subtitles": {"en": []}, "automatic_captions": {"ru": [{"url": "private?tlang=ru"}]}})
    assert result["quality"] == [720] and result["subtitles"] == ["en"]
    assert result["translated"] == ["ru"] and "private" not in repr(result)


def test_translation_by_path_requires_ownership_and_excludes_protected_sources(studio, monkeypatch):
    import chat_project_files
    uid = signin_as(studio)
    url = f"/api/chat-projects/inbox-{uid}/files"
    folder = studio.c.post(url+"/folders", json={"name": "folder"}).json()["id"]
    headers = {"x-studio-name": "notes.txt", "x-studio-folder": folder}
    assert studio.c.post(url+"/upload", headers=headers, content=b"test").status_code == 201
    query = {"path": "folder/notes.txt"}
    assert studio.c.post(url+"/translation-source", json=query).content == b"test"
    assert studio.c.post(url+"/translation-source", json={"path": "notes.txt"}).status_code == 404
    monkeypatch.setattr(chat_project_files, "protected_media", lambda *_: True)
    assert studio.c.post(url+"/translation-source", json=query).status_code == 409
    make_user(studio, "other")
    signin(studio, "other")
    assert studio.c.post(url+"/translation-source", json=query).status_code == 404


def test_book_file_links_are_scoped_to_user_and_permitted_hosts(studio, monkeypatch):
    import asyncio
    import library_search as lib
    import json

    monkeypatch.setenv("STUDIO_BOOK_ZLIB_ACCOUNTS", json.dumps({"10": {"userid": "12", "key": "test-key"}}))
    monkeypatch.setenv("STUDIO_BOOK_ZLIB_URL", "https://books.example.test")
    monkeypatch.setenv("STUDIO_BOOK_ZLIB_FILES", "files.example.test")
    monkeypatch.setenv("STUDIO_BOOK_LIBGEN_URL", "https://index.example.test")
    assert lib.zlib_user(10) and not lib.zlib_user(11)
    for url in ("http://books.example.test/file", "https://private.example.test/file",
                "https://user@books.example.test/file",
                "/files/%2e%2e/book", "/files/x%5cname"):
        with pytest.raises(ValueError):
            lib.file_route("zlib", url)

    async def request(service, route, **kwargs):
        if route == "/ads.php":
            return ('<html><body><a href="/get.php?md5=' + "a"*32 + '">file</a></body></html>').encode()
        if route.startswith("/eapi"):
            assert kwargs["cookie"] == lib.zlib_user(10)
            return b'{"success":1,"file":{"downloadLink":"https://files.example.test/book.pdf"}}'
        assert kwargs["download"] and not kwargs.get("cookie")
        return b"%PDF-checked"
    monkeypatch.setattr(lib, "request", request)
    for source, key in (("zlib", "/book/10/abc"), ("libgen", "a"*32)):
        code = lib.remember(10, [dict(source=source, _file=key, format="pdf", url=lib.origin(source)+"/book")])
        assert asyncio.run(lib.download(10, code, 1)) == ("pdf", b"%PDF-checked")


def test_reference_proxy_modes_do_not_retry_access_denials(studio, monkeypatch):
    import reference_routes
    import upstream

    signin_as(studio)
    seen = []
    code = [403]
    def direct(request):
        seen.append("direct")
        if not code[0]:
            raise httpx.ConnectTimeout("test")
        return httpx.Response(code[0], json={})

    def proxy(request):
        seen.append("proxy")
        return httpx.Response(200, json={"results": []})

    client = httpx.AsyncClient
    monkeypatch.setattr(state, "HTTP", client(transport=httpx.MockTransport(direct)))
    monkeypatch.setattr(upstream, "allowlist", lambda: {"relay.example.test:443"})
    monkeypatch.setenv("STUDIO_ROUTE_GUTENBERG", "fallback")
    monkeypatch.setenv("STUDIO_SERVICES_PROXY", "https://relay.example.test")
    monkeypatch.setattr(reference_routes.httpx, "AsyncClient",
                        lambda **opts: client(transport=httpx.MockTransport(proxy)))
    url = TOOLS+"/reference/books"
    assert studio.c.post(url, json={"query":"Book"}).status_code == 502 and seen == ["direct"]
    code[0] = 0
    assert studio.c.post(url, json={"query":"Book"}).status_code == 200 and seen[-2:] == ["direct", "proxy"]
    monkeypatch.setenv("STUDIO_ROUTE_GUTENBERG", "proxy")
    seen.clear()
    assert studio.c.post(url, json={"query":"Book"}).status_code == 200 and seen == ["proxy"]
    monkeypatch.setenv("STUDIO_SERVICES_PROXY", "https://forbidden.example.test")
    assert studio.c.post(url, json={"query":"Book"}).status_code == 502 and seen == ["proxy"]


def test_downloader_refresh_only_retries_extraction_on_changed_build(monkeypatch):
    import asyncio
    import web
    import ytdlp_versions

    builds = iter(["old", "new", "new"])
    monkeypatch.setattr(ytdlp_versions, "active", lambda default, **kwargs: next(builds))
    calls = []

    async def run(command, timeout):
        calls.append(command[0])
        if len(calls) == 1:
            return 1, b"", b"ERROR: Unable to extract"
        return 0, b"success", b""

    monkeypatch.setattr(web, "RUN", run)
    assert asyncio.run(web._yt(["yt-dlp", "-J"]))[1] == b"success"
    assert calls == ["old", "new"]
    assert asyncio.run(web._yt(["yt-dlp", "-J"]))[0] == 0
    assert calls == ["old", "new", "new"]


def test_history_text_is_a_snapshot_never_returns_a_protected_or_other_users_text(studio):
    from test_jobs import transcript
    uid = signin_as(studio)
    transcript(uid, "history", "done", finished=1800000000)
    state.DB.execute("UPDATE transcripts SET text=? WHERE id='history'", ("z"*9000,))
    path = "/api/jobs/history"
    before = studio.c.post(path, json={"id": "history"}).json()["items"][0]
    assert before["result_text"] == "z"*9000
    assert "result_text" not in studio.c.post(path, json={}).json()["items"][0]
    state.DB.execute("UPDATE transcripts SET text='changed',mcp_source=? WHERE id='history'", ('{"protected":true}',))
    assert "result_text" not in studio.c.post(path, json={"id": "history"}).json()["items"][0]
    assert before["result_text"] == "z"*9000
    make_user(studio, "other")
    signin(studio, "other")
    assert not studio.c.post(path, json={"id": "history"}).json()["items"]


def test_project_retention_is_opt_in_revokes_links_and_resets_on_restore(studio):
    import clock
    uid = signin_as(studio)
    url = f"/api/chat-projects/inbox-{uid}/files"
    item = studio.c.post(url+"/upload", headers={"x-studio-name": "note.txt"}, content=b"test").json()["id"]
    link = studio.c.post("/api/my-files/project-links", json={"item": item, "audience": "public", "hours": 72}).json()
    token = {"token": link["url"].split("#")[1]}
    assert studio.c.post("/f/open", json=token | {"item": item}).status_code == 204
    path = f"{url}/{item}/retention"
    assert studio.c.post(path, json={"days":1}).json()["expires_at"] == clock.NOW()+86400
    copy = studio.c.post(path, json={"permanent_copy": True}).json()["id"]
    studio.clock[0] += 86401
    signin(studio, "tools")
    assert studio.c.post("/f/open", json=token | {"item": item}).status_code == 404
    assert studio.c.get(f"{url}/content/{item}").status_code == 404
    assert studio.c.get(f"{url}/content/{copy}").content == b"test"
    archived, = studio.c.get(url+"/trash").json()["items"]
    restored = studio.c.post(f"{url}/trash/{archived['id']}/restore").json()["id"]
    expiry = {row["id"]: row.get("expires_at") for row in studio.c.get(url).json()["entries"]}
    assert expiry[restored] == clock.NOW()+86400 and expiry[copy] is None
    assert studio.c.post(f"{url}/{restored}/retention", json={"days":0}).json()["expires_at"] is None


def test_prompt_revisions_validate_variables_and_only_publish_user_facing_templates(studio, tmp_path, monkeypatch):
    import prompt_catalog
    import translate_text

    signin_as(studio)
    monkeypatch.setenv("STUDIO_PROMPT_DIR", str(tmp_path))
    assert len(prompt_catalog.RULES) == 14
    for template in ("Missing", "{lang.foo}", "{lang[0]}", "{lang!r}", "{lang:99999}"):
        with pytest.raises(ValueError):
            prompt_catalog.save("translate_text", template)
    template = "Translate to {lang}\n## [off] Internal\nhidden\n## Style\nKeep dates."
    first = prompt_catalog.save("translate_text", template)
    assert "Keep dates." in translate_text.system_prompt("en", "ru")
    assert "hidden" not in translate_text.system_prompt("en", "ru")
    prompt_catalog.save("translate_text", None)
    assert "Keep dates." not in translate_text.system_prompt("en", "ru")
    prompt_catalog.save("translate_text", prompt_catalog.read("translate_text", first))
    assert len(prompt_catalog.versions("translate_text")) == 3
    prompt_catalog.save("image_prompt", "Visible instruction")
    assert studio.c.get("/api/me").json()["tool_prompts"] == {"image_prompt": "Visible instruction"}
