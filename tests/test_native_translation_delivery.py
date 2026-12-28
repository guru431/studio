"""Дельты, повторы, номера блоков, глоссарий и текст ответа MCP."""
from types import SimpleNamespace

import pytest

from studio_native import core, reference

pytestmark = pytest.mark.skipif(core is reference, reason="Сначала запустите app/studio_native/build.py")


def _same(function, *args):
    value = getattr(core, function)(*args)
    assert value == getattr(reference, function)(*args)
    return value


def test_translation_live_retries_and_blocks():
    for api in (core, reference):
        stream = api.TranslationBuffer()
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


def test_translation_system_and_destination():
    rules = "blocks", {"formal": "tone"}, "{pairs}", "[{context}]", 4
    prompts = {"en": ("англ", "English"), "ru": ("рус", "Russian")}, "{source} into {target}", rules
    glossary = [("Text", "Текст"), ("Missing", "Пропуск")]

    def render(key, **kwargs):
        return None if key == "translate_text" else key

    for dest in ("ru", "en"):
        _same("translation_subtitle_hint", dest, render)
        for override in ("", "custom"):
            _same("translation_system", "Text", ("auto", dest), glossary, "контекст",
                  ("formal", True, True, override), prompts, render)
        _same("translation_destination", {"result_lang": None, "target_lang": dest}, dest, "auto")
    assert _same("translation_instructions", "Text", glossary, None, "formal", False, rules) == ""


def test_tool_response_limits_and_metadata():
    result = {"structuredContent": {"translation": " "}, "content": [None, {"type": "text", "text": " и\u0306 "}]}
    assert _same("scan_tool_page", result, 4, "empty") == "й"
    assert _same("translation_mcp_answer", result) == " "
    for api in (core, reference):
        with pytest.raises(ValueError, match="обрезан"):
            api.scan_tool_page({"structuredContent": {"text": "12345"}}, 4, "empty")
    for value in (None, {}, {"message": "отказ"}, {"message": ""}):
        for scan in (False, True):
            _same("translation_mcp_error", value, scan)
    for name in ("Файл.DOC", ".doc", "X.VTT", "x", "abc.xlsm"):
        _same("translation_body_kind", name, (".docx", ".vtt"))
        _same("translation_upload_name", name, "." + name.rsplit(".", 1)[-1].lower(), False)
    _same("translation_routes", None, ("r", "m"), "photo")
    _same("translation_routes", {}, None, "text")
    conn = SimpleNamespace(base_url="https://example.test", kind="srvllm")
    for age in (2, 15):
        _same("translation_free_recent", SimpleNamespace(conn=conn, ocr_conn=conn), age, 15)
