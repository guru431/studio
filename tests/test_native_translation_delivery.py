"""Дельты, повторы, номера блоков, глоссарий и текст ответа MCP."""
from types import SimpleNamespace

import pytest

from studio_native import core


def test_translation_live_retries_and_blocks():
    stream = core.TranslationBuffer()
    stream.begin(False)
    for part in ("А", "Б", "В"):
        stream.append(part)
    assert stream.text == "АБВ"
    stream.restart()
    assert stream.text == ""
    stream.set("Половина ")
    stream.begin(False)
    stream.append("не тот ответ")
    stream.restart()
    stream.replace("но")
    stream.replace("новая")
    assert stream.text == "Половина новая"
    stream.begin(True)
    stream.append("[1] значение")
    stream.replace("[2] строка")
    assert stream.text == "Половина новая"


def test_translation_system_and_destination(golden):
    rules = "blocks", {"formal": "tone"}, "{pairs}", "[{context}]", 4
    prompts = {"en": ("англ", "English"), "ru": ("рус", "Russian")}, "{source} into {target}", rules
    glossary = [("Text", "Текст"), ("Missing", "Пропуск")]

    def render(key, **kwargs):
        return None if key == "translate_text" else key

    for dest in ("ru", "en"):
        golden(core.translation_subtitle_hint, dest, render)
        for override in ("", "custom"):
            golden(core.translation_system, "Text", ("auto", dest), glossary, "контекст",
                  ("formal", True, True, override), prompts, render)
        golden(core.translation_destination, {"result_lang": None, "target_lang": dest}, dest, "auto")
    assert core.translation_instructions("Text", glossary, None, "formal", False, rules) == ""


def test_tool_response_limits_and_metadata(golden):
    result = {"structuredContent": {"translation": " "}, "content": [None, {"type": "text", "text": " и\u0306 "}]}
    assert core.scan_tool_page(result, 4, "empty") == "й"
    assert core.translation_mcp_answer(result) == " "
    with pytest.raises(ValueError, match="обрезан"):
        core.scan_tool_page({"structuredContent": {"text": "12345"}}, 4, "empty")
    for value in (None, {}, {"message": "отказ"}, {"message": ""}):
        for scan in (False, True):
            golden(core.translation_mcp_error, value, scan)
    for name in ("Файл.DOC", ".doc", "X.VTT", "x", "abc.xlsm"):
        golden(core.translation_body_kind, name, (".docx", ".vtt"))
        golden(core.translation_upload_name, name, "." + name.rsplit(".", 1)[-1].lower(), False)
    assert core.translation_routes(None, ("r", "m"), "photo") == {'mcp_source': None, 'ocr_conn': 'r', 'ocr_model': 'm'}
    assert core.translation_routes({}, None, "text") == {'mcp_source': {}}
    conn = SimpleNamespace(base_url="https://example.test", kind="srvllm")
    for age in (2, 15):
        golden(core.translation_free_recent, SimpleNamespace(conn=conn, ocr_conn=conn), age, 15)
