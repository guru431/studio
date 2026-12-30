"""Распознавание сканов (app/ocr.py): страницы по порядку указанием cleaner, отказ страницы — не
отказ документа, ожидание карты, отмена после ответа страницы и освобождение слота ocr последним
документом студии, очередь пользователя, перезапуск; имя файла и текст — не в журнал."""
import asyncio
import base64
import io
import json
import logging
import time
import unicodedata
import zipfile
from urllib.parse import quote
from xml.etree import ElementTree

import httpx
import pytest
from fastapi import HTTPException
from PIL import Image, ImageChops, ImageDraw, ImageFont

import clock
import connections
import documents
import exports
import history
import media
import ocr
import ocr_quality
import ocr_render
import operations
import state
from conftest import add_gateway, make_user, signin
from scans import photo, scan_pdf

W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"

NAME = "Договор аренды.pdf"
TEXT = "# Договор\n\nТекст страницы."


@pytest.fixture(autouse=True)
def small_pages(monkeypatch):
    """Рендер мелкий — быстрый; предел 2200 сверяет test_ocr_render."""
    monkeypatch.setattr(ocr_render, "MAX_SIDE", 300)


def answer(content, finish="stop"):
    return {"choices": [{"message": {"content": content}, "finish_reason": finish}]}


def gateway_user(s):
    cid = add_gateway(s)
    uid = state.DB.execute("SELECT user_id FROM connections WHERE id = ?", (cid,)).fetchone()[0]
    return uid, connections.get(uid, cid)


def pdf_scan(s, uid, conn, *pages, name=NAME, kick=True, origin="section", attachment_id=None, layer=None):
    """Документ из PDF: страницы `layer` (номер → текст) — из текстового слоя, остальные ждут."""
    layer = layer or {}

    async def go():
        source = await media.save_async(uid, scan_pdf(*pages), "application/pdf", name)
        rows = [{"n": n, "state": "layer", "media_id": None, "text": layer[n]} if n in layer else
                {"n": n, "state": "waiting", "media_id": None, "text": None} for n in range(1, len(pages) + 1)]
        sid = ocr.create(uid, conn, "hunyuan-ocr", name, origin=origin, source_media_id=source, pages=rows,
                         attachment_id=attachment_id)
        if kick:
            ocr.kick(uid)
        return sid
    return s.c.portal.call(go)


def on_loop(s, fn, *args):
    return s.c.portal.call(fn, *args)


def scan_row(s, sid):
    return on_loop(s, lambda: state.DB.execute("SELECT * FROM scans WHERE id = ?", (sid,)).fetchone())


def page_rows(s, sid):
    return on_loop(s, lambda: [dict(r) for r in state.DB.execute(
        "SELECT * FROM scan_pages WHERE scan_id = ? ORDER BY n", (sid,))])


def wait_until(s, cond, limit=3000):
    for _ in range(limit):
        if on_loop(s, cond):
            return
        s.c.portal.call(asyncio.sleep, 0.001)
    raise AssertionError("не дождались")


def wait_scan(s, sid, states=ocr.TERMINAL):
    wait_until(s, lambda: (r := state.DB.execute("SELECT state FROM scans WHERE id = ?", (sid,)).fetchone())
               is not None and r["state"] in states)
    return scan_row(s, sid)


def paths(s) -> list:
    return [r.url.path for r in s.gw.requests]


def ocr_releases(s) -> int:
    return sum(1 for model, _ in s.gw.releases if model is None)


def test_pages_are_recognized_in_order_with_the_cleaner_prompt(studio, caplog):
    caplog.set_level(logging.DEBUG)
    uid, conn = gateway_user(studio)
    sid = pdf_scan(studio, uid, conn, "ink", "ink")
    row = wait_scan(studio, sid)
    assert (row["state"], row["pages"], row["done_pages"]) == ("done", 2, 2)
    assert row["text"] == f"{TEXT}\n\n{TEXT}"
    pages = page_rows(studio, sid)
    assert [(p["n"], p["state"], p["text"]) for p in pages] == [(1, "done", TEXT), (2, "done", TEXT)]
    names = on_loop(studio, lambda: [state.DB.execute("SELECT mime, download_name FROM media WHERE id = ?",
                                                      (p["media_id"],)).fetchone()[:] for p in pages])
    assert names == [("image/png", "Договор аренды-1.png"), ("image/png", "Договор аренды-2.png")]

    body = json.loads(studio.gw.ocr_requests[0].content)
    assert body["model"] == "tencent/HunyuanOCR" and body["max_tokens"] == 16384 and body["temperature"] == 0
    assert body["messages"][0] == {"role": "system", "content": ""}
    image, prompt = body["messages"][1]["content"]
    assert image["type"] == "image_url" and image["image_url"]["url"].startswith("data:image/png;base64,")
    assert prompt == {"type": "text", "text": ocr.PROMPT}
    assert ocr.PROMPT.startswith("Extract all information from the document image and represent it as Markdown.\n")
    assert studio.gw.ocr_requests[0].extensions["timeout"]["read"] == ocr.PAGE_TIMEOUT_SEC

    sent = paths(studio)
    first = sent.index("/pages/ocr")
    assert {"/slot/images/release", "/slot/images/descriptions/release"} <= set(sent[:first])
    assert sent[first:] == ["/pages/ocr", "/pages/ocr", "/pages/ocr-release"]
    assert json.loads(studio.gw.requests[-1].content) == {}
    assert NAME not in caplog.text and "Договор" not in caplog.text and "Текст страницы" not in caplog.text
    assert ocr.JOBS == {}


def test_recognized_text_is_composed_to_nfc_for_the_search(studio):
    """Итог страницы — в NFC: разложенное «й» FTS5 сводит к «и», и «Чайковский» не нашёлся бы."""
    uid, conn = gateway_user(studio)
    studio.gw.ocr_reply = answer(unicodedata.normalize("NFD", "Чайковский"))
    row = wait_scan(studio, pdf_scan(studio, uid, conn, "ink"))
    assert row["text"] == "Чайковский" and page_rows(studio, row["id"])[0]["text"] == "Чайковский"


def test_truncated_empty_and_layout_only_pages_fail_alone(studio):
    uid, conn = gateway_user(studio)
    studio.gw.ocr_replies = [(200, answer("Обрывок", "length")), (200, answer("  ")),
                             (200, answer('[{"layout_type":"text","bbox":[1,2,3,4]}]'))]
    row = wait_scan(studio, pdf_scan(studio, uid, conn, "ink", "ink", "ink", "ink"))
    assert row["state"] == "done" and row["done_pages"] == 4 and row["text"] == TEXT
    assert [(p["state"], p["detail"]) for p in page_rows(studio, row["id"])] == [
        ("failed", "ответ модели обрезан — страница слишком плотная"),
        ("failed", "на странице не найден текст"),
        ("failed", "модель вернула разметку без текста"),
        ("done", None)]


def test_scan_recovers_a_dense_faded_page_without_changing_engines(studio, monkeypatch):
    monkeypatch.setattr(ocr_render, "MAX_SIDE", 800)
    gateway_user(studio)
    image = Image.new("RGB", (650, 800), (232,) * 3)
    draw = ImageDraw.Draw(image)
    font = ImageFont.load_default(size=13)
    for y in range(35, 745, 28):
        for x in range(40, 610, 13):
            draw.text((x, y), "A", font=font, fill=(145,) * 3)
    pdf = io.BytesIO()
    image.save(pdf, "PDF")
    initial = "# Договор\n\nСумма к оплате: 12 345,67 руб."
    extra = "\n\n".join(["Условия оплаты приведены в приложении к договору."] * 12)
    complete = f"{initial}\n\n{extra}"
    studio.gw.ocr_replies = [(200, answer(initial)), (200, answer(f"```markdown\n{complete}\n```"))]
    r = post_files(studio, [("faded.pdf", pdf.getvalue())])
    assert r.status_code == 202
    sid = r.json()["id"]
    row = wait_scan(studio, sid)
    assert row["text"] == complete
    page, = page_rows(studio, sid)
    assert (page["n"], page["state"], page["detail"]) == (1, "done", None)
    first, second = [json.loads(r.content) for r in studio.gw.ocr_requests]
    assert first["model"] == second["model"] == "tencent/HunyuanOCR"
    image_floors = []
    for body, prompt in zip((first, second), (ocr.PROMPT, ocr.RETRY_PROMPT)):
        image_content, instruction = body["messages"][1]["content"]
        payload = base64.b64decode(image_content["image_url"]["url"].split(",", 1)[1])
        with Image.open(io.BytesIO(payload)) as raster:
            assert raster.height == 800
            image_floors.append(raster.getextrema()[0][0])
        assert instruction["text"] == prompt
    assert image_floors[0] > 0 and image_floors[1] == 0


def test_scan_keeps_suspect_text_if_a_second_read_changes_requisites(studio, monkeypatch):
    uid, conn = gateway_user(studio)
    monkeypatch.setattr(ocr_render, "estimate_glyphs", lambda _: 550)
    original = "Сумма к оплате 10000 руб."
    changed = "Сумма к оплате 90000 руб.\n\n" + "Примечание об условиях оплаты. " * 20
    studio.gw.ocr_replies = [(200, answer(original)), (200, answer(changed))]
    row = wait_scan(studio, pdf_scan(studio, uid, conn, "ink"))
    assert row["text"] == original
    page, = page_rows(studio, row["id"])
    assert page["detail"] == ocr_quality.SHORT
    attachment = on_loop(studio, ocr.attachment_text, row["id"])
    assert original in attachment and ocr_quality.SHORT in attachment
    assert len(studio.gw.ocr_requests) == 2


def test_scan_crosschecks_repeated_lines_and_keeps_the_original_for_restore(studio):
    uid, conn = gateway_user(studio)
    mixed = "Укажите ваш пoчтовый адрес."
    verified = "Укажите ваш почтовый адрес."
    protected = "Серия AB002, e-mail pочта@example.com."
    draft = f"{mixed}\n\n{protected}"
    studio.gw.ocr_replies = [(200, answer(draft)), (200, answer(verified)), (200, answer(verified))]
    row = wait_scan(studio, pdf_scan(studio, uid, conn, "ink", "ink", "ink"))
    sid = row["id"]
    page = page_rows(studio, sid)[0]
    assert page["text"] == f"{verified}\n\n{protected}" and page["recognized"] == draft
    assert len(studio.gw.ocr_requests) == 3
    response = studio.c.delete(f"/api/ocr/{sid}/pages/1/edit")
    assert response.status_code == 200
    page = response.json()["pages"][0]
    assert page["text"] == draft and not page["edited"] and page["detail"] == ocr_quality.CHECK_TEXT


def test_scan_verifies_a_same_script_typo_in_the_heading_against_the_top_of_the_page(studio):
    uid, conn = gateway_user(studio)
    draft = "# СЛУЖЕА БЕЗОПАСНОСТИ РОССИЙСКОЙ ФЕДЕРАЦИИ\n\nИсходящий № 123 от 05.03.2026."
    crop = "ФЕДЕРАЛЬНАЯ\nСЛУЖБА БЕЗОПАСНОСТИ\nРОССИЙСКОЙ ФЕДЕРАЦИИ\n\nИсходящий № 923 от 06.03.2026."
    studio.gw.ocr_replies = [(200, answer(draft)), (200, answer(crop)), (200, answer(draft))]
    row = wait_scan(studio, pdf_scan(studio, uid, conn, "ink", "ink"))
    fixed = draft.replace("СЛУЖЕА", "СЛУЖБА")
    assert row["text"] == f"{fixed}\n\n{draft}"
    assert [p["recognized"] for p in page_rows(studio, row["id"])] == [draft, None]

    sizes = []
    for request in studio.gw.ocr_requests:
        data = json.loads(request.content)
        url = data["messages"][1]["content"][0]["image_url"]["url"]
        with Image.open(io.BytesIO(base64.b64decode(url.split(",", 1)[1]))) as image:
            sizes.append(image.size)
    assert len(sizes) == 3 and sizes[0] == sizes[2]
    assert sizes[1][0] >= sizes[0][0] and sizes[1][1] < sizes[0][1] // 2

    response = studio.c.delete(f"/api/ocr/{row['id']}/pages/1/edit")
    assert response.status_code == 200 and response.json()["pages"][0]["text"] == draft


def test_ocr_passes_level_raster_lines_to_the_engine_and_keeps_the_scan(studio, monkeypatch):
    monkeypatch.setattr(ocr_render, "MAX_SIDE", 850)
    gateway_user(studio)
    background = (220, 220, 220)
    image = Image.new("RGB", (700, 800), background)
    pen = ImageDraw.Draw(image)
    font = ImageFont.load_default(size=20)
    line = "Letter dated 06.03.2026 and registered as 12345."
    for y in range(130, 690, 42):
        pen.text((90, y), line, font=font, fill=(25, 25, 25))
    pen.rectangle((140, 740, 152, 752), fill="red")
    pen.rectangle((544, 740, 556, 752), fill="blue")
    tilted = image.rotate(5, expand=True, fillcolor=background)
    out = io.BytesIO()
    tilted.save(out, "PNG")
    studio.gw.ocr_reply = answer("\n\n".join([line] * 14))
    accepted = post_files(studio, [("scan.png", out.getvalue())])
    assert accepted.status_code == 202
    sid = accepted.json()["id"]
    assert wait_scan(studio, sid)["state"] == "done"
    args = json.loads(studio.gw.ocr_requests[0].content)
    url = args["messages"][1]["content"][0]["image_url"]["url"]

    def marker_difference(image):
        red, green, blue = image.split()
        mask = [0] * 80 + [255] * 176
        red_top = ImageChops.subtract(red, green).point(mask).getbbox()[1]
        blue_top = ImageChops.subtract(blue, green).point(mask).getbbox()[1]
        return abs(red_top - blue_top)

    with Image.open(io.BytesIO(base64.b64decode(url.split(",", 1)[1]))) as sent:
        assert marker_difference(tilted) > 30 and marker_difference(sent) <= 5
    page, = page_rows(studio, sid)
    assert studio.c.get(f"/api/media/{page['media_id']}").content == out.getvalue()


def test_s06_reads_the_heading_crop_via_ocr_ru(studio):
    gateway_user(studio)
    r = studio.c.post("/api/connections", json={"name": "s06", "kind": "openai", "s06": True,
                      "base_url": "http://10.77.1.15:4000", "token": studio.gw.TOKEN, "sections": ["ocr"]})
    assert r.status_code == 201
    cid = r.json()["id"]
    assert studio.c.put(f"/api/sections/ocr/links/{cid}", json={"models": ["ocr-ru"]}).status_code == 200
    draft = "СЛУЖЕА БЕЗОПАСНОСТИ\nРОССИЙСКОЙ ФЕДЕРАЦИИ № 12345"
    fixed = draft.replace("СЛУЖЕА", "СЛУЖБА")
    studio.gw.ocr_replies = [(200, {"markdown": draft}), (200, {"markdown": fixed})]
    r = studio.c.post("/api/ocr", files=[("file", ("scan.pdf", scan_pdf("ink"), "application/pdf"))],
                      headers={"X-Studio-Connection": str(cid), "X-Studio-Model": "ocr-ru"})
    assert r.status_code == 202
    row = wait_scan(studio, r.json()["id"])
    assert row["text"] == fixed and page_rows(studio, row["id"])[0]["recognized"] == draft
    bodies = [json.loads(req.content) for req in studio.gw.ocr_requests]
    assert len(bodies) == 2 and all(body.keys() == {"image", "model"} and body["model"] == "ocr-ru" for body in bodies)


def test_heading_stays_unchanged_with_conflicting_crop_reads():
    draft = "**СЛУЖЕА БЕЗОПАСНОСТИ РОССИЙСКОЙ ФЕДЕРАЦИИ**"
    alternate = draft.replace("СЛУЖЕА", "СЛУЖБА")
    start = ocr_quality.heading(draft)
    assert start is not None
    assert ocr_quality.correct_heading(draft, start, f"{alternate}\n\n{draft}") == draft
    assert ocr_quality.correct_heading(draft, start, alternate.replace("РОССИЙСКОЙ", "ДРУГОЙ")) == draft


def test_layout_code_fence_and_repeat_loop_are_reported_per_page(studio):
    uid, conn = gateway_user(studio)
    layout = '```json\n[{"layout_type":"text","bbox":[1,2,3,4]}]\n```'
    repeat = "\n\n".join(["Повтор одной и той же строки"] * 3) + "\n" + "Повтор одной и той же строки\n" * 8
    code = "```json\n{\"requisite\": \"A001\"}\n```"
    studio.gw.ocr_replies = [(200, answer(layout, "length")), (200, answer(repeat)), (200, answer(code))]
    row = wait_scan(studio, pdf_scan(studio, uid, conn, "ink", "ink", "ink"))
    assert row["text"] == code
    assert [p["detail"] for p in page_rows(studio, row["id"])] == [
        "модель вернула разметку без текста", ocr_quality.REPEAT, None]


def test_truncated_page_keeps_substantial_text_and_warns_the_reader(studio):
    uid, conn = gateway_user(studio)
    partial = (
        "Порядок оплаты приведён в приложении к договору.\n"
        "Стороны согласовали сроки поставки в отдельном документе.\n"
        "Общая сумма составляет 12345,67 рубля и включает стоимость доставки."
    )
    studio.gw.ocr_reply = answer(partial, "length")
    row = wait_scan(studio, pdf_scan(studio, uid, conn, "ink"))
    page, = page_rows(studio, row["id"])
    assert (page["state"], page["text"], page["detail"]) == ("done", partial, ocr_quality.TRUNCATED)
    response = studio.c.get(f"/api/ocr/{row['id']}/export?format=md")
    assert response.status_code == 200 and partial in response.text
    assert ocr_quality.TRUNCATED in on_loop(studio, ocr.attachment_text, row["id"])


def test_unreadable_page_fails_alone(studio, monkeypatch):
    """Страница, которую PDFium не нарисовал, и обрезанное фото — отказ своей страницы словами, а не
    документа (ревью M4)."""
    uid, conn = gateway_user(studio)
    real = ocr_render.render_page

    def render(data, index):
        if index == 1:
            raise ocr_render.ScanError(ocr_render.BROKEN)
        return real(data, index)
    monkeypatch.setattr(ocr_render, "render_page", render)
    row = wait_scan(studio, pdf_scan(studio, uid, conn, "ink", "ink"))
    assert row["state"] == "done" and row["done_pages"] == 2 and row["text"] == TEXT
    assert [(p["state"], p["detail"]) for p in page_rows(studio, row["id"])] == [
        ("done", None), ("failed", ocr.UNREADABLE)]

    async def go():
        good = await media.save_async(uid, photo(), "image/jpeg", "a.jpg")
        cut = await media.save_async(uid, photo()[:-200], "image/jpeg", "b.jpg")       # заголовок цел
        sid = ocr.create(uid, conn, "hunyuan-ocr", "a.jpg", origin="section", source_media_id=None,
                         pages=[{"n": 1, "state": "waiting", "media_id": cut, "text": None},
                                {"n": 2, "state": "waiting", "media_id": good, "text": None}])
        ocr.kick(uid)
        return sid
    row = wait_scan(studio, on_loop(studio, go))
    assert row["state"] == "done" and row["text"] == TEXT
    assert [(p["state"], p["detail"]) for p in page_rows(studio, row["id"])] == [
        ("failed", ocr.UNREADABLE), ("done", None)]


def test_cancel_while_the_card_is_freed_skips_the_page(studio, monkeypatch):
    """Отмена, пока освобождается карта (speech.free_card): страница в шлюз не уходит (ревью M5)."""
    uid, conn = gateway_user(studio)

    async def free(conn):
        for job in ocr.JOBS.values():
            job.cancel = True
    monkeypatch.setattr(ocr.speech, "free_card", free)
    row = wait_scan(studio, pdf_scan(studio, uid, conn, "ink"))
    assert row["state"] == "cancelled" and studio.gw.ocr_requests == []
    assert ocr_releases(studio) == 0 and ocr.LEASED == {}


def test_card_busy_waits_and_says_so(studio, monkeypatch):
    """Фото — страница как есть (PNG не сохраняется), карта занята — «жду карту · м:сс»."""
    uid, conn = gateway_user(studio)
    studio.gw.ocr_replies = [(503, {"error": "слот ocr не взят: no_capacity"})] * 3
    details, real = [], clock.SLEEP

    async def spy(seconds):
        details.extend(ocr.detail(j) for j in ocr.JOBS.values())
        await real(seconds)
    monkeypatch.setattr(clock, "SLEEP", spy)

    async def go():
        shot = await media.save_async(uid, photo(), "image/jpeg", "Скан.jpg")
        sid = ocr.create(uid, conn, "hunyuan-ocr", "Скан.jpg", origin="section", source_media_id=None,
                         pages=[{"n": 1, "state": "waiting", "media_id": shot, "text": None}])
        ocr.kick(uid)
        return sid, shot
    sid, shot = on_loop(studio, go)
    row = wait_scan(studio, sid)
    assert row["state"] == "done" and len(studio.gw.ocr_requests) == 4
    assert details and all(d.startswith("жду карту · ") for d in details) and "жду карту · 0:15" in details
    assert studio.sleeps.count(ocr.RETRY_SEC) == 3
    assert page_rows(studio, sid)[0]["media_id"] == shot
    assert on_loop(studio, lambda: state.DB.execute("SELECT count(*) FROM media").fetchone()[0]) == 1


def test_card_busy_too_long_is_an_error_in_words(studio, monkeypatch):
    uid, conn = gateway_user(studio)
    monkeypatch.setattr(ocr, "WAIT_MAX_SEC", 30)
    studio.gw.ocr_replies = [(503, {"error": "слот ocr не взят"})] * 10
    row = wait_scan(studio, pdf_scan(studio, uid, conn, "ink"))
    assert row["state"] == "error" and "карта занята" in row["detail"] and row["text"] is None


@pytest.mark.integration  # многостраничный PDF, запись и отмена: > 1 с под нагрузкой набора
def test_cancel_waits_for_the_page_and_releases(studio, caplog):
    """Отмена запрос страницы не обрывает: ответ дожидается и выбрасывается, вторая страница не
    запрашивается, слот ocr освобождается после ответа — 200, а не 409 занятого слота."""
    caplog.set_level(logging.INFO)
    uid, conn = gateway_user(studio)
    studio.gw.ocr_hold = True
    sid = pdf_scan(studio, uid, conn, "ink", "ink")
    wait_until(studio, lambda: len(studio.gw.ocr_requests) == 1)
    with pytest.raises(HTTPException) as e:
        on_loop(studio, ocr.request_cancel, uid + 1, sid)        # чужой документ
    assert e.value.status_code == 404
    assert on_loop(studio, ocr.request_cancel, uid, sid) == "cancelling"
    assert scan_row(studio, sid)["state"] == "cancelling"
    for _ in range(20):
        studio.c.portal.call(asyncio.sleep, 0.001)
    assert "/pages/ocr-release" not in paths(studio)
    studio.gw.ocr_hold = False
    row = wait_scan(studio, sid)
    assert (row["state"], row["detail"], row["text"]) == ("cancelled", "отменено", None)
    assert len(studio.gw.ocr_requests) == 1
    assert paths(studio)[-2:] == ["/pages/ocr", "/pages/ocr-release"] and ocr_releases(studio) == 1
    assert ocr.RETRY_SEC not in studio.sleeps and "release ответил 409" not in caplog.text
    assert [p["state"] for p in page_rows(studio, sid)] == ["waiting", "waiting"]   # ответ выброшен
    assert ocr.JOBS == {}


def test_release_waits_for_the_last_scan_of_the_studio(studio):
    uid_a, conn_a = gateway_user(studio)
    make_user(studio, "bob")
    signin(studio, "bob")
    uid_b, conn_b = gateway_user(studio)
    go = []
    studio.gw.ocr_hold = lambda request: request is studio.gw.ocr_requests[0] and not go
    sid_b = pdf_scan(studio, uid_b, conn_b, "ink")
    wait_until(studio, lambda: len(studio.gw.ocr_requests) == 1)
    sid_a = pdf_scan(studio, uid_a, conn_a, "ink")
    assert wait_scan(studio, sid_a)["state"] == "done"
    assert scan_row(studio, sid_b)["state"] == "working" and ocr_releases(studio) == 0
    go.append(True)
    assert wait_scan(studio, sid_b)["state"] == "done"
    assert ocr_releases(studio) == 1 and paths(studio)[-1] == "/pages/ocr-release"


def released(s):
    """release слота ocr дошёл до шлюза (он — после итога документа, отдельным запросом)."""
    wait_until(s, lambda: ocr_releases(s) >= 1)
    return ocr_releases(s)


def test_release_after_a_next_document_that_never_calls_the_gateway(studio):
    """Первый распознаётся, второй (только пустые страницы) ждёт: первый слот не освобождает (в очереди
    второй), второй шлюз не звал — release всё равно делает конец второго (ревью I1)."""
    uid, conn = gateway_user(studio)
    studio.gw.ocr_hold = True
    first = pdf_scan(studio, uid, conn, "ink")
    wait_until(studio, lambda: len(studio.gw.ocr_requests) == 1)
    second = pdf_scan(studio, uid, conn, "blank")
    studio.gw.ocr_hold = False
    assert wait_scan(studio, first)["state"] == "done"
    assert wait_scan(studio, second)["state"] == "done"
    assert released(studio) == 1 and ocr.LEASED == {}


def test_release_after_a_next_document_cancelled_before_its_first_page(studio, monkeypatch):
    """«Отменить» второго документа, пока рисуется его первая страница (до запроса к шлюзу)."""
    uid, conn = gateway_user(studio)
    studio.gw.ocr_hold = True
    first = pdf_scan(studio, uid, conn, "ink")
    wait_until(studio, lambda: len(studio.gw.ocr_requests) == 1)
    second = pdf_scan(studio, uid, conn, "ink")
    real = ocr_render.render_page

    def render(data, index):
        job = ocr.JOBS.get(second)
        if job is not None and job.stage != ocr.QUEUED:
            job.cancel = True                                     # нажали «Отменить» во время рендера
        return real(data, index)
    monkeypatch.setattr(ocr_render, "render_page", render)
    studio.gw.ocr_hold = False
    assert wait_scan(studio, first)["state"] == "done"
    assert wait_scan(studio, second)["state"] == "cancelled"
    assert released(studio) == 1 and ocr.LEASED == {}
    assert len(studio.gw.ocr_requests) == 1


def hold_releases(s, go: list):
    """release слота ocr ждёт, пока в `go` не появится True (не дольше 5 с), и отвечает 200; в `releases` —
    когда ответил."""
    async def release(request):
        deadline = time.monotonic() + 5
        while not go and time.monotonic() < deadline:
            await asyncio.sleep(0.001)
        s.gw.releases.append((None, request.headers.get("authorization")))
        return httpx.Response(200, json={"ok": True})
    s.gw.on["/pages/ocr-release"] = release


def leased_with_a_queued_document(s):
    """Документ Алисы распознан, ждёт документ Боба (его раннер не запущен): слот держим. → (uid, uid_b, ждущий)."""
    uid, conn = gateway_user(s)
    make_user(s, "bob")
    signin(s, "bob")
    uid_b, conn_b = gateway_user(s)
    s.gw.ocr_hold = True
    first = pdf_scan(s, uid, conn, "ink")
    wait_until(s, lambda: len(s.gw.ocr_requests) == 1)
    second = pdf_scan(s, uid_b, conn_b, "ink", kick=False)        # раннер Боба ещё не запущен
    s.gw.ocr_hold = False
    assert wait_scan(s, first)["state"] == "done"       # итог и решение о release — без await между ними
    assert ocr_releases(s) == 0 and ocr.LEASED != {}  # в студии ждёт документ — слот держим
    return uid, uid_b, second


def test_release_after_cancelling_the_last_queued_document(studio):
    """Чужой ждущий документ отменён, пока его раннер не взял его: release — от отмены (ревью I1), фоном —
    ответ отмены шлюза не ждёт; ход чата ждёт и его (idle), запись LEASED снимает прошедший release."""
    uid, uid_b, second = leased_with_a_queued_document(studio)
    go = []
    hold_releases(studio, go)
    assert on_loop(studio, ocr.request_cancel, uid_b, second) == "cancelled"
    assert ocr_releases(studio) == 0 and ocr.LEASED != {} and ocr.SETTLING
    assert not on_loop(studio, ocr.idle, uid) and not on_loop(studio, ocr.idle, uid_b)
    go.append(True)
    wait_until(studio, lambda: ocr.LEASED == {} and not ocr.SETTLING)
    assert ocr_releases(studio) == 1 and on_loop(studio, ocr.idle, uid_b)


def test_service_stop_ends_the_background_release(studio):
    uid, uid_b, second = leased_with_a_queued_document(studio)
    hold_releases(studio, [])
    assert on_loop(studio, ocr.request_cancel, uid_b, second) == "cancelled"
    tasks = set(ocr.SETTLING)
    assert tasks
    on_loop(studio, ocr.stop)
    assert all(t.cancelled() for t in tasks) and ocr_releases(studio) == 0


def test_failed_release_keeps_the_lease_for_the_next_document(studio):
    """release не прошёл — запись LEASED остаётся: её освобождает конец следующего документа, хоть он шлюз и
    не звал."""
    uid, conn = gateway_user(studio)
    codes = [500, 200]

    async def release(request):
        studio.gw.releases.append((None, request.headers.get("authorization")))
        return httpx.Response(codes.pop(0), json={})
    studio.gw.on["/pages/ocr-release"] = release
    assert wait_scan(studio, pdf_scan(studio, uid, conn, "ink"))["state"] == "done"
    wait_until(studio, lambda: not ocr.RUNNERS)
    assert ocr_releases(studio) == 1 and ocr.LEASED != {}
    assert wait_scan(studio, pdf_scan(studio, uid, conn, "blank"))["state"] == "done"
    wait_until(studio, lambda: not ocr.RUNNERS)
    assert ocr_releases(studio) == 2 and ocr.LEASED == {}


def test_release_keeps_the_lease_of_a_document_started_meanwhile(studio):
    """Пока шёл release конца документа Алисы, начался документ Боба и взял слот: прошедший release его
    запись не снимает — слот освободит конец документа Боба."""
    uid, conn = gateway_user(studio)
    make_user(studio, "bob")
    signin(studio, "bob")
    uid_b, conn_b = gateway_user(studio)
    go = []
    hold_releases(studio, go)
    first = pdf_scan(studio, uid, conn, "ink")
    assert wait_scan(studio, first)["state"] == "done"
    studio.gw.ocr_hold = True
    second = pdf_scan(studio, uid_b, conn_b, "ink")
    wait_until(studio, lambda: len(studio.gw.ocr_requests) == 2)
    go.append(True)
    wait_until(studio, lambda: ocr_releases(studio) == 1 and not ocr.RUNNERS.get(uid))
    assert list(ocr.LEASED) == [conn_b.base_url] and ocr.LEASED[conn_b.base_url] is conn_b
    studio.gw.ocr_hold = False
    assert wait_scan(studio, second)["state"] == "done"
    wait_until(studio, lambda: not ocr.RUNNERS)
    assert ocr_releases(studio) == 2 and ocr.LEASED == {}


def test_release_retry_stops_when_a_document_starts_meanwhile(studio, monkeypatch):
    """409 release конца документа Алисы, пауза перед повтором — за неё в студии появился документ Боба:
    повтора нет (он освободил бы слот посреди нового документа), запись LEASED — концу документа Боба."""
    uid, conn = gateway_user(studio)
    make_user(studio, "bob")
    signin(studio, "bob")
    uid_b, conn_b = gateway_user(studio)
    codes = [409, 200]

    async def release(request):
        studio.gw.releases.append((None, request.headers.get("authorization")))
        return httpx.Response(codes.pop(0), json={})
    studio.gw.on["/pages/ocr-release"] = release
    real, started = clock.SLEEP, []

    async def pause(seconds):
        if seconds == ocr.RETRY_SEC and not started:
            source = await media.save_async(uid_b, scan_pdf("ink"), "application/pdf", NAME)
            started.append(ocr.create(uid_b, conn_b, "hunyuan-ocr", NAME, origin="section", source_media_id=source,
                                      pages=[{"n": 1, "state": "waiting", "media_id": None, "text": None}]))
        await real(seconds)
    monkeypatch.setattr(clock, "SLEEP", pause)
    assert wait_scan(studio, pdf_scan(studio, uid, conn, "ink"))["state"] == "done"
    wait_until(studio, lambda: not ocr.RUNNERS and started)
    assert ocr_releases(studio) == 1 and ocr.LEASED != {}
    on_loop(studio, ocr.kick, uid_b)
    assert wait_scan(studio, started[0])["state"] == "done"
    wait_until(studio, lambda: not ocr.RUNNERS)
    assert ocr_releases(studio) == 2 and ocr.LEASED == {}
    assert [p for p in paths(studio) if p.startswith("/pages/")] == [
        "/pages/ocr", "/pages/ocr-release", "/pages/ocr", "/pages/ocr-release"]


def test_retry_page_recognizes_only_that_page_again(studio):
    """«Повторить страницу»: только эта `failed` — снова в очередь, PNG страницы — прежний (не рисуется и не
    сохраняется заново), итог документа — со всеми страницами."""
    uid, conn = gateway_user(studio)
    studio.gw.ocr_replies = [(200, answer("Обрывок", "length"))]
    sid = pdf_scan(studio, uid, conn, "ink", "ink")
    row = wait_scan(studio, sid)
    assert row["state"] == "done" and row["text"] == TEXT
    media_before = on_loop(studio, lambda: state.DB.execute("SELECT count(*) FROM media").fetchone()[0])
    assert studio.c.post(f"/api/ocr/{sid}/retry", json={"page": 2}).status_code == 409      # не failed
    r = studio.c.post(f"/api/ocr/{sid}/retry", json={"page": 1})
    assert r.status_code == 202 and r.json()["state"] in ocr.RUNNING
    row = wait_scan(studio, sid)
    assert (row["state"], row["done_pages"], row["text"]) == ("done", 2, f"{TEXT}\n\n{TEXT}")
    assert [(p["state"], p["detail"]) for p in page_rows(studio, sid)] == [("done", None), ("done", None)]
    assert len(studio.gw.ocr_requests) == 3
    assert on_loop(studio, lambda: state.DB.execute("SELECT count(*) FROM media").fetchone()[0]) == media_before
    assert studio.c.post(f"/api/ocr/{sid}/retry", json={}).json()["detail"]["code"] == "nothing"


def test_recognize_again_with_another_engine_makes_a_new_document(studio):
    """05:F11: «Распознать заново» с другим движком раздела (s06) — новый документ из тех же фото, все страницы
    заново; прежний остаётся, и его удаление файлов нового не уносит. Тот же движок — повтор на месте."""
    from fakes import TOKEN
    gw = add_gateway(studio)
    r = studio.c.post("/api/connections", json={"name": "s06", "kind": "openai", "s06": True,
                                                "base_url": "http://10.77.1.15:4000", "token": TOKEN, "sections": ["ocr"]})
    assert r.status_code == 201, r.text
    s06 = r.json()["id"]
    assert studio.c.put(f"/api/sections/ocr/links/{s06}", json={"models": ["ocr-ru"]}).status_code == 200
    studio.gw.ocr_reply = {"markdown": "Текст s06", **answer(TEXT)}
    sid = post_files(studio, [("a.jpg", photo()), ("b.png", photo("PNG"))]).json()["id"]
    first = wait_ocr(studio, sid, {"done"})
    assert (first["connection_id"], first["model"]) == (gw, "hunyuan-ocr")
    r = studio.c.post(f"/api/ocr/{sid}/retry", json={"connection_id": gw, "model": "hunyuan-ocr"})
    assert r.status_code == 409 and r.json()["detail"]["code"] == "nothing"
    r = studio.c.post(f"/api/ocr/{sid}/retry", json={"page": 1, "connection_id": s06, "model": "ocr-ru"})
    assert r.status_code == 422
    r = studio.c.post(f"/api/ocr/{sid}/retry", json={"connection_id": s06, "model": "ocr-ru"})
    assert r.status_code == 202, r.text
    new = r.json()["id"]
    assert new != sid and (r.json()["connection_id"], r.json()["model"], r.json()["name"]) == (s06, "ocr-ru", "a.jpg")
    second = wait_ocr(studio, new, {"done"})
    assert [p["text"] for p in second["pages"]] == ["Текст s06"] * 2
    assert [p["media_id"] for p in second["pages"]] == [p["media_id"] for p in first["pages"]]
    assert [p["text"] for p in studio.c.get(f"/api/ocr/{sid}").json()["pages"]] == [TEXT] * 2
    assert studio.c.delete(f"/api/ocr/{sid}").status_code == 204
    assert all(studio.c.get(f"/api/media/{p['media_id']}").status_code == 200 for p in second["pages"])


def test_failed_pages_of_a_done_document_are_counted_and_recognized_again(studio):
    """05:F6: «готово» с нераспознанными страницами — их число в ленте и в документе; «Распознать заново» у
    готового повторяет все такие страницы разом."""
    uid, conn = gateway_user(studio)
    cut = (200, answer("Обрывок", "length"))
    studio.gw.ocr_replies = [cut, (200, answer(TEXT)), cut]
    sid = pdf_scan(studio, uid, conn, "ink", "ink", "ink")
    assert wait_scan(studio, sid)["state"] == "done"
    assert studio.c.get(f"/api/ocr/{sid}").json()["failed_pages"] == 2
    assert studio.c.get("/api/ocr").json()["items"][0]["failed_pages"] == 2
    assert studio.c.post(f"/api/ocr/{sid}/retry", json={}).status_code == 202
    assert wait_scan(studio, sid)["state"] == "done"
    item = studio.c.get(f"/api/ocr/{sid}").json()
    assert item["failed_pages"] == 0 and [p["state"] for p in item["pages"]] == ["done"] * 3


@pytest.mark.parametrize("trouble", ["missing", "unreachable"])
@pytest.mark.integration
def test_retry_redraws_a_missing_page_but_not_one_on_an_unreachable_share(studio, monkeypatch, trouble):
    """Ревью R8: «Повторить страницу» рисует PNG заново, только если файла нет; шара не отвечает (OSError) —
    отказ документа словами, прежний PNG страницы не трогается и новый не сохраняется."""
    uid, conn = gateway_user(studio)
    studio.gw.ocr_replies = [(200, answer("Обрывок", "length"))]
    sid = pdf_scan(studio, uid, conn, "ink")
    assert wait_scan(studio, sid)["state"] == "done"
    (page,) = page_rows(studio, sid)
    old = page["media_id"]
    if trouble == "missing":
        media.path(uid, old).unlink()
    else:
        real = media.path

        class Unreachable:
            def read_bytes(self):
                raise OSError(5, "Input/output error")

        monkeypatch.setattr(media, "path", lambda u, m: Unreachable() if m == old else real(u, m))
    assert studio.c.post(f"/api/ocr/{sid}/retry", json={"page": 1}).status_code == 202
    row = wait_scan(studio, sid)
    (page,) = page_rows(studio, sid)
    media_ids = on_loop(studio, lambda: {r[0] for r in state.DB.execute("SELECT id FROM media")})
    if trouble == "missing":
        assert (row["state"], page["state"]) == ("done", "done")
        assert page["media_id"] != old and page["media_id"] in media_ids and old not in media_ids
    else:
        assert (row["state"], row["detail"]) == ("error", "хранилище недоступно")
        assert page["media_id"] == old and old in media_ids and len(media_ids) == 2      # PDF и прежний PNG
        assert len(studio.gw.ocr_requests) == 1


def test_retry_refuses_a_running_or_foreign_document(studio):
    uid, conn = gateway_user(studio)
    studio.gw.ocr_hold = True
    sid = pdf_scan(studio, uid, conn, "ink")
    try:
        wait_until(studio, lambda: len(studio.gw.ocr_requests) == 1)
        r = studio.c.post(f"/api/ocr/{sid}/retry", json={})
        assert r.status_code == 409 and r.json()["detail"]["code"] == "running"
    finally:
        studio.gw.ocr_hold = False
    wait_scan(studio, sid)
    make_user(studio, "bob")
    signin(studio, "bob")
    assert studio.c.post(f"/api/ocr/{sid}/retry", json={}).status_code == 404


def test_recognize_again_after_an_error_continues_the_waiting_pages(studio, monkeypatch):
    """Отказ документа (карта занята дольше срока) — «Распознать заново»: нераспознанные страницы снова в
    очереди, у документа из чата текст вложения пересобирается его итогом."""
    uid, conn = gateway_user(studio)
    monkeypatch.setattr(ocr, "WAIT_MAX_SEC", 30)
    studio.gw.ocr_replies = [(503, {"error": "занято"})] * 3
    att = on_loop(studio, lambda: state.DB.execute(
        "INSERT INTO attachments(id, user_id, kind, name, media_id, created) VALUES ('a1', ?, 'document', 'с.pdf', 'm', 0)"
        " RETURNING id", (uid,)).fetchone()[0])
    sid = pdf_scan(studio, uid, conn, "ink", origin="chat", attachment_id=att)
    assert wait_scan(studio, sid)["state"] == "error"
    assert on_loop(studio, lambda: state.DB.execute("SELECT text FROM attachments").fetchone()[0]).startswith(
        "[скан не распознан: карта занята")
    studio.gw.ocr_hold = True
    try:
        assert studio.c.post(f"/api/ocr/{sid}/retry", json={}).status_code == 202
        assert on_loop(studio, lambda: state.DB.execute("SELECT text FROM attachments").fetchone()[0]) is None
    finally:
        studio.gw.ocr_hold = False
    row = wait_scan(studio, sid)
    assert (row["state"], row["text"]) == ("done", TEXT)
    assert on_loop(studio, lambda: state.DB.execute("SELECT text FROM attachments").fetchone()[0]) == (
        f"Страница 1\n\n{TEXT}")


def test_queue_runs_one_at_a_time_and_caps_at_five(studio):
    uid, conn = gateway_user(studio)
    studio.gw.ocr_hold = True
    first = pdf_scan(studio, uid, conn, "ink")
    wait_until(studio, lambda: len(studio.gw.ocr_requests) == 1)
    queued = [pdf_scan(studio, uid, conn, "ink") for _ in range(ocr.QUEUE_MAX)]
    assert [scan_row(studio, q)["detail"] for q in queued] == ["в очереди"] * 5
    with pytest.raises(HTTPException) as e:
        pdf_scan(studio, uid, conn, "ink")
    assert e.value.status_code == 409 and e.value.detail["code"] == "busy"
    assert on_loop(studio, ocr.request_cancel, uid, queued[0]) == "cancelled"
    assert scan_row(studio, queued[0])["state"] == "cancelled"
    assert len(studio.gw.ocr_requests) == 1
    studio.gw.ocr_hold = False
    for sid in [first, *queued[1:]]:
        assert wait_scan(studio, sid)["state"] == "done"
    assert len(studio.gw.ocr_requests) == 5 and ocr_releases(studio) == 1
    assert ocr.JOBS == {} and ocr.RUNNERS == {}


def test_blank_pages_skip_the_gateway(studio):
    uid, conn = gateway_user(studio)
    row = wait_scan(studio, pdf_scan(studio, uid, conn, "blank", "blank"))
    assert row["state"] == "done" and row["done_pages"] == 2
    assert [p["state"] for p in page_rows(studio, row["id"])] == ["blank", "blank"]
    assert studio.gw.requests == [] and studio.gw.releases == []


def add_attachment(s, uid) -> str:
    """Неотправленный документ чата без текста — как его оставит загрузка скана (Task 6)."""
    def put():
        aid = f"{state.DB.execute('SELECT count(*) FROM attachments').fetchone()[0]:032x}"
        state.DB.execute("INSERT INTO attachments(id, user_id, message_id, kind, name, media_id, text, chars, created)"
                         " VALUES (?, ?, NULL, 'document', 'скан.pdf', ?, NULL, 0, ?)", (aid, uid, "f" * 32, clock.NOW()))
        return aid
    return on_loop(s, put)


def attachment(s, aid):
    return on_loop(s, lambda: state.DB.execute("SELECT text, chars FROM attachments WHERE id = ?", (aid,)).fetchone()[:])


def test_chat_scan_fills_the_attachment_text(studio):
    """Скан из чата: готовое — текст вложения по страницам («Страница N»), пустые пропущены,
    нераспознанные — пометкой; страница слоя — как есть."""
    uid, conn = gateway_user(studio)
    aid = add_attachment(studio, uid)
    studio.gw.ocr_replies = [(200, answer(TEXT)), (200, answer(""))]
    sid = pdf_scan(studio, uid, conn, "Layer text of the first page, long enough", "ink", "blank", "ink",
                   origin="chat", attachment_id=aid, layer={1: "Слой первой страницы"})
    row = wait_scan(studio, sid)
    assert row["state"] == "done" and row["done_pages"] == 4 and row["text"] == f"Слой первой страницы\n\n{TEXT}"
    expected = (f"Страница 1\n\nСлой первой страницы\n\nСтраница 2\n\n{TEXT}\n\n"
                "[страница 4 не распознана: на странице не найден текст]")
    assert attachment(studio, aid) == (expected, len(expected)) and on_loop(studio, ocr.attachment_text, sid) == expected
    assert [p["state"] for p in page_rows(studio, sid)] == ["layer", "done", "blank", "failed"]
    assert len(studio.gw.ocr_requests) == 2


def test_chat_scan_text_is_cut_at_the_document_limit(studio, monkeypatch):
    """Текст вложения — не длиннее documents.TEXT_MAX_CHARS, с пометкой обрезки (спека 6.5, ревью M3)."""
    uid, conn = gateway_user(studio)
    monkeypatch.setattr(documents, "TEXT_MAX_CHARS", 100)
    aid = add_attachment(studio, uid)
    sid = pdf_scan(studio, uid, conn, "ink", "ink", "ink", origin="chat", attachment_id=aid)
    assert wait_scan(studio, sid)["state"] == "done"
    text, chars = attachment(studio, aid)
    mark = "\n\n[текст скана обрезан: длиннее 100 знаков]"
    assert len(text) == chars == 100 and text.endswith(mark) and text.startswith(f"Страница 1\n\n{TEXT}")


def test_failed_finalization_releases_job_and_marks_waiting_attachment(studio, monkeypatch, caplog):
    uid, conn = gateway_user(studio)
    aid = add_attachment(studio, uid)

    def broken(*args):
        raise RuntimeError("private diagnostic")

    monkeypatch.setattr(ocr, "_finish", broken)
    sid = pdf_scan(studio, uid, conn, "ink", origin="chat", attachment_id=aid, layer={1: TEXT})
    row = wait_scan(studio, sid)
    assert row["state"] == "error" and row["detail"] == ocr.SAVE_FAILED
    assert attachment(studio, aid)[0] == ocr.attachment_marker(ocr.SAVE_FAILED)
    assert sid not in ocr.JOBS and "private diagnostic" not in caplog.text


def test_recover_marks_running_as_interrupted_and_fills_the_attachment(studio):
    uid, conn = gateway_user(studio)
    atts = [add_attachment(studio, uid) for _ in range(4)]
    sids = [pdf_scan(studio, uid, conn, "ink", kick=False, origin="chat", attachment_id=a) for a in atts]
    on_loop(studio, lambda: [state.DB.execute("UPDATE scans SET state = ? WHERE id = ?", (st, sid))
                             for st, sid in zip(("working", "cancelling", "done"), sids[1:])])
    on_loop(studio, lambda: state.DB.execute("UPDATE attachments SET text = 'готово', chars = 6 WHERE id = ?",
                                             (atts[3],)))
    on_loop(studio, ocr.recover)
    marker = ocr.attachment_marker(ocr.INTERRUPTED)
    assert marker == "[скан не распознан: прервано перезапуском студии]"
    for sid, aid in zip(sids[1:3], atts[1:3]):
        row = scan_row(studio, sid)
        assert (row["state"], row["detail"], row["finished"]) == ("error", ocr.INTERRUPTED, clock.NOW())
        assert attachment(studio, aid) == (marker, len(marker))
    # ждущий скан неотправленного вложения — в очереди: его продолжит resume_queued
    assert scan_row(studio, sids[0])["state"] == "queued" and attachment(studio, atts[0]) == (None, 0)
    assert scan_row(studio, sids[3])["state"] == "done" and attachment(studio, atts[3]) == ("готово", 6)


@pytest.mark.integration
def test_queued_scans_survive_a_restart(studio):
    """Перезапуск обрывает идущий документ, а ждущие распознаются после старта (`resume_queued`) с подключением
    документа; подключения нет — ошибка словами, без шлюза."""
    uid, conn = gateway_user(studio)
    studio.gw.ocr_hold = True
    running = pdf_scan(studio, uid, conn, "ink")
    queued = pdf_scan(studio, uid, conn, "ink", "ink")
    wait_until(studio, lambda: len(studio.gw.ocr_requests) == 1)

    async def restart():
        await ocr.stop()
        ocr.JOBS.clear()
        ocr.recover()
        ocr.resume_queued()
    try:
        on_loop(studio, restart)
        assert (scan_row(studio, running)["state"], scan_row(studio, running)["detail"]) == ("error", ocr.INTERRUPTED)
        assert scan_row(studio, queued)["state"] in ("queued", "working")
    finally:
        studio.gw.ocr_hold = False
    row = wait_scan(studio, queued)
    assert (row["state"], row["text"]) == ("done", f"{TEXT}\n\n{TEXT}")

    orphan = pdf_scan(studio, uid, conn, "ink", kick=False)
    on_loop(studio, lambda: state.DB.execute("UPDATE scans SET connection_id = 999 WHERE id = ?", (orphan,)))
    ocr.JOBS.pop(orphan)                                                # после перезапуска снимков нет
    sent = len(studio.gw.ocr_requests)
    on_loop(studio, ocr.resume_queued)
    row = scan_row(studio, orphan)
    assert (row["state"], row["detail"]) == ("error", ocr.NO_CONNECTION) and len(studio.gw.ocr_requests) == sent


def test_restart_cancels_unrunnable_scans_before_releasing_the_slot(studio):
    uid, conn = gateway_user(studio)
    sid = pdf_scan(studio, uid, conn, "ink", kick=False)
    def restart():
        ocr.JOBS.pop(sid)
        state.DB.execute("UPDATE users SET disabled=1 WHERE id=?", (uid,))
        ocr.resume_queued()
        assert not ocr._scanning() and sid not in ocr.JOBS
    on_loop(studio, restart)
    assert scan_row(studio, sid)["state"] == "cancelled"


@pytest.mark.integration
def test_restart_mid_page_releases_the_slot(studio):
    """05:F3: перезапуск посреди страницы — `LEASED` прежнего процесса потерян; `recover` берёт подключения
    прерванных документов, а после старта release идёт фоном (`resume_queued`). Ждущий документ продолжен —
    слот освобождает его конец, один раз."""
    uid, conn = gateway_user(studio)
    studio.gw.ocr_hold = True
    pdf_scan(studio, uid, conn, "ink")
    wait_until(studio, lambda: len(studio.gw.ocr_requests) == 1)

    async def restart():
        await ocr.stop()
        ocr.JOBS.clear()
        ocr.LEASED.clear()                               # память нового процесса
        ocr.recover()
        ocr.resume_queued()
    try:
        on_loop(studio, restart)
    finally:
        studio.gw.ocr_hold = False
    wait_until(studio, lambda: ocr.LEASED == {} and not ocr.SETTLING)
    assert ocr_releases(studio) == 1

    studio.gw.ocr_hold = True
    pdf_scan(studio, uid, conn, "ink")
    wait_until(studio, lambda: len(studio.gw.ocr_requests) == 2)
    queued = pdf_scan(studio, uid, conn, "ink", kick=False)
    try:
        on_loop(studio, restart)
        assert ocr_releases(studio) == 1                 # ждущий продолжен — слот его
    finally:
        studio.gw.ocr_hold = False
    assert wait_scan(studio, queued)["state"] == "done"
    wait_until(studio, lambda: ocr.LEASED == {} and not ocr.SETTLING and not ocr.RUNNERS)
    assert ocr_releases(studio) == 2

    crashed = pdf_scan(studio, uid, conn, "ink", kick=False)            # авария: строка осталась `working`
    on_loop(studio, lambda: state.DB.execute("UPDATE scans SET state = 'working' WHERE id = ?", (crashed,)))
    ocr.JOBS.clear()
    on_loop(studio, ocr.recover)
    assert list(ocr.LEASED) == [conn.base_url]
    on_loop(studio, ocr.resume_queued)
    wait_until(studio, lambda: ocr.LEASED == {} and not ocr.SETTLING)
    assert ocr_releases(studio) == 3


def test_a_queued_scan_keeps_its_own_epoch_not_the_runner_one(studio):
    """Раннер, запущенный в прежней эпохе истории, сохраняет PNG страниц документа, поставленного после её
    смены, под эпохой этого документа (`operations.capture`), а не своей: без этого — «сбой службы» 409."""
    uid, conn = gateway_user(studio)
    studio.gw.ocr_hold = True
    first = pdf_scan(studio, uid, conn, "ink", kick=False)

    def kick_in_old_epoch():
        with operations.restore(operations.snapshot(uid)):
            ocr.kick(uid)
    on_loop(studio, kick_in_old_epoch)
    try:
        wait_until(studio, lambda: len(studio.gw.ocr_requests) == 1)

        async def bump():                                # поколение сменилось, а раннер ещё жив
            with operations.barrier(uid):
                pass
        on_loop(studio, bump)
        later = pdf_scan(studio, uid, conn, "ink")
    finally:
        studio.gw.ocr_hold = False
    assert wait_scan(studio, first)["state"] == "done"
    row = wait_scan(studio, later)
    assert (row["state"], row["text"]) == ("done", TEXT), row["detail"]


def test_stop_user_stops_the_runner(studio):
    uid, conn = gateway_user(studio)
    studio.gw.ocr_hold = True
    pdf_scan(studio, uid, conn, "ink", "ink")
    pdf_scan(studio, uid, conn, "ink")
    wait_until(studio, lambda: len(studio.gw.ocr_requests) == 1)
    on_loop(studio, history.delete_all, uid)
    assert ocr.JOBS == {} and ocr.RUNNERS == {}
    assert on_loop(studio, lambda: state.DB.execute("SELECT count(*) FROM scans").fetchone()[0]) == 0
    studio.gw.ocr_hold = False
    for _ in range(20):
        studio.c.portal.call(asyncio.sleep, 0.001)
    assert len(studio.gw.ocr_requests) == 1


def test_stop_user_cancels_the_running_and_the_queued(studio):
    uid, conn = gateway_user(studio)
    studio.gw.ocr_hold = True
    running = pdf_scan(studio, uid, conn, "ink")
    queued = pdf_scan(studio, uid, conn, "ink")
    wait_until(studio, lambda: len(studio.gw.ocr_requests) == 1)
    on_loop(studio, ocr.stop_user, uid)
    assert [scan_row(studio, s)["state"] for s in (running, queued)] == ["cancelled", "cancelled"]
    assert ocr.JOBS == {} and ocr.RUNNERS == {}


def test_stop_user_releases_the_cut_page_in_the_background(studio):
    """Стирание истории посреди страницы: раннер оборван, а слот ocr освобождает release фоном — шлюз ещё
    считает оборванную страницу (409), release повторяет и проходит."""
    uid, conn = gateway_user(studio)
    studio.gw.ocr_hold = True
    pdf_scan(studio, uid, conn, "ink", "ink")
    wait_until(studio, lambda: len(studio.gw.ocr_requests) == 1)
    codes = [409, 200]

    async def release(request):
        studio.gw.releases.append((None, request.headers.get("authorization")))
        return httpx.Response(codes.pop(0), json={})
    studio.gw.on["/pages/ocr-release"] = release
    try:
        on_loop(studio, history.delete_all, uid)
    finally:
        studio.gw.ocr_hold = False
    wait_until(studio, lambda: ocr.LEASED == {} and not ocr.SETTLING)
    assert ocr_releases(studio) == 2 and ocr.RETRY_SEC in studio.sleeps


# ---- API раздела ---------------------------------------------------------------

TYPES = {".pdf": "application/pdf", ".jpg": "image/jpeg", ".png": "image/png", ".webp": "image/webp"}


def post_files(s, files):
    """POST /api/ocr: части `file` в порядке списка (имя, байты)."""
    parts = [("file", (name, data, TYPES.get(name[name.rfind("."):], "application/octet-stream")))
             for name, data in files]
    return s.c.post("/api/ocr", files=parts)


def wait_ocr(s, sid, states=ocr.TERMINAL, limit=3000):
    for _ in range(limit):
        r = s.c.get(f"/api/ocr/{sid}")
        assert r.status_code == 200, r.text
        if r.json()["state"] in states:
            return r.json()
        s.c.portal.call(asyncio.sleep, 0.001)
    raise AssertionError("не дождались")


def count(s, table):
    return on_loop(s, lambda: state.DB.execute(f"SELECT count(*) FROM {table}").fetchone()[0])


def test_handwritten_page_uses_transcription_instructions_and_keeps_source(studio):
    add_gateway(studio)
    image = photo("PNG")
    response = studio.c.post("/api/ocr", files=[("file", ("note.png", image, "image/png"))],
                             headers={"x-studio-handwriting": "1"})
    assert response.status_code == 202
    item = wait_ocr(studio, response.json()["id"])
    assert item["handwriting"] and item["pages"][0]["text"] == TEXT
    assert studio.c.get("/api/media/" + item["pages"][0]["media_id"]).content == image
    request = json.loads(studio.gw.ocr_requests[0].content)
    assert request["messages"][1]["content"][1]["text"] == ocr.PROMPT + "\n" + ocr.HANDWRITING


@pytest.mark.integration
def test_upload_photos_make_one_document_in_order(studio, caplog):
    caplog.set_level(logging.DEBUG)
    add_gateway(studio)
    r = post_files(studio, [("a.jpg", photo()), ("b.png", photo("PNG"))])
    assert r.status_code == 202 and r.json()["pages"] == 2 and r.json()["name"] == "a.jpg"
    assert set(r.json()) == {"id", "name", "state", "detail", "connection_id", "model", "pages", "done_pages",
                             "failed_pages", "origin", "created", "finished"}
    assert (r.json()["origin"], r.json()["model"]) == ("section", "hunyuan-ocr")
    item = wait_ocr(studio, r.json()["id"], {"done"})
    assert [p["n"] for p in item["pages"]] == [1, 2] and all(p["media_id"] for p in item["pages"])
    assert [(p["state"], p["text"], p["detail"]) for p in item["pages"]] == [("done", TEXT, None)] * 2
    assert item["done_pages"] == 2 and item["detail"] == "готово"
    mimes = [on_loop(studio, lambda m=p["media_id"]: state.DB.execute(
        "SELECT mime, download_name FROM media WHERE id = ?", (m,)).fetchone()[:]) for p in item["pages"]]
    assert mimes == [("image/jpeg", "a.jpg"), ("image/png", "b.png")]                 # фото — как есть
    assert studio.c.get(f"/api/media/{item['pages'][0]['media_id']}").content == photo()
    assert len(studio.gw.ocr_requests) == 2 and count(studio, "media") == 2
    listed = studio.c.get("/api/ocr").json()["items"]
    assert [i["id"] for i in listed] == [item["id"]] and "text" not in listed[0] and listed[0]["pages"] == 2
    # опрос чата — только состояние: страницы числом, как в ленте, без текстов
    assert studio.c.get(f"/api/ocr/{item['id']}?brief=1").json() == listed[0]
    assert f"ocr {item['id'][:8]}: принят, 2 стр." in caplog.text
    assert "a.jpg" not in caplog.text and "Текст страницы" not in caplog.text


def test_pdf_in_the_section_recognizes_every_page(studio):
    """Текстовый слой в разделе не читается: страница со слоем тоже уходит в /pages/ocr."""
    add_gateway(studio)
    r = post_files(studio, [(NAME, scan_pdf("Layer text of the first page, long enough to count", "ink"))])
    assert r.status_code == 202 and r.json()["name"] == NAME and r.json()["pages"] == 2
    item = wait_ocr(studio, r.json()["id"], {"done"})
    assert [(p["n"], p["state"], p["text"]) for p in item["pages"]] == [(1, "done", TEXT), (2, "done", TEXT)]
    assert all(p["media_id"] for p in item["pages"]) and len(studio.gw.ocr_requests) == 2
    source = scan_row(studio, item["id"])["source_media_id"]
    assert on_loop(studio, lambda: state.DB.execute("SELECT mime FROM media WHERE id = ?", (source,)).fetchone()[0]) \
        == "application/pdf"


def test_refusals_are_words(studio, monkeypatch):
    add_gateway(studio)
    pdf = scan_pdf("ink")

    def refused(files, status, message):
        r = post_files(studio, files)
        assert r.status_code == status, r.text
        assert message in r.json()["detail"]["message"], r.json()
    heic = b"\x00\x00\x00\x18ftypheic\x00\x00\x00\x00mif1heic" + b"\x00" * 64
    refused([("IMG_1.heic", heic)], 415, ocr.FORMAT)
    refused([(NAME, pdf), ("a.jpg", photo())], 415, ocr.FORMAT)
    refused([("a.jpg", photo()), (NAME, pdf)], 415, ocr.FORMAT)
    refused([(NAME, pdf), ("b.pdf", pdf)], 415, ocr.FORMAT)
    refused([(NAME, scan_pdf(*["page"] * 51))], 422, "больше 50 страниц — разделите документ")
    refused([(f"{n}.png", photo("PNG", (8, 8))) for n in range(51)], 422, "50")
    refused([(NAME, b"%PDF-1.4 broken")], 422, "повреждён")
    refused([(NAME, b"\x00" * (21 * 1024 * 1024))], 413, "20 МиБ")
    monkeypatch.setattr(ocr_render.image_upload, "VIDEO_PIXELS", 100)
    refused([("a.jpg", photo())], 413, "Мп")
    assert count(studio, "media") == 0 and count(studio, "scans") == 0
    make_user(studio, "bob")
    signin(studio, "bob")                                         # без подключения раздела
    r = post_files(studio, [("a.jpg", photo())])
    assert r.status_code == 409 and r.json()["detail"]["code"] == "no_model"
    assert "Сканы" in r.json()["detail"]["message"]


@pytest.mark.integration
def test_long_pdf_asks_for_a_range_and_keeps_the_source_page_numbers(studio):
    """05:I3: PDF длиннее предела без диапазона — 422 `pages` с числом страниц, файл не сохранён; диапазоном —
    документ из выбранных страниц с номерами исходника: рисуется та самая страница, выгрузка и «В чат» называют
    её номер."""
    add_gateway(studio)
    pdf = scan_pdf(*["empty"] * 49, "blank", "ink", "blank")         # сканы только в проверяемом диапазоне 50–52

    def post(first=None, last=None):
        headers = {k: str(v) for k, v in (("x-studio-first-page", first), ("x-studio-last-page", last)) if v is not None}
        return studio.c.post("/api/ocr", files=[("file", (NAME, pdf, "application/pdf"))], headers=headers)
    r = post()
    assert r.status_code == 422 and r.json()["detail"] == {
        "code": "pages", "message": "больше 50 страниц — разделите документ", "pages": 52, "max": 50}
    assert post("bad", 2).status_code == 422
    bad = studio.c.post("/api/ocr", files=[("file", (NAME, pdf, "application/pdf"))],
                        headers={"x-studio-connection": "bad"})
    assert bad.status_code == 422 and bad.json()["detail"]["code"] == "connection"
    for first, last in ((5, 3), (1, 51), (50, 53), (0, 2), (2, 0)):
        r = post(first, last)
        assert r.status_code == 422 and r.json()["detail"]["code"] == "pages", (first, last)
        assert r.json()["detail"]["message"] == "страницы — от 1 до 52, не больше 50 за раз"
    assert count(studio, "media") == 0 and count(studio, "scans") == 0
    r = post(50, 52)
    assert r.status_code == 202 and r.json()["pages"] == 3
    item = wait_ocr(studio, r.json()["id"], {"done"})
    assert [(p["n"], p["state"]) for p in item["pages"]] == [(50, "blank"), (51, "done"), (52, "blank")]
    assert len(studio.gw.ocr_requests) == 1
    assert studio.c.get(f"/api/ocr/{item['id']}/export?format=md").text.startswith("## Страница 50\n\n[пустая страница]")
    assert f"## Страница 51\n\n{TEXT}" in studio.c.post(f"/api/ocr/{item['id']}/attachments").json()["text"]


@pytest.mark.integration
def test_page_edit_keeps_the_recognized_text_and_feeds_exports_and_search(studio, monkeypatch):
    """05:I6: правка страницы — в `text` (выгрузка, «В чат», поиск), распознанный — в `recognized`; текст, равный
    распознанному, и «Вернуть распознанное» отметку снимают. Править можно только страницу с текстом
    кончившегося документа."""
    add_gateway(studio)
    studio.gw.ocr_replies = [(200, answer(TEXT)), (200, answer("Обрывок", "length"))]
    studio.gw.ocr_hold = True
    sid = post_files(studio, [("a.jpg", photo()), ("b.jpg", photo())]).json()["id"]
    assert studio.c.patch(f"/api/ocr/{sid}/pages/1", json={"text": "x"}).json()["detail"]["code"] == "running"
    studio.gw.ocr_hold = False
    wait_ocr(studio, sid)

    def edit(text, n=1):
        return studio.c.patch(f"/api/ocr/{sid}/pages/{n}", json={"text": text})
    r = edit("  Сумма: 1 500 руб.\n")
    assert r.status_code == 200, r.text
    assert [(p["n"], p["text"], p["edited"]) for p in r.json()["pages"]] == [
        (1, "Сумма: 1 500 руб.", True), (2, None, False)]
    assert r.json()["tables"] == 0                     # ответ — как GET: кнопки xlsx/csv не пропадают
    assert edit(TABLE).json()["tables"] == 1
    assert edit("Сумма: 1 600 руб.").status_code == 200
    assert [(p["text"], p["recognized"]) for p in page_rows(studio, sid)][0] == ("Сумма: 1 600 руб.", TEXT)
    assert "Сумма: 1 600 руб." in studio.c.get(f"/api/ocr/{sid}/export?format=txt").text
    assert studio.c.post(f"/api/ocr/{sid}/attachments").json()["text"].startswith("## Страница 1\n\nСумма: 1 600")
    found = studio.c.post("/api/search", json={"q": "руб"}).json()["items"]
    assert [i["id"] for i in found if i.get("section") == "ocr"] == [sid], found
    assert edit(TEXT).json()["pages"][0]["edited"] is False                    # как распознано — не правлено
    assert page_rows(studio, sid)[0]["recognized"] is None
    edit("Другое")
    r = studio.c.delete(f"/api/ocr/{sid}/pages/1/edit")
    assert r.status_code == 200 and (r.json()["pages"][0]["text"], r.json()["pages"][0]["edited"]) == (TEXT, False)
    assert r.json()["tables"] == 0
    assert not [i for i in studio.c.post("/api/search", json={"q": "Другое"}).json()["items"] if i.get("section") == "ocr"]
    assert edit("x", 2).json()["detail"]["code"] == "page"                    # нераспознанную — нельзя
    assert edit("x", 3).status_code == 404
    assert edit(" \n").json()["detail"]["code"] == "input"
    monkeypatch.setattr(ocr, "PAGE_TEXT_MAX", 5)
    assert edit("123456").json()["detail"]["message"] == "текст страницы длиннее 5 знаков"
    make_user(studio, "bob")
    signin(studio, "bob")
    assert edit("чужой").status_code == 404 and studio.c.delete(f"/api/ocr/{sid}/pages/1/edit").status_code == 404


def test_page_edit_reaches_an_unsent_chat_attachment_only(studio):
    """Правка страницы скана из чата меняет текст ещё не отправленного вложения; отправленное — история хода."""
    uid, conn = gateway_user(studio)
    aid = add_attachment(studio, uid)
    sid = pdf_scan(studio, uid, conn, "ink", origin="chat", attachment_id=aid)
    wait_scan(studio, sid)
    assert studio.c.patch(f"/api/ocr/{sid}/pages/1", json={"text": "Правка"}).status_code == 200
    assert attachment(studio, aid)[0] == "Страница 1\n\nПравка"

    def sent():                                   # ход отправлен: сообщения в этом тесте нет — без проверки FK
        state.DB.execute("PRAGMA foreign_keys=OFF")
        state.DB.execute("UPDATE attachments SET message_id = 'm' WHERE id = ?", (aid,))
        state.DB.execute("PRAGMA foreign_keys=ON")
    on_loop(studio, sent)
    assert studio.c.patch(f"/api/ocr/{sid}/pages/1", json={"text": "Вторая"}).status_code == 200
    assert attachment(studio, aid)[0] == "Страница 1\n\nПравка"


def test_someone_else_cannot_see_the_scan_or_its_pages(studio):
    add_gateway(studio)
    sid = post_files(studio, [(NAME, scan_pdf("ink"))]).json()["id"]
    page = wait_ocr(studio, sid, {"done"})["pages"][0]["media_id"]
    make_user(studio, "bob")
    signin(studio, "bob")
    for r in (studio.c.get(f"/api/ocr/{sid}"), studio.c.get(f"/api/ocr/{sid}/export?format=txt"),
              studio.c.post(f"/api/ocr/{sid}/attachments"), studio.c.post(f"/api/ocr/{sid}/cancel"),
              studio.c.delete(f"/api/ocr/{sid}"), studio.c.get(f"/api/media/{page}")):
        assert r.status_code == 404, r.request.url
    assert studio.c.get("/api/ocr").json() == {"items": []}
    assert count(studio, "scans") == 1


TABLE = ("# Итоги\n\n**Важно:** `код`\n\n"
         "<table><tr><td>Товар</td><td>Цена</td></tr><tr><td>Хлеб &amp; соль</td><td>50</td></tr></table>")


@pytest.mark.integration
def test_export_txt_md_docx(studio):
    add_gateway(studio)
    studio.gw.ocr_replies = [(200, answer(TABLE)), (200, answer("Обрывок", "length"))]
    studio.gw.ocr_hold = True
    sid = post_files(studio, [("Отчёт.pdf", scan_pdf("ink", "ink", "blank"))]).json()["id"]
    wait_until(studio, lambda: len(studio.gw.ocr_requests) == 1)
    r = studio.c.get(f"/api/ocr/{sid}/export?format=txt")
    assert r.status_code == 409 and r.json()["detail"]["code"] == "running"
    studio.gw.ocr_hold = False
    wait_ocr(studio, sid, {"done"})

    r = studio.c.get(f"/api/ocr/{sid}/export?format=txt")
    assert r.status_code == 200 and r.headers["content-type"] == "text/plain; charset=utf-8"
    assert quote("Отчёт.txt", safe="") in r.headers["content-disposition"]
    assert r.text == ("Страница 1\n\nИтоги\n\nВажно: код\n\nТовар\tЦена\nХлеб & соль\t50\n\n"
                      "Страница 2\n\n[не распознана: ответ модели обрезан — страница слишком плотная]\n\n"
                      "Страница 3\n\n[пустая страница]\n")
    r = studio.c.get(f"/api/ocr/{sid}/export?format=md")
    assert r.status_code == 200 and r.headers["content-type"] == "text/markdown; charset=utf-8"
    assert quote("Отчёт.md", safe="") in r.headers["content-disposition"]
    assert r.text.startswith(f"## Страница 1\n\n{TABLE}\n\n## Страница 2\n\n[не распознана: ")
    r = studio.c.get(f"/api/ocr/{sid}/export?format=docx")
    assert r.status_code == 200 and r.headers["content-type"].startswith("application/vnd.openxmlformats")
    assert quote("Отчёт.docx", safe="") in r.headers["content-disposition"]
    with zipfile.ZipFile(io.BytesIO(r.content)) as z:
        root = ElementTree.fromstring(z.read("word/document.xml"))
    texts = [t.text for t in root.iter(f"{W}t")]
    assert texts[:2] == ["Отчёт", "Страница 1"] and "Хлеб & соль" in texts and "[пустая страница]" in texts
    assert len(list(root.iter(f"{W}tc"))) == 4                         # аудит 05:I4: таблица — таблицей Word
    assert studio.c.get(f"/api/ocr/{sid}/export?format=odt").status_code == 422
    # таблицы — книгой и CSV (одна таблица — файл); число таблиц — в документе для меню страницы
    assert studio.c.get(f"/api/ocr/{sid}").json()["tables"] == 1
    r = studio.c.get(f"/api/ocr/{sid}/export?format=xlsx")
    assert r.status_code == 200 and r.headers["content-type"] == exports.TYPES["xlsx"]
    assert quote("Отчёт.xlsx", safe="") in r.headers["content-disposition"]
    with zipfile.ZipFile(io.BytesIO(r.content)) as z:
        assert "Хлеб &amp; соль" in z.read("xl/worksheets/sheet1.xml").decode("utf-8")
    r = studio.c.get(f"/api/ocr/{sid}/export?format=csv")
    assert r.status_code == 200 and r.headers["content-type"] == "text/csv; charset=utf-8"
    assert quote("Отчёт.csv", safe="") in r.headers["content-disposition"]
    assert r.content.decode("utf-8") == "﻿Товар,Цена\r\nХлеб & соль,50\r\n"
    # FINDINGS 05:F10: заголовки и пометки — на языке интерфейса (`lang`), распознанный текст и имя — как есть
    r = studio.c.get(f"/api/ocr/{sid}/export?format=md&lang=en")
    assert r.text.startswith(f"## Page 1\n\n{TABLE}\n\n## Page 2\n\n[not recognized: ") and "## Page 3\n\n[empty page]" in r.text
    assert quote("Отчёт.md", safe="") in r.headers["content-disposition"]


def test_to_chat_attaches_markdown(studio, monkeypatch):
    add_gateway(studio)
    studio.gw.ocr_hold = True                   # иначе документ иногда готов раньше проверки 409
    sid = post_files(studio, [("Отчёт.pdf", scan_pdf("ink"))]).json()["id"]
    assert studio.c.post(f"/api/ocr/{sid}/attachments").status_code == 409
    studio.gw.ocr_hold = False
    wait_ocr(studio, sid, {"done"})
    r = studio.c.post(f"/api/ocr/{sid}/attachments")
    assert r.status_code == 201, r.text
    body = r.json()
    assert set(body) == {"id", "kind", "name", "chars", "media_id", "text", "tokens"}
    assert body["kind"] == "document" and body["name"] == "Отчёт.md" and body["text"].startswith("## Страница 1")
    assert body["text"] == f"## Страница 1\n\n{TEXT}\n" and body["chars"] == len(body["text"])
    row = on_loop(studio, lambda: state.DB.execute("SELECT * FROM attachments WHERE id = ?", (body["id"],)).fetchone())
    assert row["message_id"] is None and row["source_transcript_id"] is None and row["text"] == body["text"]
    assert studio.c.get(f"/api/media/{body['media_id']}").text == body["text"]
    monkeypatch.setattr(documents, "TEXT_MAX_CHARS", 10)
    r = studio.c.post(f"/api/ocr/{sid}/attachments")
    assert r.status_code == 413 and "в чат его не передать" in r.json()["detail"]["message"]


def test_a_failed_document_gives_out_and_indexes_what_was_recognized(studio):
    """05:F5: отказ документа на второй странице — первая распознана: выгрузка, «В чат» и поиск её отдают,
    остальные страницы — пометкой; документ без единой страницы с текстом — 409 `empty`."""
    add_gateway(studio)
    studio.gw.ocr_replies = [(200, answer("Арендатор Петров")), (500, {"error": {"message": "внутренняя ошибка"}})]
    sid = post_files(studio, [(NAME, scan_pdf("ink", "ink", "ink"))]).json()["id"]
    assert wait_ocr(studio, sid)["state"] == "error"
    r = studio.c.get(f"/api/ocr/{sid}/export?format=md")
    assert r.status_code == 200, r.text
    assert r.text.startswith("## Страница 1\n\nАрендатор Петров\n\n## Страница 2\n\n[не распознана]")
    assert studio.c.get(f"/api/ocr/{sid}/export?format=docx").status_code == 200
    assert studio.c.post(f"/api/ocr/{sid}/attachments").json()["text"].startswith("## Страница 1\n\nАрендатор Петров")
    found = studio.c.post("/api/search", json={"q": "Петров"}).json()["items"]
    assert [i["id"] for i in found if i.get("section") == "ocr"] == [sid], found

    studio.gw.ocr_replies = [(200, answer("Обрывок", "length"))]
    empty = post_files(studio, [("a.jpg", photo())]).json()["id"]
    assert wait_ocr(studio, empty)["state"] == "done"
    for r in (studio.c.get(f"/api/ocr/{empty}/export?format=txt"), studio.c.post(f"/api/ocr/{empty}/attachments")):
        assert r.status_code == 409 and r.json()["detail"]["code"] == "empty", r.text
    # аудит 05:I4: распознанный текст без таблиц — книги и CSV нет
    r = studio.c.get(f"/api/ocr/{sid}/export?format=xlsx")
    assert r.status_code == 409 and r.json()["detail"]["code"] == "no_tables", r.text
    assert studio.c.get(f"/api/ocr/{sid}").json()["tables"] == 0


def test_rename_keeps_the_extension_for_exports_and_the_search_finds_it(studio, caplog):
    caplog.set_level(logging.DEBUG)
    add_gateway(studio)
    studio.gw.ocr_hold = True
    sid = post_files(studio, [("IMG_2231.jpg", photo())]).json()["id"]
    r = studio.c.patch(f"/api/ocr/{sid}", json={"name": " Счёт\nза  март "})            # идущий — тоже
    assert r.status_code == 200 and r.json()["name"] == "Счёт за март.jpg" and r.json()["state"] != "done"
    studio.gw.ocr_hold = False
    wait_ocr(studio, sid, {"done"})
    assert studio.c.get("/api/ocr").json()["items"][0]["name"] == "Счёт за март.jpg"
    found = studio.c.post("/api/search", json={"q": "март"}).json()["items"]
    assert [i["id"] for i in found if i.get("section") == "ocr"] == [sid], found
    assert not [i for i in studio.c.post("/api/search", json={"q": "IMG_2231"}).json()["items"] if i.get("section") == "ocr"]
    assert quote("Счёт за март.txt", safe="") in studio.c.get(f"/api/ocr/{sid}/export?format=txt").headers["content-disposition"]
    assert studio.c.post(f"/api/ocr/{sid}/attachments").json()["name"] == "Счёт за март.md"
    assert "Счёт" not in caplog.text and "март" not in caplog.text
    for bad in ("", "   ", ".jpg", "я" * documents.NAME_MAX):
        r = studio.c.patch(f"/api/ocr/{sid}", json={"name": bad})
        assert r.status_code == 422 and r.json()["detail"]["code"] == "input", bad
    make_user(studio, "bob")
    signin(studio, "bob")
    assert studio.c.patch(f"/api/ocr/{sid}", json={"name": "x"}).status_code == 404


def test_delete_running_is_409_and_done_removes_files(studio):
    add_gateway(studio)
    studio.gw.ocr_hold = True
    sid = post_files(studio, [(NAME, scan_pdf("ink", "ink"))]).json()["id"]
    wait_until(studio, lambda: len(studio.gw.ocr_requests) == 1)
    r = studio.c.delete(f"/api/ocr/{sid}")
    assert r.status_code == 409 and r.json()["detail"]["code"] == "running"
    assert studio.c.post(f"/api/ocr/{sid}/cancel").json() == {"state": "cancelling"}
    studio.gw.ocr_hold = False
    assert wait_ocr(studio, sid)["state"] == "cancelled"
    sid2 = post_files(studio, [(NAME, scan_pdf("ink", "ink"))]).json()["id"]
    wait_ocr(studio, sid2, {"done"})
    assert count(studio, "media") == 2 + 3                               # PDF и страница отменённого, PDF и две готового
    assert studio.c.delete(f"/api/ocr/{sid2}").status_code == 204
    assert studio.c.delete(f"/api/ocr/{sid}").status_code == 204
    assert studio.c.get(f"/api/ocr/{sid}").status_code == 404
    assert count(studio, "media") == 5 and count(studio, "scan_pages") == 4       # в корзине — всё на месте
    for scan in (sid, sid2):
        assert studio.c.request("DELETE", f"/api/trash/scans/{scan}", json={"password": "password-123"}).status_code == 204
    assert count(studio, "media") == 0 and count(studio, "scans") == 0 and count(studio, "scan_pages") == 0


def test_retry_of_another_page_cannot_rewrite_sent_ocr(studio):
    uid, conn = gateway_user(studio)
    aid = add_attachment(studio, uid)
    studio.gw.ocr_replies = [(200, answer(TEXT)), (200, answer(""))]
    sid = pdf_scan(studio, uid, conn, "ink", "ink", origin="chat", attachment_id=aid)
    wait_scan(studio, sid)
    sent = attachment(studio, aid)

    def bind():
        state.DB.execute("PRAGMA foreign_keys=OFF")
        state.DB.execute("UPDATE attachments SET message_id='sent' WHERE id=?", (aid,))
        state.DB.execute("PRAGMA foreign_keys=ON")

    on_loop(studio, bind)
    assert studio.c.patch(f"/api/ocr/{sid}/pages/1", json={"text": "later"}).status_code == 200
    assert studio.c.post(f"/api/ocr/{sid}/retry", json={"page": 2}).status_code == 202
    wait_scan(studio, sid)
    assert attachment(studio, aid) == sent


def test_mcp_page_uses_text_fallback_and_rejects_empty_or_cut_responses(studio, monkeypatch):
    from contextlib import asynccontextmanager
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    @asynccontextmanager
    async def session(*args):
        yield SimpleNamespace(url="http://localhost"), None, None

    monkeypatch.setattr(ocr.mcp_sections, "media_tool", session)
    monkeypatch.setattr(ocr.cleaner_route, "is_external_url", lambda url: False)
    run = AsyncMock(side_effect=[
        {"structuredContent": {}, "content": [{"type": "text", "text": "paragraph"}]},
        {"structuredContent": {"text": " "}},
        {"structuredContent": {"markdown": "a" * (ocr.PAGE_TEXT_MAX + 1)}},
    ])
    monkeypatch.setattr(ocr.mcp_sections, "run_media", run)
    job = SimpleNamespace(user_id=1, mcp_source={})
    assert studio.c.portal.call(ocr._mcp_page, job, b"") == "paragraph"
    for _ in range(2):
        with pytest.raises(ocr.PageFailed):
            studio.c.portal.call(ocr._mcp_page, job, b"")
