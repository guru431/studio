"""Browser acceptance with both real services and a synthetic cloud, desktop and narrow phone."""
import asyncio
import json
from dataclasses import replace

import httpx
import pytest

import config
import db
import security
import state
from test_cleaner_contract import MANUAL_KEY, cleaner_server
from test_cleaner_oidc import CLIENT_SECRET, signing_key
from test_ui_browser import READY, browser, live, problems, set_value, signin

pytestmark = [pytest.mark.integration, pytest.mark.timeout(90)]


@pytest.mark.parametrize(("width", "cleaner_server"), [
    (320, False), (1280, False), (320, "manual-sso"), (1280, "manual-sso"),
], indirect=["cleaner_server"])
def test_manual_cleaner_copy_and_restore_across_reload(browser, live, cleaner_server, monkeypatch,
                                                     width, tmp_path, signing_key):
    url, real, ca = cleaner_server
    automatic = ca is not None
    port = httpx.URL(url).port
    fallback = live.gw.handler

    async def forward(request):
        if request.url.port != port:
            return fallback(request)
        response = await asyncio.to_thread(real.request, request.method, str(request.url),
                                           headers=request.headers, content=request.content)
        return httpx.Response(response.status_code, headers=response.headers, content=response.content)

    monkeypatch.setattr(state.HTTP._transport, "handler", forward)
    if automatic:
        provider = config.CleanerOidc(state.CFG.origin, url + "/login/studio/callback", CLIENT_SECRET, signing_key)
        monkeypatch.setattr(state, "CFG", replace(state.CFG, cleaner_oidc=provider))
    mode = "sso" if automatic else "key"
    login = f"manual-cleaner-{mode}-{width}"
    uid = live.add_user(login)
    conn = db.connect(live.db_path)
    try:
        conn.execute("UPDATE settings SET value = ? WHERE key = 'allowlist'", (json.dumps([f"127.0.0.1:{port}"]),))
    finally:
        conn.close()
    drawer = [('click', '[aria-controls="cleaner-manual-sidebar"]')] if width == 320 else []
    if not automatic:
        headers = {"Authorization": f"Bearer {MANUAL_KEY}"}
        native = real.post(url + "/api/v1/chats", json={"title": "Чат из Cleaner"}, headers=headers)
        assert native.status_code == 201, native.text
        native_id = native.json()["id"]
        added = real.post(f"{url}/api/v1/chats/{native_id}/texts", json={"text": "Почта native@example.org", "wait": 5},
                          headers=headers)
        assert added.status_code == 200, added.text
        open_native = [*drawer, ("click", f"a[href='#/cleaner/{native_id}?source=cleaner']"),
            ("wait", "document.querySelector('.manual-cleaner-title')?.textContent === 'Чат из Cleaner'"
                     " && document.querySelector('.manual-cleaner-sanitized')"),
            ("eval", "native", "document.querySelector('.manual-cleaner-sanitized').textContent"),
            ("eval", "openCleaner", "document.querySelector('.manual-cleaner-content a').href"),
            ("eval", "nativeReadOnly", "!document.querySelector('#cleaner-manual-prompt, #cleaner-delete-dialog')")]
    else:
        open_native = []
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
    result = browser.drive(live.url + "/#/cleaner", [*signin(login), ("wait", READY), *([] if automatic else setup),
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
    if not automatic:
        assert values["native"] == "Почта <EMAIL_1>" and values["nativeReadOnly"]
        assert values["openCleaner"] == f"{url}/chats/{native_id}"
    assert not problems(result), problems(result)
    if automatic:
        conn = db.connect(live.db_path)
        try:
            assert conn.execute("SELECT COUNT(*) FROM cleaner_manual_access WHERE user_id=?", (uid,)).fetchone()[0] == 0
            context = conn.execute("SELECT connection_id, token_enc FROM cleaner_contexts"
                                   " WHERE resource='manual' AND user_id=?", (uid,)).fetchone()
            assert context["connection_id"] == 0 and security.decrypt(context["token_enc"]).startswith("sd1_")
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
