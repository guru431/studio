"""Выдача защищённых файлов учитывает происхождение и фактического получателя."""
from fastapi import HTTPException
from types import SimpleNamespace

import pytest

from studio_native import core


def test_protected_file_sources_include_legacy_routes(golden):
    sections, attached, protected = core.protected_file_queries()
    golden.check("protected_file_queries", (sections, attached, protected))
    assert "transcript_files" in sections and "scan_pages" in sections
    assert "attachments" in attached and "chat_media" in attached
    assert "project_file_trash" in protected and "protected_chat_media" in protected


def test_restricted_file_guard_short_circuits_only_for_trusted_destinations():
    assert not core.protected_api_model(None, pytest.fail)
    assert not core.protected_mcp_model(None, pytest.fail)
    assert not core.protected_api_model(SimpleNamespace(cleaner=False, routed=True), pytest.fail)
    assert core.protected_mcp_model({"protected": True}, pytest.fail)
    assert not core.protected_mcp_model({"protected": False, "url": "https://example.test"}, bool)
    core.protected_require_delivery(2, True, ("a",), pytest.fail, HTTPException)
    with pytest.raises(HTTPException) as error:
        core.protected_require_delivery(2, False, ("a",), lambda uid, ids: uid == 2 and ids == ("a",), HTTPException)
    assert error.value.status_code == 409 and error.value.detail["code"] == "protected"
