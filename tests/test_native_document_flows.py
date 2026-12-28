"""Восстановление макета, повтор DOCX и ошибки с частичным распознаванием."""
from types import SimpleNamespace

import pytest

from studio_native import core, reference

pytestmark = pytest.mark.skipif(core is reference, reason="Сначала запустите app/studio_native/build.py")


class _Failed(Exception):
    def __init__(self, message, *, partial):
        super().__init__(message)
        self.partial = partial


class _DocumentError(ValueError):
    pass


def _same(function, *args):
    value = getattr(core, function)(*args)
    assert value == getattr(reference, function)(*args)
    return value


def test_replay_preserves_fallback_and_exceptions():
    for api in (core, reference):
        seen = []

        def office(data, suffix, editor, *, rich):
            seen.append(rich)
            if rich:
                raise StopIteration()
            return data

        def failed(*args, **kwargs):
            raise ValueError("нет текста")

        assert api.document_layout(".docx", b"body", [], False, True, (None, None, office), _DocumentError) == b"body"
        assert seen == [True, False]
        with pytest.raises(_DocumentError, match="нет текста"):
            api.document_layout(".xlsx", b"", [], False, True, (None, None, failed), _DocumentError)
        with pytest.raises(ValueError) as err:
            api.document_layout(".other", b"", [], False, False, (None, None, None), _DocumentError)
        assert type(err.value) is ValueError
    srt = b"1\n00:00:00,000 --> 00:00:02,000\nHello\n"
    _same("document_layout", ".srt", srt, None, False, True, (bytes.decode, None, None), _DocumentError)


def test_scan_response_and_partial_payload():
    _same("scan_gateway_mode", "retry", True, ("scan", "retry"), (10, 20), ValueError)
    _same("scan_gateway_answer", {"markdown": "и\u0306"}, True, True, "empty", "repeat", _Failed)
    for api in (core, reference):
        with pytest.raises(ValueError, match="без координат"):
            api.scan_gateway_mode("coords", True, ("scan", "retry"), (10, 20), ValueError)
        content = "word " * 22 + "пример текста с и\u0306 на русском языке and English words."
        with pytest.raises(_Failed) as err:
            api.scan_gateway_answer({"markdown": content, "finish_reason": "length"}, True, True, "empty", "repeat", _Failed)
        assert "й" in err.value.partial
        retry = SimpleNamespace(connection_id=None, page=1, model="m", mcp=None)
        with pytest.raises(ValueError) as err:
            api.scan_retry_engine(retry, ValueError)
        assert err.value.args[0] == 422


def test_document_models_and_photo_rows():
    for model in (None, "name", "a" * 250):
        _same("document_mcp_model", {"arguments": {"model": model}, "tool": "t"})
    _same("scan_detail", {"status": "done"}, [{"n": 2, "text": "ABC", "state": "done"}])
    for content in ("", "Hello(2,3),(10,12)World(8,15),(21,19)"):
        _same("translation_photo_parts", "tid", content, (1000, 0.8, 1.6), 300)
    body = SimpleNamespace(source_lang="ru", target_lang="de")
    row = dict(kind="text", name="first", source_media_id=None, scan_id=None)
    _same("translation_repeat_params", row, body, None, "перевести", [])
