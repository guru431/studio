"""Контракт отбора руководств и ответов файлового MCP."""
from urllib.parse import unquote

import pytest

from studio_native import core, reference

pytestmark = pytest.mark.skipif(core is reference, reason="Сначала запустите app/studio_native/build.py")


def test_guides_require_user_audience_and_markdown_mime():
    rows = [{"uri": "guide", "mimeType": "text/markdown", "title": " Справка ", "annotations": {"audience": ["user"]}},
            {"uri": "bad", "mimeType": "text/markdown", "annotations": {"audience": "user"}},
            {"uri": "not-listed", "mimeType": "text/markdown", "annotations": {"audience": ["assistant"]}},
            {"uri": "bad", "mimeType": "text/html", "annotations": {"audience": ["user"]}}]
    args = rows, "text/markdown", 5
    assert core.guide_resources(*args) == reference.guide_resources(*args) == [{"uri": "guide", "name": "Справ"}]


def test_rpc_errors_notifications_and_files():
    for disposition in ('attachment; filename="plain.txt"', "attachment; filename*=UTF-8''%D0%AF.txt"):
        args = disposition, b"example", unquote
        assert core.file_rpc_download(*args) == reference.file_rpc_download(*args)
    for raw in (b"{", b'{"jsonrpc":"2.0","method":"ping"}', b'{"jsonrpc":"2.0","id":9,"method":"initialize"}'):
        args = raw, "2025-06-18", {}, None
        assert core.file_rpc_input(*args) == reference.file_rpc_input(*args)
    for failed, invalid in ((True, False), (False, False), (False, True)):
        args = "request", {"file": "пример"}, failed, invalid
        assert core.file_rpc_result(*args) == reference.file_rpc_result(*args)
