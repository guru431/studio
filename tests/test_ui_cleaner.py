"""Browser acceptance with both real services and a synthetic cloud, desktop and narrow phone."""
import asyncio
import json
import re
import sqlite3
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
from test_ui_browser import READY, browser, live, problems, set_value, signin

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
      return { alongside: right.left >= left.right, stacked: right.top >= left.bottom };
    })()"""
    result = browser.drive(live.url + "/#/cleaner", [*signin(login), ("wait", READY), *setup,
        ("wait", f"document.querySelector('{create}')?.disabled === false"),
        ("click", create),
        ("wait", "document.querySelector('#cleaner-manual-prompt')"),
        ("eval", "replyBeforeCopy", "document.querySelector('#cleaner-manual-reply').disabled"),
        set_value("#cleaner-manual-prompt", "Почта test@example.org"),
        ("click", "#cleaner-manual-prompt-form button[type=submit]"),
        ("wait", "document.querySelector('#cleaner-manual-copy')"),
        ("eval", "preview", "document.querySelector('.manual-cleaner-sanitized').textContent"),
        ("eval", "geometry", pair_geometry),
        ("eval", "fits", "document.documentElement.scrollWidth <= innerWidth"),
        ("eval", "titleFits", "document.querySelector('.manual-cleaner h1').scrollWidth <= document.querySelector('.manual-cleaner h1').clientWidth"),
        ("screenshot", str(tmp_path / f"manual-cleaner-{width}.png")),
        ("click", "#cleaner-manual-copy"),
        ("wait", "document.querySelector('#cleaner-manual-reply')?.disabled === false"),
        ("eval", "reload", "location.reload()"),
        ("wait", "document.querySelector('#cleaner-manual-reply')?.disabled === false"),
        set_value("#cleaner-manual-reply", "Ответ для <EMAIL_1>"),
        ("click", "#cleaner-manual-reply-form button[type=submit]"),
        ("wait", "document.querySelector('.manual-cleaner-answer textarea')"),
        ("eval", "restored", "document.querySelector('.manual-cleaner-answer textarea').value"),
        ("eval", "raw", "document.querySelector('.manual-cleaner-pair:last-child .manual-cleaner-text').textContent"),
        ("eval", "continue", "document.querySelector('#cleaner-manual-prompt')?.disabled === false"),
        *drawer, ("wait", "document.querySelector('.manual-cleaner-list [aria-current=page]')"),
        ("click", "#cleaner-manual-settings"),
        ("wait", "document.querySelector('#cleaner-settings-dialog[open]')"),
        ("eval", "settings", "location.hash.startsWith('#/cleaner/')"),
        ("click", "#cleaner-settings-dialog .dialog-close"),
        *open_native,
    ], width=width, mobile=width == 320)
    assert not result.get("failed"), result
    values = result["values"]
    assert values["fits"] and values["titleFits"] and values["continue"] and values["settings"] and values["replyBeforeCopy"]
    assert values["geometry"]["stacked" if width == 320 else "alongside"]
    assert "<EMAIL_1>" in values["preview"] and "test@example.org" not in values["preview"]
    assert values["restored"] == "Ответ для test@example.org" and values["raw"] == "Ответ для <EMAIL_1>"
    assert values["native"] == "Почта <EMAIL_1>" and values["nativeWritable"]
    assert values["openCleaner"] == f"{url}/chats/{native_id}"
    assert not problems(result), problems(result)


@pytest.mark.parametrize("cleaner_server", ["manual-sso"], indirect=True)
def test_cleaner_uses_studio_when_browser_rejects_cleaner_certificate(live, cleaner_server, monkeypatch, signing_key):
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
                failures = []
                page.on("requestfailed", lambda request: failures.append(request.failure)
                        if request.url.startswith(url + "/studio/workspace") else None)
                page.goto(live.url + "/#/cleaner")
                page.locator("#login").fill(login)
                page.locator("#password").fill("password-123")
                page.locator("#submit").click()
                pw.expect(page.locator("#cleaner-manual-new")).to_be_enabled(timeout=8000)
                assert any("ERR_CERT_AUTHORITY_INVALID" in error for error in failures)
                pw.expect(page.locator(".cleaner-workspace-frame")).to_have_count(0)
                page.get_by_label("Название нового чата").fill("Рабочая очистка")
                page.locator("#cleaner-manual-new").click()
                page.locator("#cleaner-manual-prompt").fill("Почта test@example.org")
                page.locator("#cleaner-manual-prompt-form button").click()
                pw.expect(page.locator(".manual-cleaner-sanitized mark")).to_have_text("<EMAIL_1>")
                page.evaluate("location.hash = '#/help'")
                page.locator(".manual-cleaner").wait_for(state="detached")
                page.evaluate("location.hash = '#/cleaner'")
                pw.expect(page.locator(".manual-cleaner-title")).to_have_text("Рабочая очистка")
                pw.expect(page.locator(".cleaner-workspace-frame")).to_have_count(0)
                assert len(failures) == 1
        finally:
            engine.close()


@pytest.mark.parametrize("cleaner_server", ["manual-sso"], indirect=True)
@pytest.mark.parametrize("width", [320, 1280])
def test_cleaner_workspace_shares_the_native_dialog_and_restores_selection(live, cleaner_server, monkeypatch,
                                                                   signing_key, tmp_path, width):
    pw = pytest.importorskip("playwright.sync_api")
    executable = find_browser()
    if executable is None:
        pytest.skip("нужен Chromium")
    url, _, _ = cleaner_server
    port = httpx.URL(url).port
    oidc = config.CleanerOidc(live.url, url + "/login/studio/callback", CLIENT_SECRET, signing_key)
    monkeypatch.setattr(state, "CFG", replace(state.CFG, cleaner_oidc=oidc))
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
            with engine.new_context(ignore_https_errors=True, viewport={"width": width, "height": 900}) as context:
                page = context.new_page()
                page.set_default_timeout(12000)
                page.goto(live.url + "/#/cleaner")
                page.locator("#login").fill(login)
                page.locator("#password").fill("password-123")
                page.locator("#submit").click()
                frame = page.frame_locator(".cleaner-workspace-frame")
                frame.locator("body[data-workspace-origin] .side-new").wait_for()
                frame.locator(".side-new input[name=title]").fill("Общий диалог")
                frame.locator(".side-new button.primary").click()
                pw.expect(frame.locator(".conversation h1")).to_have_text("Общий диалог")
                pw.expect(page).to_have_url(re.compile(r"#/cleaner/[0-9a-f]{32}$"))
                chat = page.url.rsplit("/", 1)[1]
                frame.locator("textarea[name=text]").fill("Почта test@example.org")
                frame.locator("form[action$='/input'] button").click()
                pw.expect(frame.locator(".conversation-feed mark").first).to_have_text("<EMAIL_1>")
                copy = frame.locator(".conversation-feed [data-copy]").first
                copy.click()
                pw.expect(copy).to_have_attribute("data-state", "done")
                frame.locator("a[href*='/items/']").first.click()
                frame.locator("#original mark").first.wait_for()
                assert frame.locator("html").evaluate("node => node.scrollWidth <= innerWidth")
                page.evaluate("location.hash = '#/help'")
                page.locator(".cleaner-workspace-frame").wait_for(state="detached")
                page.evaluate("location.hash = '#/cleaner'")
                pw.expect(frame.locator(".conversation h1")).to_have_text("Общий диалог")
                pw.expect(page).to_have_url(live.url + f"/#/cleaner/{chat}")
                with closing(sqlite3.connect(tmp_path / "cleaner.db")) as cleaner, cleaner:
                    cleaner.execute("UPDATE users SET role='admin' WHERE login=?", (login,))
                frame.locator(".conversation h1").evaluate("() => location.reload()")
                frame.locator("a[href='/settings']").click()
                frame.locator("a[href='/settings/dictionary']").first.wait_for()
                direct = context.new_page()
                direct.goto(url + f"/chats/{chat}")
                assert direct.url.endswith("/login")
                direct.goto(url + "/login/studio")
                direct.locator(f".chat-list a[href='/chats/{chat}']").click()
                pw.expect(direct.locator(".conversation h1")).to_have_text("Общий диалог")
                direct.locator(".side-new input[name=title]").fill("Из Cleaner")
                direct.locator(".side-new button.primary").click()
                frame.locator("a[href='/chats']").first.click()
                frame.locator(".chat-list a").get_by_text("Из Cleaner", exact=True).click()
                pw.expect(frame.locator(".conversation h1")).to_have_text("Из Cleaner")
        finally:
            engine.close()
    conn = db.connect(live.db_path)
    try:
        assert conn.execute("SELECT COUNT(*) FROM cleaner_contexts WHERE user_id=? AND resource='manual'",
                            (uid,)).fetchone()[0] == 0
    finally:
        conn.close()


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


@pytest.mark.parametrize("width", [320, 1280])
@pytest.mark.parametrize("local", [False, True])
def test_cleaner_review_edit_restore_and_copy(browser, live, cleaner_server, monkeypatch, width, tmp_path, local):
    url, real, _ = cleaner_server
    port = httpx.URL(url).port
    original = live.gw.handler

    def forward(request):
        if request.url.port != port:
            return original(request)
        response = real.request(request.method, str(request.url), headers=request.headers, content=request.content)
        return httpx.Response(response.status_code, headers=response.headers, content=response.content)

    monkeypatch.setattr(state.HTTP._transport, "handler", forward)
    login = f"cleaner-{width}-{'local' if local else 'cloud'}"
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
    result = browser.drive(live.url + "/", [*signin(login), ("wait", READY),
        ("wait", "document.querySelector('#chat-input') && !document.querySelector('#send').disabled"),
        set_value("#chat-input", "Почта ivan@contoso.ru, проект Северное сияние"), ("click", "#send"),
        ("wait", "document.querySelector('#cleaner-preview-dialog[open]')"),
        ("eval", "preview", "document.querySelector('.cleaner-preview-text').textContent"),
        ("eval", "notSent", "!document.querySelector('.msg.assistant')"),
        ("click", "#cleaner-edit summary"), set_value("#cleaner-fragment", "Северное сияние"),
        ("click", "#cleaner-mask"),
        ("wait", "document.querySelector('.cleaner-preview-text')?.textContent.includes('<TERM_1>')"),
        ("eval", "fixed", "document.querySelector('.cleaner-preview-text').textContent"),
        *([("click", "#cleaner-local"),
           ("wait", "document.querySelector('#cleaner-confirm')?.textContent.includes('оригиналы')"),
           ("eval", "localPreview", "document.querySelector('#cleaner-preview-dialog').textContent")]
          if local else []),
        ("eval", "fits", "document.documentElement.scrollWidth <= innerWidth && document.querySelector('#cleaner-preview-dialog').scrollWidth <= document.querySelector('#cleaner-preview-dialog').clientWidth"),
        ("screenshot", str(tmp_path / f"cleaner-review-{width}.png")), ("click", "#cleaner-confirm"),
        ("wait", "document.querySelector('.msg-cleaner-view')"),
        ("eval", "restored", "document.querySelector('.msg.assistant .md')?.textContent || document.querySelector('#messages').textContent"),
        ("click", ".msg-cleaner-view"),
        ("eval", "raw", "document.querySelector('#messages').textContent"),
        # 02:F2: «Очищенная копия» и у своего сообщения — без обращения к модели
        ("click", ".msg.user .msg-cleaner-copy"), ("wait", "document.querySelector('#cleaner-copy-dialog[open]')"),
        ("eval", "userCopy", "document.querySelector('.cleaner-copy-text').value"),
        ("click", "#cleaner-copy-dialog .dialog-close"), ("wait", "!document.querySelector('#cleaner-copy-dialog')"),
        ("click", ".msg.assistant .msg-cleaner-copy"), ("wait", "document.querySelector('#cleaner-copy-dialog[open]')"),
        ("eval", "copy", "document.querySelector('.cleaner-copy-text').value"),
    ], width=width, mobile=width == 320)
    assert not result.get("failed"), result
    values = result["values"]
    assert "ivan@contoso.ru" not in values["preview"] and "<EMAIL_1>" in values["preview"]
    assert values["notSent"] and values["fits"]
    assert "Северное сияние" not in values["fixed"] and "<TERM_1>" in values["fixed"]
    assert ("Локально: ivan@contoso.ru" if local else "Ответ ivan@contoso.ru") in values["restored"]
    if local:
        assert "ivan@contoso.ru" in values["localPreview"] and "127.0.0.1:30000" in values["localPreview"]
    else:
        assert "Ответ <EMAIL_1>" in values["raw"]
    assert "ivan@contoso.ru" not in values["copy"]
    assert values["userCopy"].startswith("Почта ") and "ivan@contoso.ru" not in values["userCopy"]
    assert not problems(result), problems(result)
