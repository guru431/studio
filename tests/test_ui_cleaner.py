"""Browser acceptance with both real services and a synthetic cloud, desktop and narrow phone."""
import asyncio
import json
import re
from contextlib import closing
from dataclasses import replace

import httpx
import pytest

import config
import db
import security
import state
from browser import CHROMIUM_ARGS, find_browser, run_playwright
from test_cleaner_contract import MANUAL_KEY, cleaner_server
from test_cleaner_oidc import CLIENT_SECRET, signing_key
from test_ui_browser import COPY_SPY, READY, browser, live, problems, set_value, signin
from test_ui_design_tokens import engine, shell  # noqa: F401

pytestmark = [pytest.mark.integration, pytest.mark.timeout(90)]


@pytest.mark.parametrize("width", [320, 1280])
def test_manual_cleaner_copy_and_restore_across_reload(browser, live, cleaner_server, monkeypatch, width, tmp_path):
    url, real, _ = cleaner_server
    port = httpx.URL(url).port
    fallback = live.gw.handler

    async def forward(request):
        if request.url.port != port:
            return fallback(request)
        response = await asyncio.to_thread(real.request, request.method, str(request.url),
                                           headers=request.headers, content=request.content)
        return httpx.Response(response.status_code, headers=response.headers, content=response.content)

    monkeypatch.setattr(state.HTTP._transport, "handler", forward)
    login = f"manual-cleaner-key-{width}"
    live.add_user(login)
    conn = db.connect(live.db_path)
    try:
        conn.execute("UPDATE settings SET value = ? WHERE key = 'allowlist'", (json.dumps([f"127.0.0.1:{port}"]),))
    finally:
        conn.close()
    drawer = [('click', '[aria-controls="cleaner-manual-sidebar"]')] if width == 320 else []
    headers = {"Authorization": f"Bearer {MANUAL_KEY}"}
    native = real.post(url + "/api/v1/chats", json={"title": "Чат из Cleaner"}, headers=headers)
    assert native.status_code == 201, native.text
    native_id = native.json()["id"]
    added = real.post(f"{url}/api/v1/chats/{native_id}/texts", json={"text": "Почта native@example.org", "wait": 5},
                      headers=headers)
    assert added.status_code == 200, added.text
    open_native = [*drawer, ("click", f"a[href='#/cleaner/{native_id}']"),
        ("wait", "document.querySelector('.manual-cleaner-title')?.textContent === 'Чат из Cleaner'"
                 " && document.querySelector('.manual-cleaner-sanitized mark')"),
        ("eval", "native", "document.querySelector('.manual-cleaner-sanitized').textContent"),
        ("eval", "openCleaner", "document.querySelector('.manual-cleaner-content a').href"),
        ("eval", "nativeWritable", "document.querySelector('#cleaner-manual-prompt')?.disabled === false"),
        ("eval", "away", "location.hash = '#/help'"),
        ("wait", "location.hash === '#/help' && !document.querySelector('.manual-cleaner')"),
        ("eval", "back", "location.hash = '#/cleaner'"),
        ("wait", f"location.hash === '#/cleaner/{native_id}' && !!document.querySelector('.manual-cleaner-sanitized mark')")]
    create = "#cleaner-manual-new-mobile" if width == 320 else "#cleaner-manual-new"
    setup = [
        *drawer, ("click", "#cleaner-manual-settings"),
        ("wait", "document.querySelector('.cleaner-manual-form button[type=submit]')?.disabled === false"),
        set_value("#cleaner-manual-address", url), set_value("#cleaner-manual-key", MANUAL_KEY),
        ("click", ".cleaner-manual-form button[type=submit]"),
        ("wait", "document.querySelector('.cleaner-manual-form [role=status]')?.textContent === 'Ручная очистка подключена'"),
        ("click", "#cleaner-settings-dialog .dialog-close"),
    ]
    pair_geometry = """(() => {
      const [left, right] = [...document.querySelector('.manual-cleaner-pair').children]
        .map(cell => cell.getBoundingClientRect());
      return { alongside: right.left >= left.right, originalOnly: left.width > 0 && right.width === 0 };
    })()"""
    layout = '.manual-cleaner-column-bar > button'
    original_text = '.manual-cleaner-pair:first-child [data-column=original]'
    last_cleaned = '.manual-cleaner-pair:last-child [data-column=cleaned]'
    restored_text = '.manual-cleaner-answer .manual-cleaner-text'
    email_marks = 'mark[data-type="EMAIL"]'
    edit = '#cleaner-edit-dialog'
    reply = "Ответ для <EMAIL_1> и <EMAIL_2>\n" + "Строка ответа\n" * 12
    result = browser.drive(live.url + "/#/cleaner", [*signin(login), ("wait", READY), *setup,
        ("wait", f"document.querySelector('{create}')?.disabled === false"),
        ("click", create),
        ("wait", "document.querySelector('#cleaner-manual-prompt')"),
        ("eval", "editorsReady", "[...document.querySelectorAll('.manual-cleaner-editors textarea')]"
                                 ".every(area => !area.disabled && area.getClientRects().length > 0)"),
        set_value("#cleaner-manual-prompt", "Почта test@example.org"),
        ("click", "#cleaner-manual-prompt-form button[type=submit]"),
        ("wait", "document.querySelector('#cleaner-manual-copy')"),
        ("eval", "initialGeometry", pair_geometry),
        *([("screenshot", str(tmp_path / "manual-cleaner-original-320.png")), ("click", layout)] if width == 320 else []),
        ("eval", "preview", "document.querySelector('.manual-cleaner-sanitized').textContent"),
        ("eval", "geometry", pair_geometry),
        ("eval", "fits", "document.documentElement.scrollWidth <= innerWidth"),
        ("eval", "titleFits", "document.querySelector('.manual-cleaner h1').scrollWidth <= document.querySelector('.manual-cleaner h1').clientWidth"),
        ("screenshot", str(tmp_path / f"manual-cleaner-{width}.png")),
        ("click", "#cleaner-manual-copy"),
        ("wait", "document.querySelector('.manual-cleaner-editor-options .btn')"),
        set_value("#cleaner-manual-prompt", "Резерв backup@example.org"),
        ("click", "#cleaner-manual-prompt-form button[type=submit]"),
        ("wait", f"document.querySelector('{last_cleaned} .manual-cleaner-sanitized')?.textContent === 'Резерв <EMAIL_2>'"),
        ("eval", "spy", COPY_SPY), ("eval", "writeText", "window.ClipboardItem = undefined"),
        ("click", last_cleaned + " .row .btn:nth-child(2)"),
        ("wait", "window.copied === 'Резерв <EMAIL_2>'"),
        ("eval", "reload", "location.reload()"),
        ("wait", "document.querySelector('#cleaner-manual-reply')?.disabled === false"),
        ("eval", "reloadedGeometry", pair_geometry),
        set_value("#cleaner-manual-reply", reply),
        ("click", "#cleaner-manual-reply-form button[type=submit]"),
        ("wait", f"document.querySelector('{restored_text}')"),
        ("eval", "restored", f"document.querySelector('{restored_text}').textContent"),
        ("eval", "fullyVisible", f"(() => {{const pre = document.querySelector('{restored_text}');"
                                "return pre.clientHeight >= pre.scrollHeight && pre.clientHeight > 180;})()"),
        ("eval", "raw", f"document.querySelector('{last_cleaned} .manual-cleaner-text').textContent"),
        ("eval", "restoredMarks", f"Array.from(document.querySelectorAll('{restored_text} {email_marks}'), node => node.textContent)"),
        ("eval", "rawMarks", f"Array.from(document.querySelectorAll('{last_cleaned} {email_marks}'), node => node.textContent)"),
        ("eval", "divider", "getComputedStyle(document.querySelector('.manual-cleaner-pair:last-child')).borderTopWidth"),
        ("eval", "continue", "document.querySelector('#cleaner-manual-prompt')?.disabled === false"),
        ("click", ".manual-cleaner-answer .row .btn:first-child"),
        set_value("#cleaner-edit-text", "Ответ уточнён"), ("click", edit + " .btn-accent"),
        ("wait", f"document.querySelector('{restored_text}')?.textContent === 'Ответ уточнён'"),
        ("eval", "editedMarks", f"[document.querySelectorAll('{restored_text} mark').length,"
                                f" document.querySelectorAll('{last_cleaned} {email_marks}').length]"),
        ("click", original_text + " .row .btn:first-child"),
        set_value("#cleaner-edit-text", "Адрес test@example.org"), ("click", edit + " .btn-accent"),
        ("wait", "document.querySelector('.manual-cleaner-sanitized')?.textContent === 'Адрес <EMAIL_1>'"),
        ("eval", "reloadEdited", "location.reload()"),
        ("wait", f"document.querySelector('{restored_text}')?.textContent === 'Ответ уточнён'"),
        ("eval", "spyRestored", COPY_SPY), ("click", ".manual-cleaner-answer .row .btn:last-child"),
        ("wait", "window.copied === 'Ответ уточнён'"),
        set_value("#cleaner-manual-reply", "Ещё ответ для <EMAIL_1>"),
        ("eval", "refreshWhileEditing", "(() => {const reply = document.querySelector('#cleaner-manual-reply');"
                                        "window.replyEditor = reply; reply.focus(); reply.setSelectionRange(5, 5);"
                                        "document.querySelector('.manual-cleaner-actions button.btn-sm').click();})()"),
        ("wait", "!document.querySelector('.manual-cleaner').hasAttribute('aria-busy')"),
        ("eval", "editorRetained", "window.replyEditor === document.activeElement && window.replyEditor.selectionStart === 5"),
        ("click", "#cleaner-manual-reply-form button[type=submit]"),
        ("wait", f"[...document.querySelectorAll('{restored_text}')].at(-1)?.textContent === 'Ещё ответ для test@example.org'"),
        set_value("#cleaner-manual-reply", "Следующий ответ для <EMAIL_2>"),
        ("click", "#cleaner-manual-reply-form button[type=submit]"),
        ("wait", f"[...document.querySelectorAll('{restored_text}')].at(-1)?.textContent === 'Следующий ответ для backup@example.org'"),
        ("eval", "laterMarks", f"Array.from(document.querySelectorAll('{restored_text} {email_marks}'), node => node.textContent)"),
        *drawer, ("wait", "document.querySelector('.manual-cleaner-list [aria-current=page]')"),
        ("click", "#cleaner-manual-settings"),
        ("wait", "document.querySelector('#cleaner-settings-dialog[open]')"),
        ("eval", "settings", "location.hash.startsWith('#/cleaner/')"),
        ("click", "#cleaner-settings-dialog .dialog-close"),
        *open_native,
    ], width=width, mobile=width == 320)
    assert not result.get("failed"), result
    values = result["values"]
    assert values["fits"] and values["titleFits"] and values["continue"] and values["settings"]
    assert values["editorsReady"] and values["editorRetained"]
    assert values["initialGeometry"]["originalOnly" if width == 320 else "alongside"]
    assert values["geometry"]["alongside"] and values["reloadedGeometry"]["alongside"]
    assert values["divider"] == "1px"
    assert values["fullyVisible"]
    assert "<EMAIL_1>" in values["preview"] and "test@example.org" not in values["preview"]
    assert values["restored"] == reply.replace("<EMAIL_1>", "test@example.org").replace("<EMAIL_2>", "backup@example.org")
    assert values["raw"] == reply
    assert values["restoredMarks"] == ["test@example.org", "backup@example.org"]
    assert values["rawMarks"] == ["<EMAIL_1>", "<EMAIL_2>"]
    assert values["editedMarks"] == [0, 2] and values["laterMarks"] == values["restoredMarks"]
    assert values["native"] == "Почта <EMAIL_1>" and values["nativeWritable"]
    assert values["openCleaner"] == f"{url}/chats/{native_id}"
    assert not problems(result), problems(result)


@pytest.mark.parametrize("cleaner_server", ["manual-sso"], indirect=True)
def test_cleaner_uses_studio_without_contacting_the_browser_untrusted_server(live, cleaner_server, monkeypatch,
                                                                          signing_key):
    pw = pytest.importorskip("playwright.sync_api")
    executable = find_browser()
    if executable is None:
        pytest.skip("нужен Chromium")
    url, real, _ = cleaner_server
    port = httpx.URL(url).port
    oidc = config.CleanerOidc(live.url, url + "/login/studio/callback", CLIENT_SECRET, signing_key)
    monkeypatch.setattr(state, "CFG", replace(state.CFG, cleaner_oidc=oidc))
    fallback = live.gw.handler

    async def forward(request):
        if request.url.port != port:
            return fallback(request)
        response = await asyncio.to_thread(real.request, request.method, str(request.url),
                                           headers=request.headers, content=request.content)
        return httpx.Response(response.status_code, headers=response.headers, content=response.content)

    monkeypatch.setattr(state.HTTP._transport, "handler", forward)
    login = "workspace-browser-tls"
    live.add_user(login)
    with closing(db.connect(live.db_path)) as conn:
        conn.execute("UPDATE settings SET value = ? WHERE key = 'allowlist'", (json.dumps([f"127.0.0.1:{port}"]),))
    with run_playwright(pw) as driver:
        engine = driver.chromium.launch(executable_path=executable, args=CHROMIUM_ARGS)
        try:
            with engine.new_context(viewport={"width": 1280, "height": 900}) as context:
                page = context.new_page()
                page.set_default_timeout(10000)
                external_requests = []
                page.on("request", lambda request: external_requests.append(request.url)
                        if request.url.startswith(url + "/") else None)
                page.goto(live.url + "/#/cleaner")
                page.locator("#login").fill(login)
                page.locator("#password").fill("password-123")
                page.locator("#submit").click()
                pw.expect(page.locator("#cleaner-manual-new")).to_be_enabled(timeout=8000)
                pw.expect(page.get_by_role("link", name="Открыть полный интерфейс Cleaner")).to_have_attribute(
                    "href", url + "/login/studio")
                pw.expect(page.locator("iframe")).to_have_count(0)
                page.get_by_label("Название нового чата").fill("Рабочая очистка")
                page.locator("#cleaner-manual-new").click()
                page.locator("#cleaner-manual-prompt").fill("Почта test@example.org")
                page.locator("#cleaner-manual-prompt-form button").click()
                pw.expect(page.locator(".manual-cleaner-sanitized mark")).to_have_text("<EMAIL_1>")
                page.evaluate("location.hash = '#/help'")
                page.locator(".manual-cleaner").wait_for(state="detached")
                page.evaluate("location.hash = '#/cleaner'")
                pw.expect(page.locator(".manual-cleaner-title")).to_have_text("Рабочая очистка")
                pw.expect(page.locator("iframe")).to_have_count(0)
                assert not external_requests
        finally:
            engine.close()


@pytest.mark.parametrize("cleaner_server", ["manual-sso"], indirect=True)
@pytest.mark.parametrize("width", [320, 1280])
def test_cleaner_api_shares_the_native_dialog_and_restores_selection(live, cleaner_server, monkeypatch,
                                                                   signing_key, width):
    pw = pytest.importorskip("playwright.sync_api")
    executable = find_browser()
    if executable is None:
        pytest.skip("нужен Chromium")
    url, real, _ = cleaner_server
    port = httpx.URL(url).port
    oidc = config.CleanerOidc(live.url, url + "/login/studio/callback", CLIENT_SECRET, signing_key)
    monkeypatch.setattr(state, "CFG", replace(state.CFG, cleaner_oidc=oidc))
    fallback = live.gw.handler

    async def forward(request):
        if request.url.port != port:
            return fallback(request)
        response = await asyncio.to_thread(real.request, request.method, str(request.url),
                                           headers=request.headers, content=request.content)
        return httpx.Response(response.status_code, headers=response.headers, content=response.content)

    monkeypatch.setattr(state.HTTP._transport, "handler", forward)
    login = f"workspace-user-{width}"
    uid = live.add_user(login)
    conn = db.connect(live.db_path)
    try:
        conn.execute("UPDATE settings SET value = ? WHERE key = 'allowlist'", (json.dumps([f"127.0.0.1:{port}"]),))
    finally:
        conn.close()
    with run_playwright(pw) as driver:
        engine = driver.chromium.launch(executable_path=executable, args=CHROMIUM_ARGS)
        try:
            with engine.new_context(ignore_https_errors=True, viewport={"width": width, "height": 900},
                                    has_touch=width == 320, is_mobile=width == 320) as context:
                page = context.new_page()
                page.set_default_timeout(12000)
                page.goto(live.url + "/#/cleaner")
                page.locator("#login").fill(login)
                page.locator("#password").fill("password-123")
                page.locator("#submit").click()
                if width < 760:
                    page.get_by_role("button", name="Диалоги очистки").click()
                page.get_by_label("Название нового чата").fill("Общий диалог")
                page.locator("#cleaner-manual-new").click()
                pw.expect(page.locator(".manual-cleaner-title")).to_have_text("Общий диалог")
                pw.expect(page).to_have_url(re.compile(r"#/cleaner/[0-9a-f]{32}$"))
                chat = page.url.rsplit("/", 1)[1]
                prompt = page.locator("#cleaner-manual-prompt")
                prompt.fill("📧 test@example.org, проект Северное сияние")
                page.locator("#cleaner-manual-prompt-form button").click()
                email = page.locator('.manual-cleaner-sanitized mark[data-type="EMAIL"]')
                term = page.locator('.manual-cleaner-sanitized mark[data-type="TERM"]')
                pw.expect(email).to_have_text("<EMAIL_1>")
                page.locator(".manual-cleaner-rules summary").click()
                page.get_by_role("textbox", name="Фрагмент текста").fill("Северное сияние")
                page.get_by_role("button", name="Скрыть фрагмент").click()
                pw.expect(term).to_have_text("<TERM_1>")
                if width == 320:
                    reply = page.locator("#cleaner-manual-reply")
                    source = page.locator(".manual-cleaner-source")
                    pw.expect(prompt).to_be_visible()
                    pw.expect(reply).to_be_visible()
                    pw.expect(email).to_be_hidden()
                    mode = page.get_by_role("button", name="Два столбца", exact=True)
                    mode.tap()
                    pw.expect(mode).to_have_attribute("aria-pressed", "true")
                    pw.expect(prompt).to_be_visible()
                    pw.expect(reply).to_be_visible()
                    mode.click()
                    pw.expect(email).to_be_hidden()
                    prompt.fill("Черновик")
                    prompt.blur()
                    session = context.new_cdp_session(page)
                    _swipe(session, source, -120)
                    pw.expect(email).to_be_visible()
                    pw.expect(reply).to_be_visible()
                    pw.expect(prompt).to_be_visible()
                    pw.expect(source).to_be_hidden()
                    _swipe(session, page.locator(".manual-cleaner-sanitized"), 120)
                    pw.expect(prompt).to_be_visible()
                    pw.expect(prompt).to_have_value("Черновик")
                    page.get_by_role("button", name="Очищенный текст", exact=True).click()
                    pw.expect(email).to_be_visible()
                    _swipe(session, page.locator(".manual-cleaner-sanitized"), 0, 90)
                    pw.expect(reply).to_be_visible()
                page.evaluate("document.documentElement.dataset.theme = 'light'")
                pw.expect(email).to_have_css("background-color", "rgb(179, 229, 252)")
                pw.expect(term).to_have_css("background-color", "rgb(255, 249, 196)")
                page.evaluate("document.documentElement.dataset.theme = 'dark'")
                pw.expect(email).to_have_css("background-color", "rgb(18, 63, 87)")
                pw.expect(term).to_have_css("background-color", "rgb(77, 70, 20)")
                assert page.locator("html").evaluate("node => node.scrollWidth <= innerWidth")
                page.evaluate("location.hash = '#/help'")
                page.locator(".manual-cleaner").wait_for(state="detached")
                page.evaluate("location.hash = '#/cleaner'")
                pw.expect(page.locator(".manual-cleaner-title")).to_have_text("Общий диалог")
                pw.expect(page).to_have_url(live.url + f"/#/cleaner/{chat}")
                with page.expect_popup() as popup:
                    page.get_by_role("link", name="Открыть полный интерфейс Cleaner").click()
                direct = popup.value
                if width < 760:
                    direct.locator(".side .nav-toggle").click()
                direct.locator(f".chat-list a[href='/chats/{chat}']").click()
                pw.expect(direct.locator(".conversation h1")).to_have_text("Общий диалог")
                if width < 760:
                    direct.locator(".side .nav-toggle").click()
                direct.locator(".side-new input[name=title]").fill("Из Cleaner")
                direct.locator(".side-new button.primary").click()
                page.locator(".manual-cleaner-actions").get_by_role("button", name="Обновить", exact=True).click()
                if width < 760:
                    page.get_by_role("button", name="Диалоги очистки").click()
                page.locator(".manual-cleaner-list").get_by_text("Из Cleaner", exact=True).click()
                pw.expect(page.locator(".manual-cleaner-title")).to_have_text("Из Cleaner")
        finally:
            engine.close()
    conn = db.connect(live.db_path)
    try:
        assert conn.execute("SELECT COUNT(*) FROM cleaner_contexts WHERE user_id=? AND resource='manual'",
                            (uid,)).fetchone()[0] == 0
    finally:
        conn.close()


def _swipe(session, target, dx, dy=0):
    target.evaluate("node => node.scrollIntoView({block: 'center', behavior: 'instant'})")
    box = target.bounding_box()
    x = box["x"] + box["width"] / 2 - dx / 2
    y = box["y"] + box["height"] / 2
    session.send("Input.dispatchTouchEvent", {"type": "touchStart", "touchPoints": [{"x": x, "y": y}]})
    for step in range(1, 5):
        point = {"x": x + dx * step / 4, "y": y + dy * step / 4}
        session.send("Input.dispatchTouchEvent", {"type": "touchMove", "touchPoints": [point]})
    session.send("Input.dispatchTouchEvent", {"type": "touchEnd", "touchPoints": []})


@pytest.mark.parametrize("width", [320, 1280])
def test_cleaner_personal_settings(browser, live, cleaner_server, monkeypatch, width, tmp_path):
    url, real, _ = cleaner_server
    port = httpx.URL(url).port
    original = live.gw.handler

    def forward(request):
        if request.url.port != port:
            return original(request)
        response = real.request(request.method, str(request.url), headers=request.headers, content=request.content)
        return httpx.Response(response.status_code, headers=response.headers, content=response.content)

    monkeypatch.setattr(state.HTTP._transport, "handler", forward)
    login = f"cleaner-settings-{width}"
    live.add_user(login)
    connection = db.connect(live.db_path)
    connection.execute("UPDATE settings SET value = ? WHERE key = 'allowlist'",
                       (json.dumps(["10.77.1.15:4000", f"127.0.0.1:{port}"]),))
    connection.close()
    chat = '.settings-panel [data-section="chat"]'
    translate = '.settings-panel [data-section="translate"]'
    result = browser.drive(live.url + "/", [*signin(login), ("wait", READY),
        ("eval", "open", "location.hash = '#/settings/cleaner'"),
        ("wait", "document.querySelector('#cleaner-add-chat')"), ("click", "#cleaner-add-chat"),
        ("wait", "document.querySelector('#link-dialog[open]')"),
        ("eval", "kind", "document.querySelector('#link-dialog [name=kind]').value"),
        set_value('#link-dialog [name=base_url]', url),
        set_value('#link-dialog [name=token]', "ck_" + "A" * 43), ("click", "#link-save"),
        ("wait", f"document.querySelector('{chat} .link-refresh')"), ("click", chat + " .link-check"),
        ("wait", f"document.querySelector('{chat} .model-check[value=\"protected-model\"]')"),
        ("click", chat + ' .model-check[value="protected-model"]'),
        ("wait", f"!document.querySelector('{chat} .model-default').disabled"),
        ("click", chat + ' .model-default'),
        ("wait", f"document.querySelector('{chat} .model-default').checked"),
        ("eval", "noProbe", f"!document.querySelector('{chat} .model-probe')"),
        ("click", "#cleaner-add-translate"), ("wait", "document.querySelector('#link-dialog[open]')"),
        ("eval", "reuse", "document.querySelector('#link-dialog [name=existing]').value !== 'new'"),
        ("click", "#link-save"), ("wait", f"document.querySelector('{translate} .link-refresh')"),
        ("click", translate + ' .link-refresh'),
        ("wait", f"document.querySelector('{translate} .model-check')"),
        ("click", translate + ' .model-check'),
        ("wait", f"!document.querySelector('{translate} .model-default').disabled"),
        ("click", translate + ' .model-default'),
        ("wait", f"document.querySelector('{translate} .model-default').checked"),
        ("click", chat + ' .link-menu'), ("click", chat + ' .link-edit'),
        ("wait", "document.querySelector('#conn-dialog[open]')"),
        ("eval", "secretHidden", "document.querySelector('#conn-dialog [name=token]').value === ''"),
        set_value('#conn-dialog [name=name]', 'Мой Cleaner'), ("click", "#conn-save"),
        ("wait", f"document.querySelector('{chat} .link-name')?.textContent === 'Мой Cleaner'"),
        ("eval", "reload", "location.reload()"), ("wait", READY),
        ("wait", f"document.querySelector('{translate} .model-default')?.checked"),
        ("eval", "defaults", f"document.querySelector('{chat} .model-default').checked && document.querySelector('{translate} .model-default').checked"),
        ("eval", "fits", "document.documentElement.scrollWidth <= innerWidth"),
        ("screenshot", str(tmp_path / f"cleaner-settings-{width}.png")),
        ("eval", "connections", "fetch('/api/connections').then(r => r.json()).then(r => r.items.map(c => ({cleaner:c.cleaner, sections:c.sections, token:c.token})))"),
    ], width=width, mobile=width == 320)
    assert not result.get("failed"), result
    values = result["values"]
    assert values["kind"] == "cleaner"
    assert all(values[k] for k in ("reuse", "secretHidden", "defaults", "fits", "noProbe"))
    assert values["connections"] == [{"cleaner": True, "sections": ["chat", "translate"]}]
    assert not problems(result), problems(result)


@pytest.mark.parametrize("engine,width", [("chromium", 320), ("chromium", 1280), ("webkit", 320)], indirect=["engine"])
@pytest.mark.parametrize("local", [False, True])
def test_cleaner_review_edit_restore_and_copy(engine, live, cleaner_server, monkeypatch, width, tmp_path, local):
    from playwright.sync_api import expect

    url, real, _ = cleaner_server
    port = httpx.URL(url).port
    original = live.gw.handler

    async def forward(request):
        if request.url.port != port:
            return original(request)
        response = await asyncio.to_thread(real.request, request.method, str(request.url),
                                           headers=request.headers, content=request.content)
        return httpx.Response(response.status_code, headers=response.headers, content=response.content)

    monkeypatch.setattr(state.HTTP._transport, "handler", forward)
    login = f"cleaner-{engine.browser_type.name}-{width}-{'local' if local else 'cloud'}"
    uid = live.add_user(login)
    connection = db.connect(live.db_path)
    try:
        connection.execute("UPDATE settings SET value = ? WHERE key = 'allowlist'",
                           (json.dumps(["10.77.1.15:4000", f"127.0.0.1:{port}"]),))
        cid = connection.execute("INSERT INTO connections(user_id, name, kind, base_url, token_enc, sections, created,"
                                 " server_only, cleaner) VALUES (?, 'Cleaner', 'openai', ?, ?, '[]', 0, 1, 1)",
                                 (uid, url, security.encrypt("ck_" + "A" * 43))).lastrowid
        connection.execute("INSERT INTO section_links VALUES (?, 'chat', ?, '[\"protected-model\"]', 0)", (uid, cid))
        connection.execute("INSERT INTO section_defaults VALUES (?, 'chat', ?, 'protected-model')", (uid, cid))
    finally:
        connection.close()
    signed = httpx.post(live.url + "/login", data={"login": login, "password": "password-123"})
    assert signed.status_code == 303
    cookie = "; ".join(f"{key}={value}" for key, value in signed.cookies.items())
    context, page = shell(engine, live, cookie, width=width, height=568 if width == 320 else 900,
                          touch=width == 320, locale="ru-RU")
    with context:
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.on("console", lambda message: errors.append(message.text) if message.type == "error" else None)

        def tap(selector):
            target = page.locator(selector)
            if width == 320:
                target.tap()
            else:
                target.click()

        tap("#chat-new")
        page.locator("#chat-input").fill("Почта ivan@contoso.ru, проект Северное сияние")
        tap("#send")
        preview = page.locator("#cleaner-preview-dialog")
        text = preview.locator(".cleaner-preview-text")
        expect(preview).to_be_visible()
        expect(text).to_contain_text("<EMAIL_1>")
        expect(text).not_to_contain_text("ivan@contoso.ru")
        expect(page.locator(".msg.assistant")).to_have_count(0)
        tap("#cleaner-edit summary")
        page.locator("#cleaner-fragment").fill("Северное сияние")
        tap("#cleaner-mask")
        expect(text).to_contain_text("<TERM_1>")
        expect(text).not_to_contain_text("Северное сияние")
        if local:
            tap("#cleaner-local")
            expect(page.locator("#cleaner-confirm")).to_contain_text("оригиналы")
            expect(preview).to_contain_text("ivan@contoso.ru")
            expect(preview).to_contain_text("127.0.0.1:30000")
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        assert preview.evaluate("el => el.scrollWidth <= el.clientWidth")
        # WebKit's Playwright screenshot helper inserts an inline stylesheet blocked by Studio CSP.
        # The viewport and dialog bounds above are measured in both engines.
        if engine.browser_type.name != "webkit":
            page.screenshot(path=str(tmp_path / f"cleaner-review-{width}.png"), caret="initial")
        tap("#cleaner-confirm")
        answer = page.locator(".msg.assistant .md")
        expect(answer).to_contain_text("Локально: ivan@contoso.ru" if local else "Ответ ivan@contoso.ru")
        tap(".msg-cleaner-view")
        if not local:
            expect(answer).to_contain_text("Ответ <EMAIL_1>")

        # «Очищенная копия» доступна и для своего сообщения.
        copy = page.locator("#cleaner-copy-dialog[open] .cleaner-copy-text")
        page.locator(".msg.user").dispatch_event("contextmenu")
        tap("#msg-menu .msg-cleaner-copy")
        expect(copy).to_have_value(re.compile(r"^Почта "))
        expect(copy).not_to_have_value(re.compile("ivan@contoso.ru"))
        tap("#cleaner-copy-dialog .dialog-close")
        tap(".msg.assistant .msg-cleaner-copy")
        expect(copy).to_be_visible()
        expect(copy).not_to_have_value(re.compile("ivan@contoso.ru"))
        assert not problems({"log": errors}), errors
