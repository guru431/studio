"""Compact response settings in the composer for API and MCP models."""
import pytest

from test_mcp_sections import service
from test_ui_browser import ANSWERED, API, NO_OVERFLOW, READY, add_gateway, browser, go, live, open_new_chat, problems
from test_ui_browser import reload_page, set_value, signin
from test_ui_section_limits import start

pytestmark = [pytest.mark.integration, pytest.mark.timeout(120)]

OPEN = "document.querySelector('#sampling-panel')?.matches(':popover-open')"
OFFERED = "document.querySelector('#sampling-chip')?.hidden === false"
TEMPERATURE = "#sampling-temperature"


def open_settings():
    return [("wait", OFFERED), ("click", "#sampling-chip"), ("wait", OPEN)]


def test_composer_sampling_saves_the_first_api_request_and_resets_after_reload(browser, live):
    login = "sampling-api"
    live.add_user(login)
    result = browser.drive(live.url + "/", [*signin(login), ("wait", READY), add_gateway(), *go("settings"),
        ("wait", "document.querySelector('.settings-nav')"), *open_new_chat(True),
        *open_settings(),
        ("eval", "fits", f"{NO_OVERFLOW} && (() => {{const chip = document.querySelector('#sampling-chip');"
         "const box = document.querySelector('#sampling-panel').getBoundingClientRect();"
         "return chip.getBoundingClientRect().width <= 44 && box.left >= 0 && box.right <= innerWidth; })()"),
        ("eval", "resize", "window.dispatchEvent(new Event('resize'))"), ("wait", OPEN),
        set_value(TEMPERATURE, "0"), set_value("#sampling-top_p", "0.75"),
        ("click", "#sampling-save"), ("wait", f"!({OPEN})"),
        ("type", "#chat-input", "First answer"), ("click", "#send"), ("wait", ANSWERED),
        *reload_page(), ("wait", ANSWERED), *open_settings(),
        ("eval", "stored", "[document.querySelector('#sampling-temperature').value,"
         " document.querySelector('#sampling-top_p').value]"),
        ("click", "#sampling-reset"), ("wait", f"!({OPEN})"),
        ("type", "#chat-input", "Default answer"), ("click", "#send"),
        ("wait", f"{ANSWERED} && document.querySelectorAll('#messages .msg.assistant').length === 2"),
    ], width=320, mobile=True)
    assert not result.get("failed"), result
    assert result["values"]["fits"] and result["values"]["stored"] == ["0", "0.75"]
    first, second = live.gw.chat_requests[-2:]
    assert first["temperature"] == 0 and first["top_p"] == 0.75
    assert not {"temperature", "top_p"} & second.keys()
    assert not problems(result), problems(result)


def test_composer_sampling_shows_the_mcp_models_declared_fields(browser, live, monkeypatch):
    login = "sampling-mcp"
    live.add_user(login)
    calls = service(live.gw, catalogs=True, monkeypatch=monkeypatch, chat_sampling={"temperature": {"type": "number"}})
    begin = start(login)
    result = browser.drive(live.url + "/", [*begin[:-1], *go("translate"), ("wait", "document.querySelector('#tl-input')"),
        ("eval", "chat", "(async () => { const sid = await " + begin[-1][2] + ";"
         f" const chat = await {API}.api('POST', '/api/chats', {{mcp_model_sid: sid, model: 'chat-b'}});"
         " location.hash = '#/chat/' + chat.id; return chat.id; })()"),
        *open_settings(), ("eval", "topPHidden", "document.querySelector('#sampling-top_p').closest('label').hidden"),
        set_value(TEMPERATURE, "0.4"), ("click", "#sampling-save"), ("wait", f"!({OPEN})"),
        ("type", "#chat-input", "MCP answer"), ("click", "#send"),
        ("wait", "document.querySelector('.chat-history').textContent.includes('Reply from MCP')"),
    ], width=1280)
    assert not result.get("failed"), result
    assert result["values"]["topPHidden"]
    (args,) = [args for tool, args in calls if tool == "llm_ask"]
    assert args["temperature"] == 0.4 and "top_p" not in args
    assert not problems(result), problems(result)
