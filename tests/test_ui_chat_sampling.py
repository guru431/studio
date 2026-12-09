"""Compact response settings in the composer for API and MCP models."""
import httpx
import pytest

import capabilities
import upstream
from test_mcp_sections import JOB, service
from test_ui_browser import ANSWERED, API, EXA_KEY_SET, NO_OVERFLOW, READY, add_cloud, add_gateway, browser, go, live
from test_ui_browser import open_new_chat, problems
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
    defaults = {"temperature": 0.6, "top_p": 0.95, "top_k": 20, "min_p": 0, "thinking_token_budget": 4096,
                "reasoning_effort": "high"}
    live.gw.models[0]["parameters"] = {key: {"supported": True, "default": value} for key, value in defaults.items()}
    values = "[...document.querySelectorAll('#sampling-panel .input')].map(input => input.value)"
    result = browser.drive(live.url + "/", [*signin(login), ("wait", READY), add_gateway(), *go("settings"),
        ("wait", "document.querySelector('.settings-nav')"), *open_new_chat(True),
        *open_settings(),
        ("eval", "fits", f"{NO_OVERFLOW} && (() => {{const chip = document.querySelector('#sampling-chip');"
         "const box = document.querySelector('#sampling-panel').getBoundingClientRect();"
         "return chip.getBoundingClientRect().width <= 44 && box.left >= 0 && box.right <= innerWidth; })()"),
        ("eval", "resize", "window.dispatchEvent(new Event('resize'))"), ("wait", OPEN),
        ("wait", "document.querySelector('#sampling-top_k').closest('.field').hidden === false"),
        ("eval", "defaults", values),
        set_value(TEMPERATURE, "0"), set_value("#sampling-top_p", "0.75"),
        ("click", "#sampling-save"), ("wait", f"!({OPEN})"),
        ("type", "#chat-input", "First answer"), ("click", "#send"), ("wait", ANSWERED),
        *reload_page(), ("wait", ANSWERED), *open_settings(),
        ("eval", "stored", "[document.querySelector('#sampling-temperature').value,"
         " document.querySelector('#sampling-top_p').value]"),
        ("click", "#sampling-reset-top_p"),
        ("eval", "resetOne", values),
        ("click", "#sampling-save"), ("wait", f"!({OPEN})"),
        ("type", "#chat-input", "Reset top p"), ("click", "#send"),
        ("wait", f"{ANSWERED} && document.querySelectorAll('#messages .msg.assistant').length === 2"),
        *open_settings(),
        ("click", "#sampling-reset"), ("wait", f"!({OPEN})"),
        ("type", "#chat-input", "Default answer"), ("click", "#send"),
        ("wait", f"{ANSWERED} && document.querySelectorAll('#messages .msg.assistant').length === 3"),
    ], width=320, mobile=True)
    assert not result.get("failed"), result
    assert result["values"]["fits"] and result["values"]["stored"] == ["0", "0.75"]
    assert result["values"]["defaults"] == [str(value) for value in defaults.values()]
    assert result["values"]["resetOne"] == ["0", *[str(value) for value in list(defaults.values())[1:]]]
    first, second, third = live.gw.chat_requests[-3:]
    assert {key: first[key] for key in defaults.keys() & first.keys()} == {"temperature": 0, "top_p": 0.75}
    assert {key: second[key] for key in defaults.keys() & second.keys()} == {"temperature": 0}
    assert not defaults.keys() & third.keys()
    assert not problems(result), problems(result)


def test_composer_sampling_shows_the_mcp_models_declared_fields(browser, live, monkeypatch):
    login = "sampling-mcp"
    live.add_user(login)
    calls = service(live.gw, catalogs=True, monkeypatch=monkeypatch, chat_sampling={"temperature": {"type": "number"}},
                    catalog_results={"models_list": {"data": [{"id": "chat-b", "mode": "chat", "max_input_tokens": 98304,
                                                                 "parameters": {"temperature": {"supported": True,
                                                                                                "default": 0.6}}}]},
                                     "llm_ask": {"id": JOB}, "job_status": {"status": "completed"},
                                     "job_result": {"result": {"choices": [{"message": {"content": "Reply from MCP"},
                                                                             "finish_reason": "stop"}],
                                                               "usage": {"prompt_tokens": 42, "completion_tokens": 13},
                                                               "applied_parameters": {"temperature": 0.3}}}})
    begin = start(login)
    result = browser.drive(live.url + "/", [*begin[:-1], *go("translate"), ("wait", "document.querySelector('#tl-input')"),
        ("eval", "chat", "(async () => { const sid = await " + begin[-1][2] + ";"
         f" const chat = await {API}.api('POST', '/api/chats', {{mcp_model_sid: sid, model: 'chat-b'}});"
         " location.hash = '#/chat/' + chat.id; return chat.id; })()"),
        *open_settings(), ("eval", "topPHidden", "document.querySelector('#sampling-top_p').closest('.field').hidden"),
        ("wait", "document.querySelector('#sampling-temperature').value === '0.6'"),
        set_value(TEMPERATURE, "0.4"), ("click", "#sampling-save"), ("wait", f"!({OPEN})"),
        ("type", "#chat-input", "MCP answer"), ("click", "#send"),
        ("wait", "document.querySelector('.chat-history').textContent.includes('Reply from MCP')"),
        ("wait", "document.querySelector('#ctx-meter').dataset.limit === '98304'"),
        ("wait", "document.querySelector('#chat-turn-metrics').textContent.includes('т/с · Токены: 55 (55)')"),
        *open_settings(),
        ("wait", "document.querySelector('#sampling-temperature-info').textContent.includes('В ответе: 0.3')"),
        ("eval", "override", "document.querySelector('#sampling-temperature').value"),
    ], width=1280)
    assert not result.get("failed"), result
    assert result["values"]["topPHidden"]
    assert result["values"]["override"] == "0.4"
    (args,) = [args for tool, args in calls if tool == "llm_ask"]
    assert args["temperature"] == 0.4 and "top_p" not in args
    assert not problems(result), problems(result)


@pytest.mark.parametrize("width", [320, 1280])
def test_model_controls_match_when_switching_from_api_to_mcp(browser, live, monkeypatch, width):
    login = f"parity-{width}"
    live.add_user(login)
    monkeypatch.setitem(capabilities.PROFILES, httpx.URL(live.cloud.base_url).host, "openai")
    is_allowed = upstream.is_allowed
    monkeypatch.setattr(upstream, "is_allowed", lambda url: url == live.cloud.base_url or is_allowed(url))
    calls = service(live.gw, catalogs=True, monkeypatch=monkeypatch,
                    chat_sampling={"tools": {"type": "array"},
                                   "reasoning_effort": {"type": "string", "enum": ["none", "low", "medium", "high"]}},
                    catalog_results={"models_list": {"data": [{"id": "cloud-chat", "mode": "chat"}]}})
    controls = "['web-toggle', 'mcp-toggle', 'think-toggle'].every(id => document.getElementById(id)?.hidden === false)"
    button = '.model-option[data-mcp][data-model=cloud-chat]'
    open_menu = [("click", "#model-chip"), ("wait", "document.querySelector('#model-menu:popover-open')")]
    result = browser.drive(live.url + "/", [*start(login), add_cloud(live.cloud), ("eval", "exa", EXA_KEY_SET),
        *go("settings"), ("wait", "document.querySelector('.settings-nav')"), *open_new_chat(width == 320),
        ("wait", controls), ("eval", "apiFits", NO_OVERFLOW),
        ("wait", "performance.getEntriesByType('resource').some(e => e.name.endsWith('/api/mcp-tools/chat'))"),
        *open_menu,
        ("wait", f"document.querySelector({button!r})"),
        ("eval", "modelGroups", "[...document.querySelectorAll('#model-menu .model-group')].map(g => "
         "[g.getAttribute('aria-label'), [...g.querySelectorAll('[data-model]')].map(b => b.dataset.model)])"),
        ("click", button),
        ("wait", f"{controls} && document.querySelector('#model-chip').title.includes('MCP')"),
        ("eval", "mcpFits", NO_OVERFLOW),
        ("wait", "document.querySelector('#think-toggle[aria-pressed=true]:not([disabled])')"),
        ("click", "#web-toggle"), ("click", "#think-toggle"),
        ("type", "#chat-input", "MCP answer"), ("click", "#send"), ("wait", ANSWERED),
        *reload_page(), ("wait", f"{ANSWERED} && {controls}"),
        ("eval", "kept", "!!document.querySelector('#think-toggle[aria-pressed=false]') && !!document.querySelector('#web-toggle[aria-pressed=true]')"),
    ], width=width, mobile=width == 320)
    assert not result.get("failed"), result
    assert all(result["values"][key] for key in ("apiFits", "mcpFits", "kept"))
    api_group, mcp_group = result["values"]["modelGroups"]
    assert api_group[0].startswith("API (личное): ") and "cloud-chat" in api_group[1]
    assert mcp_group[0].startswith("MCP (личное): ") and mcp_group[1] == ["cloud-chat"]
    (args,) = [args for name, args in calls if name == "llm_ask"]
    assert args["reasoning_effort"] == "none"
    assert "web_search" in {spec["function"]["name"] for spec in args["tools"]}
    assert not problems(result), problems(result)
