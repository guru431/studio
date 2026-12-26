"""Панель Studio CLI, установка на компьютере и отдельное создание чата."""
from pathlib import Path

import httpx
import pytest

from browser import run_playwright
from live_app import start_live_app
from test_ui_access_groups import ADMIN_LOADED, row
from test_ui_browser import GATEWAY_URL, NO_OVERFLOW, READY, browser, code_online, go, problems, set_value, signin
from test_ui_computer_info import computer

pytestmark = [pytest.mark.integration, pytest.mark.timeout(90)]


@pytest.fixture
def live(tmp_path):
    app = start_live_app(tmp_path)
    try:
        yield app
    finally:
        app.stop()


@pytest.mark.parametrize("width", [320, 1280])
def test_studio_cli_admin_and_chat_without_personal_claude(browser, live, width):
    login, member = f"cli-admin-{width}", f"cli-member-{width}"
    live.add_user(login, is_admin=True)
    live.add_user(member)
    machine = computer()
    machine.studio_install = "ready"
    machine.claude_installed = False
    machine.chat_state = True
    machine.models = []
    aid, server = code_online(live, login, machine)
    group = row("#group-list li", "Studio CLI")
    member_box = f'#group-members-dialog input[data-login="{member}"]'
    try:
        steps = [*signin(login), ("wait", READY), *go("admin"),
                 ("wait", f"{ADMIN_LOADED} && {group}"),
                 ("eval", "fixed", f"!{group}.querySelector('.group-rename, .group-delete')"),
                 ("click", "#group-list li:not(:has(.group-rename)) .group-members"),
                 ("wait", f"document.querySelector({member_box!r})"),
                 ("click", member_box),
                 ("eval", "groupsFit", "document.querySelector('#group-members-dialog').scrollWidth <= innerWidth"),
                 ("click", "#group-members-save"),
                 ("wait", f"{group}.querySelector('.group-count').textContent.endsWith(': 1')"),
                 ("wait", "document.querySelector('#studio-cli-save')?.disabled === false"),
                 ("eval", "noGroupField", "!document.querySelector('#studio-cli-group')"),
                 ("click", "#studio-cli-enabled"), set_value("#studio-cli-api_url", GATEWAY_URL),
                 set_value("#studio-cli-key", "test-key-not-a-secret"), set_value("#studio-cli-model", "demo-model"),
                 ("click", "#studio-cli-save"),
                 ("wait", "document.querySelector('#admin-studio-cli .status').textContent === 'Настройки сохранены'"),
                 ("eval", "secret", "document.querySelector('#studio-cli-key').value === ''"),
                 ("eval", "admin", NO_OVERFLOW), *go("code"),
                 ("wait", "document.querySelector('#code-projects .code-project')"),
                 ("click", "#code-projects .code-project"),
                 ("wait", "document.querySelector('#code-new-studio')"),
                 ("eval", "single", "!document.querySelector('#code-new-chat')"),
                 ("click", "#code-new-studio"),
                 ("wait", "document.querySelector('#code-model')?.title === 'demo-model'"),
                 ("eval", "locked", "document.querySelector('#code-model').disabled"),
                 ("eval", "fits", NO_OVERFLOW)]
        result = browser.drive(live.url + "/", steps, width=width, mobile=width == 320)
    finally:
        server.stop()
    assert not result.get("failed"), result
    assert all(result["values"][k] for k in ("fixed", "groupsFit", "noGroupField", "secret", "admin", "single", "locked", "fits"))
    assert not problems(result)
    assert any(item.get("engine") == "studio" and item["op"] == "state" for item in machine.requests)


@pytest.fixture(params=["webkit", "firefox"])
def touch_browser(request):
    with run_playwright(pytest.importorskip("playwright.sync_api")) as driver:
        engine = getattr(driver, request.param)
        if not Path(engine.executable_path).is_file():
            pytest.skip(request.param)
        with engine.launch() as instance:
            yield instance


def test_install_with_personal_claude(touch_browser, live):
    login = "cli-admin-" + touch_browser.browser_type.name
    live.add_user(login, is_admin=True)
    machine = computer()
    machine.studio_install = "available"
    machine.software_versions = True
    machine.software_data = {"items": [{"id": "claude", "installed": True, "source": "native", "version": "2.1"}],
                             "update": {"state": "idle"}}
    aid, server = code_online(live, login, machine)
    try:
        signed = httpx.post(live.url + "/login", data={"login": login, "password": "password-123"})
        cookie = "; ".join(f"{key}={value}" for key, value in signed.cookies.items())
        mobile = touch_browser.browser_type.name == "webkit"
        with touch_browser.new_context(viewport={"width": 393 if mobile else 1280, "height": 852},
                                       is_mobile=mobile, has_touch=True, extra_http_headers={"Cookie": cookie}) as context:
            page = context.new_page()
            page.set_default_timeout(10000)
            page.goto(live.url + "/#/admin")
            page.wait_for_selector("#studio-cli-save:enabled")
            page.locator("#studio-cli-enabled").check()
            page.locator("#studio-cli-api_url").fill(GATEWAY_URL)
            page.locator("#studio-cli-key").fill("test-key-not-a-secret")
            page.locator("#admin-studio-cli details:has(#studio-cli-opus) > summary").tap()
            page.locator("#studio-cli-opus").fill("example-opus")
            assert page.evaluate(NO_OVERFLOW)
            page.locator("#studio-cli-save").tap()
            page.wait_for_selector("#admin-studio-cli .status:text('Настройки сохранены')")
            page.goto(live.url + "/#/code")
            page.wait_for_selector("#code-projects li")
            page.locator(f'#code-agents li[data-id="{aid}"] .code-agent-info').tap()
            page.locator("#studio-cli-install").tap()
            page.wait_for_selector(".code-software-row:has-text('Идёт установка')")
            assert page.locator("#code-computer-dialog").evaluate("e => e.scrollWidth <= e.clientWidth")
    finally:
        server.stop()
    assert [r["op"] for r in machine.requests if r["op"] == "studio_install"] == ["studio_install"]
