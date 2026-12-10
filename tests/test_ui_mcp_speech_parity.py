"""Speech keeps standard controls with MCP and plays every part of one request."""
import pytest

from test_mcp_speech_batch import PARTS, TEXT, serve_speech
from test_ui_browser import NO_OVERFLOW, add_gateway, browser, go, live, problems, set_value  # noqa: F401
from test_ui_section_limits import SERVICE, choose, ready, serve, start

pytestmark = [pytest.mark.integration, pytest.mark.timeout(90)]


def test_speech_common_model_voice_language_and_long_text_on_mobile(browser, live):
    login = "speech-parity"
    live.add_user(login)
    calls = serve_speech(live.gw)
    tool = "speech_synthesize"
    menu = "#section-mcp-tool-menu"
    result = browser.drive(live.url + "/", [*start(login), add_gateway(), *go("settings"),
        ("click", '.settings-nav a[href="#/settings/model-sources"]'),
        ("wait", "document.querySelectorAll('#model-source-order .links > .link').length === 2"),
        ("eval", "settingsFit", NO_OVERFLOW),
        ("click", "#model-source-order .link[data-mcp-id] .source-up"), ("click", "#model-source-order-save"),
        ("wait", "document.querySelector('#model-source-order-status')?.textContent === 'Сохранено'"), *go("speech"),
        ("wait", ready(tool)), ("click", "#section-mcp-tool-pick"),
        ("eval", "groups", f"[...document.querySelectorAll('{menu} .model-group-name')].map(e => e.textContent)"),
        ("click", f"{menu} [data-model=second]"),
        set_value("#chip-voice", "nova"), set_value("#chip-language", "en"),
        set_value("#speech-text", TEXT),
        ("eval", "count", "document.querySelector('#speech-count').textContent"),
        ("eval", "fits", NO_OVERFLOW),
        ("eval", "transport", "!!document.querySelector('#mcp-field-wait_seconds')"),
        ("click", "#speech-go"),
        ("wait", "document.querySelectorAll('.sp-item[data-state=done]').length === 3"),
        ("click", ".sp-feed-card:last-child .sp-item"),
        ("wait", "document.querySelector('.sp-record .sp-edit')"),
        ("click", ".sp-record .sp-edit"),
        ("eval", "edit", "[document.querySelector('#speech-text').value, document.querySelector('#chip-voice').value]")],
        width=320, mobile=True, touch=True, timeout=40000)
    assert not result.get("failed"), result
    mcp_group, api_group = result["values"]["groups"]
    assert mcp_group.startswith("MCP (личное): ") and api_group.startswith("API (личное): ")
    assert "200 000" in result["values"]["count"] and "3 части" in result["values"]["count"]
    assert result["values"]["settingsFit"] and result["values"]["fits"] and not result["values"]["transport"]
    assert result["values"]["edit"] == [PARTS[0], "nova"]
    assert calls == [{"text": part, "voice": "nova", "model": "second", "language": "en"} for part in PARTS]
    assert not problems(result), problems(result)


def test_speech_model_controls_whether_a_reference_is_required(browser, live):
    login = "speech-selected-model"
    live.add_user(login)
    tool = "speech_synthesize"
    props = {key: {"type": "string"} for key in ("text", "reference_artifact_id", "reference_text")}
    props.update(model={"type": "string", "enum": ["qwen3-tts", "f5-tts"], "default": "qwen3-tts",
                        "x-studio-named-voice-model": "f5-tts"},
                 engine={"type": "string", "enum": ["default", "clone"]},
                 voice={"type": "string", "enum": ["alina"]})
    serve(live.gw, {**SERVICE, tool: {"properties": props, "required": ["text"]}})
    result = browser.drive(live.url + "/", [*start(login), *go("speech"), ("wait", ready(tool)), choose(tool),
        ("eval", "qwen", "!document.querySelector('#speech-add-voice').hidden && document.querySelector('#speech-go').disabled"),
        set_value("#chip-mcp-model", "f5-tts"),
        ("eval", "f5", "document.querySelector('#speech-add-voice').hidden && document.querySelector('#chip-voice').value === 'alina'")],
        width=320, mobile=True)
    assert not result.get("failed"), result
    assert result["values"]["qwen"] and result["values"]["f5"]
