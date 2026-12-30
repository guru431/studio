"""Страница шлюза Cleaner в настоящем браузере, 320 и 1280 px: блок «Cleaner» панели (адрес, служебный ключ не
показывается, флажок, проверка связи, предупреждения), переключатель «Через Cleaner» в меню «⋯» подключения
(включается и выключается, в принудительном режиме — заблокирован с пояснением), признак диалога, подпись ответа и
окно «Что получила модель» с запросом в заменах. Cleaner — `FakeCleanerGateway` на адресе из списка, узел
провайдера — AssertionError."""
import json

import pytest

import db
from fakes import FakeCleanerGateway
from test_ui_browser import (ANSWERED, API, EXA_KEY_SET, LAST_ANSWER, NO_OVERFLOW, READY, WEB_TOGGLE,  # noqa: F401
                             browser, go, live, open_new_chat, problems, set_value, signin)
from test_ui_chat_focus import focus_browser
from test_ui_chat_shares import owner
from test_ui_webkit import pw

pytestmark = [pytest.mark.integration, pytest.mark.timeout(300)]

ADDRESS = "https://10.77.1.20:5464"
KEY = "ck_" + "u" * 43
PROVIDER = "https://api.cloud.test/v1"


@pytest.fixture
def cleaner(live):
    """Cleaner в списке разрешённых и на подменённом узле; самопроверка без провайдера отвечает пунктами."""
    gw = FakeCleanerGateway(KEY)
    gw.masks = {"Ивану": "<PERSON_1>"}
    live.gw.hosts["10.77.1.20:5464"] = gw.handler
    live.gw.hosts["api.cloud.test:443"] = gw.provider
    connection = db.connect(live.db_path)
    connection.execute("UPDATE settings SET value = ? WHERE key = 'allowlist'",
                       (json.dumps(["10.77.1.15:4000", "10.77.1.20:5464"]),))
    connection.close()
    yield gw
    live.gw.hosts.pop("10.77.1.20:5464", None)
    live.gw.hosts.pop("api.cloud.test:443", None)


def call(name, body):
    """Шаг: запрос API от вошедшей учётки (CSRF — api.js), значение — ответ."""
    return ("eval", name, f"(async () => {{ const m = {API}; return m.api({body}); }})()")


def press(card, selector):
    """Шаг: нажатие на элемент своей карточки подключения (в разделе есть и шлюз srvllm)."""
    return ("eval", "press", f"{card}.querySelector({selector!r}).click()")


DIALOG = "document.querySelector('#cleaner-sent-dialog[open]')"


@pytest.mark.parametrize(("section", "width"), [("chat", 320), ("translate", 1280)])
def test_add_connection_via_cleaner(browser, live, cleaner, section, width):
    name = f"Облачный API ({section})"
    checkbox = '#link-dialog [name="via_cleaner"]'
    control = f"document.querySelector({checkbox!r})"
    visible = f"Boolean({control}?.getClientRects().length)"
    kind = '#link-dialog [name="kind"]'
    result = browser.drive(live.url + "/", [*signin(), ("wait", READY),
        call("configure", f"'PUT', '/api/admin/cleaner', {{ base_url: {ADDRESS!r}, key: {KEY!r}, forced: false }}"),
        *go(f"settings/{section}"), ("wait", "document.querySelector('#link-add')"),
        ("click", "#link-add"), ("wait", visible),
        ("eval", "unchecked", f"!{control}.checked"),
        ("click", checkbox), set_value(kind, "srvllm"),
        ("eval", "hiddenOnGateway", f"!{visible}"), set_value(kind, "openai"),
        set_value('#link-dialog [name="name"]', name), set_value('#link-dialog [name="base_url"]', PROVIDER),
        set_value('#link-dialog [name="token"]', 'cloud-key'), ("eval", "fits", NO_OVERFLOW),
        ("click", "#link-save"), ("wait", "!document.querySelector('#link-dialog[open]') && document.querySelector('.link-routed')"),
        ("eval", "saved", f"""(async () => {{ const m = {API};
          const c = (await m.api('GET', '/api/connections')).items.find(item => item.name === {name!r});
          await m.api('DELETE', '/api/connections/' + c.id);
          return [c.via_cleaner, c.routed, c.sections]; }})()"""),
        *go("settings/photo"), ("wait", "document.querySelector('#link-add')"),
        ("click", "#link-add"), ("wait", "document.querySelector('#link-dialog [name=kind]')"),
        set_value('#link-dialog [name="existing"]', "new"),
        ("eval", "hiddenInPhoto", f"!{visible}"),
        call("unset", "'PUT', '/api/admin/cleaner', { base_url: '', key: null, forced: false }"),
    ], width=width, mobile=width == 320)
    assert not result.get("failed"), result
    values = result["values"]
    assert values["unchecked"] and values["hiddenOnGateway"] and values["fits"] and values["hiddenInPhoto"]
    assert values["saved"] == [True, True, [section]]
    assert not problems(result), problems(result)


@pytest.mark.parametrize("width", [320, 1280])
def test_cleaner_gateway_page(browser, live, cleaner, width):
    masked = cleaner._masked

    def tool_history(body):
        sent = masked(body)
        sent["messages"].extend([
            {"role": "assistant", "content": "", "tool_calls": [
                {"id": "call-1", "function": {"name": "lookup", "arguments": '{"q":"<PERSON_1>"}'}}]},
            {"role": "tool", "content": "Готово", "tool_call_id": "call-1", "name": "lookup"},
        ])
        return sent

    cleaner._masked = tool_history
    mobile = width == 320
    card = f"document.querySelector('.link[data-conn=\"' + sessionStorage.cid + '\"]')"
    toggle = f"{card}.querySelector('.link-cleaner')"
    steps = [*signin(), ("wait", READY),
        # Cleaner не настроен: переключателя у внешнего подключения нет
        call("reset", "'PUT', '/api/admin/cleaner', { base_url: '', key: null, forced: false }"),
        ("eval", "cid", f"""(async () => {{ const m = {API};
          const c = await m.api('POST', '/api/connections', {{ name: 'Облако {width}', kind: 'openai',
            base_url: {PROVIDER!r}, token: 'cloud-key', sections: ['chat'] }});
          await m.api('PUT', '/api/sections/chat/links/' + c.id, {{ models: ['gpt-x'] }});
          await m.loadMe(); sessionStorage.cid = c.id; return c.id; }})()"""),
        # блок «Cleaner» панели: адрес и ключ, ключ после сохранения не показывается
        *go("admin"), ("wait", "document.querySelector('#cleaner-key')?.placeholder"),
        ("eval", "forcedOff", "document.querySelector('#cleaner-forced').disabled"),
        ("eval", "notes", "[document.querySelector('#cleaner-private-note').textContent,"
                          " document.querySelector('#cleaner-forced-note').textContent]"),
        set_value("#cleaner-url", ADDRESS), set_value("#cleaner-key", KEY),
        ("eval", "forcedReady", "!document.querySelector('#cleaner-forced').disabled"),
        ("click", "#cleaner-save"), ("wait", "document.querySelector('#cleaner-status').classList.contains('ok')"),
        ("eval", "afterSave", "[document.querySelector('#cleaner-url').value, document.querySelector('#cleaner-key').value,"
                              f" document.body.innerHTML.includes({KEY!r})]"),
        ("click", "#cleaner-check"), ("wait", "document.querySelector('#cleaner-checks li')"),
        ("eval", "checked", "[document.querySelector('#cleaner-status').className,"
                            " document.querySelector('#cleaner-checks').textContent]"),
        ("click", "#cleaner-forced"), ("click", "#cleaner-save"),
        ("wait", "document.querySelector('#cleaner-status').classList.contains('ok')"
                 " && document.querySelector('#cleaner-forced').checked"),
        ("eval", "saved", "fetch('/api/admin/cleaner').then((r) => r.text())"),
        ("eval", "adminFits", NO_OVERFLOW),
        # принудительный режим: в меню «⋯» переключатель включён и заблокирован, с пояснением
        *go("settings/chat"), ("wait", f"{card}?.querySelector('.link-menu')"),
        press(card, '.link-menu'),
        ("wait", f"{toggle} && !{card}.querySelector('.link-actions').hidden"),
        ("eval", "locked", f"[{toggle}.checked, {toggle}.disabled, {card}.querySelector('.link-cleaner-note').textContent,"
                           f" !!{card}.querySelector('.link-routed')]"),
        ("eval", "settingsFits", NO_OVERFLOW),
        # флажок снят: переключатель свободен — включить и выключить
        call("unforce", f"'PUT', '/api/admin/cleaner', {{ base_url: {ADDRESS!r}, key: null, forced: false }}"),
        ("eval", "reload", "location.reload()"), ("wait", READY),
        ("wait", f"{card}?.querySelector('.link-menu')"), press(card, '.link-menu'),
        ("wait", f"{toggle} && !{toggle}.disabled"),
        ("eval", "free", f"[{toggle}.checked, !!{card}.querySelector('.link-routed')]"),
        press(card, '.link-cleaner'),
        ("wait", f"{card}?.querySelector('.link-routed')"),
        ("eval", "on", "fetch('/api/connections').then((r) => r.json()).then((r) => r.items.map((c) => c.via_cleaner))"),
        press(card, '.link-menu'), ("wait", f"{toggle}?.checked && !{toggle}.disabled"),
        press(card, '.link-cleaner'),
        ("wait", f"{card} && !{card}.querySelector('.link-routed')"),
        ("eval", "off", "fetch('/api/connections').then((r) => r.json()).then((r) => r.items.map((c) => c.via_cleaner))"),
        call("again", "'PATCH', '/api/connections/' + sessionStorage.cid, { via_cleaner: true }"),
        # диалог через Cleaner: признак в шапке, подпись ответа, окно «Что получила модель»
        *open_new_chat(mobile), ("click", "#model-chip"),
        ("wait", "document.querySelector('.model-option[data-model=\"gpt-x\"]')"),
        ("click", ".model-option[data-model=\"gpt-x\"]"),
        ("wait", "document.querySelector('#model-chip').textContent.includes('gpt-x')"),
        ("eval", "draftTag", "!document.querySelector('#chat-routed').hidden"),
        ("type", "#chat-input", "Позвони Ивану"), ("press", "Enter"),
        ("wait", ANSWERED), ("wait", f"{LAST_ANSWER}.querySelector('.msg-cleaner-sent')"),
        ("eval", "label", f"{LAST_ANSWER}.querySelector('.msg-model').textContent"),
        ("eval", "tag", "[!document.querySelector('#chat-routed').hidden, document.querySelector('#chat-routed').title]"),
        ("click", "#messages .msg.assistant:last-child .msg-cleaner-sent"), ("wait", DIALOG),
        ("eval", "sent", f"[{DIALOG}.querySelector('.cleaner-sent-text').textContent,"
                         f" {DIALOG}.querySelector('.cleaner-sent-text').innerHTML.includes('&lt;PERSON_1&gt;'),"
                         f" {DIALOG}.textContent.includes('Люди: 1')]"),
        ("eval", "collapsed", f"!{DIALOG}.querySelector('.cleaner-sent-calls').open"),
        ("click", ".cleaner-sent-calls summary"), ("wait", f"{DIALOG}.querySelector('.cleaner-sent-calls[open]')"),
        ("eval", "toolCalls", f"JSON.parse({DIALOG}.querySelector('.cleaner-sent-calls pre').textContent)"),
        ("eval", "chatFits", NO_OVERFLOW),
        ("press", "Escape"), ("wait", f"!{DIALOG}"),
        call("cleanup", "'DELETE', '/api/connections/' + sessionStorage.cid"),
        call("unset", "'PUT', '/api/admin/cleaner', { base_url: '', key: null, forced: false }"),
    ]
    result = browser.drive(live.url + "/", steps, width=width, mobile=mobile)
    assert not result.get("failed"), result
    v = result["values"]
    assert v["forcedOff"] is True and v["forcedReady"] is True
    assert "частные адреса" in v["notes"][0].lower() and "Open WebUI" in v["notes"][1]
    assert v["afterSave"] == [ADDRESS, "", False]
    assert "ok" in v["checked"][0] and "ключ действует" in v["checked"][1]
    assert json.loads(v["saved"]) == {"base_url": ADDRESS, "key_set": True, "forced": True, "web": False,
                                      "reenter": False}
    assert v["locked"][:2] == [True, True] and "заблокирован" in v["locked"][2] and v["locked"][3] is True
    assert v["free"] == [False, False] and True in v["on"] and True not in v["off"]
    assert v["draftTag"] is True and v["tag"] == [True, "Диалог идёт через Cleaner"]
    assert v["label"] == "gpt-x · через Cleaner"
    text, escaped, counts = v["sent"]
    assert "Позвони <PERSON_1>" in text and "Ивану" not in text and escaped and counts
    assert v["collapsed"] and "Идентификатор вызова: call-1" in text and "Инструмент (lookup)" in text
    assert json.loads(v["toolCalls"][0]["function"]["arguments"]) == {"q": "<PERSON_1>"}
    assert v["adminFits"] and v["settingsFits"] and v["chatFits"]
    assert cleaner.turns and cleaner.sent_reads and cleaner.checked
    assert all(r.headers["x-cleaner-key"] == KEY and "authorization" not in r.headers for r in cleaner.sent_reads)
    assert not problems(result), problems(result)


NOTE = "document.querySelector('#cleaner-owui-note')"
CHIP = "document.querySelector('#model-chip')"


@pytest.mark.parametrize("width", [320, 1280])
def test_cleaner_waits_for_settings_and_retries(focus_browser, live, width):
    client, cookie, _ = owner(live)
    client.close()
    mobile = width == 320
    with focus_browser.new_context(viewport={"width": width, "height": 720}, has_touch=mobile,
                                   extra_http_headers={"Cookie": cookie}, service_workers="block") as context:
        page = context.new_page()
        page.set_default_timeout(10000)
        endpoint = live.url + "/api/admin/cleaner"
        pending = []
        page.route(endpoint + "**", lambda route: pending.append(route))
        with page.expect_request(endpoint):
            page.goto(live.url + "/#/admin", wait_until="commit")
        controls = page.locator("#admin-cleaner input, #cleaner-save, #cleaner-check")

        def locked(*, checked=False):
            assert controls.evaluate_all("nodes => nodes.length === 6 && nodes.every(n => n.disabled)")
            page.evaluate("""() => {
              for (const id of ['cleaner-web', 'cleaner-save', 'cleaner-check']) document.getElementById(id).click();
            }""")
            assert page.locator("#cleaner-web").is_checked() == checked

        locked()
        assert [route.request.method for route in pending] == ["GET"]
        pending.pop().fulfill(status=503, json={"detail": "Недоступно"})
        retry = page.locator("#cleaner-status button")
        pw.expect(retry).to_have_text("Повторить")
        locked()
        assert not pending
        retry.scroll_into_view_if_needed()
        assert retry.evaluate("b => b.scrollWidth <= b.clientWidth && b.scrollHeight <= b.clientHeight")
        with page.expect_request(endpoint):
            retry.tap() if mobile else retry.click()
        pw.expect(retry).to_have_count(0)
        locked()
        assert [route.request.method for route in pending] == ["GET"]
        saved = {"base_url": ADDRESS, "key_set": True, "forced": False, "web": False, "reenter": False}
        pending.pop().fulfill(json=saved)
        web = page.locator("#cleaner-web")
        pw.expect(web).to_be_enabled()
        assert controls.evaluate_all("nodes => nodes.every(n => !n.disabled)")
        pw.expect(page.locator("#cleaner-status")).to_be_empty()
        web.check()
        save = page.locator("#cleaner-save")
        with page.expect_request(endpoint):
            save.tap() if mobile else save.click()
        locked(checked=True)
        assert [route.request.method for route in pending] == ["PUT"]
        put = pending.pop()
        assert put.request.post_data_json == {"base_url": ADDRESS, "key": None, "forced": False, "web": True}
        put.fulfill(json={**saved, "web": True})
        pw.expect(page.locator("#cleaner-status")).to_have_text("Сохранено")
        assert not pending
        assert page.evaluate(NO_OVERFLOW)


@pytest.mark.parametrize("width", [320, 1280])
def test_web_only_through_cleaner_page(browser, live, cleaner, width):
    """Флажок «Веб и внешние MCP — только через Cleaner»: в панели — с предупреждением об Open WebUI, пока отмечен;
    новый диалог шлюза srvllm — кнопка «Интернет» выключена с подсказкой, диалог через Cleaner — кнопка доступна;
    в «Open WebUI» — то же предупреждение."""
    mobile = width == 320
    steps = [*signin(), ("wait", READY), ("eval", "exa", EXA_KEY_SET),
        call("set", f"'PUT', '/api/admin/cleaner', {{ base_url: {ADDRESS!r}, key: {KEY!r}, forced: false }}"),
        ("eval", "cid", f"""(async () => {{ const m = {API};
          const c = await m.api('POST', '/api/connections', {{ name: 'Облако веб {width}', kind: 'openai',
            base_url: {PROVIDER!r}, token: 'cloud-key', sections: ['chat'] }});
          await m.api('PUT', '/api/sections/chat/links/' + c.id, {{ models: ['gpt-web'] }});
          await m.api('PATCH', '/api/connections/' + c.id, {{ via_cleaner: true }});
          sessionStorage.cid = c.id; return c.id; }})()"""),
        # панель: флажок, предупреждение об Open WebUI — пока он отмечен
        *go("admin"), ("wait", "document.querySelector('#cleaner-web') && !document.querySelector('#cleaner-web').disabled"),
        ("eval", "noteOff", f"{NOTE}.hidden"),
        ("click", "#cleaner-web"), ("eval", "noteOn", f"[!{NOTE}.hidden, {NOTE}.textContent]"),
        ("click", "#cleaner-save"), ("wait", "document.querySelector('#cleaner-status').classList.contains('ok')"),
        ("eval", "saved", "fetch('/api/admin/cleaner').then((r) => r.json()).then((r) => r.web)"),
        ("eval", "adminFits", NO_OVERFLOW),
        ("eval", "me", f"(async () => {{ const m = {API}; await m.loadMe(); return m.me.cleaner_web; }})()"),
        # диалог шлюза srvllm: кнопка выключена с подсказкой
        *open_new_chat(mobile), ("wait", f"{CHIP}.textContent.includes('local-gemma-abl')"),
        ("wait", f"{WEB_TOGGLE} && !{WEB_TOGGLE}.hidden"),
        ("eval", "internal", f"[{WEB_TOGGLE}.disabled, {WEB_TOGGLE}.title, document.querySelector('#web-note').textContent]"),
        ("eval", "chatFits", NO_OVERFLOW),
        # диалог через Cleaner: кнопка доступна
        ("click", "#model-chip"), ("wait", "document.querySelector('.model-option[data-model=\"gpt-web\"]')"),
        ("click", ".model-option[data-model=\"gpt-web\"]"), ("wait", f"{CHIP}.textContent.includes('gpt-web')"),
        ("wait", f"{WEB_TOGGLE} && !{WEB_TOGGLE}.disabled"),
        ("eval", "routed", f"[{WEB_TOGGLE}.title, document.querySelector('#web-note').textContent]"),
        # «Open WebUI»: предупреждение
        *go("owui"), ("wait", "document.querySelector('#owui-cleaner-note')"),
        ("eval", "owui", "[!document.querySelector('#owui-cleaner-note').hidden,"
                         " document.querySelector('#owui-cleaner-note').textContent]"),
        ("eval", "owuiFits", NO_OVERFLOW),
        call("cleanup", "'DELETE', '/api/connections/' + sessionStorage.cid"),
        call("unset", "'PUT', '/api/admin/cleaner', { base_url: '', key: null, forced: false }"),
    ]
    result = browser.drive(live.url + "/", steps, width=width, mobile=mobile)
    assert not result.get("failed"), result
    v = result["values"]
    hint = "Администратор разрешил «Интернет» только в диалогах через Cleaner"
    assert v["noteOff"] is True and v["noteOn"] == [True, "Модели Open WebUI работают мимо Cleaner"]
    assert v["saved"] is True and v["me"] is True
    assert v["internal"] == [True, hint, hint]
    assert hint not in v["routed"][0] and v["routed"][1] != hint
    assert v["owui"] == [True, "Модели Open WebUI работают мимо Cleaner"]
    assert v["adminFits"] and v["chatFits"] and v["owuiFits"]
    assert not problems(result), problems(result)
