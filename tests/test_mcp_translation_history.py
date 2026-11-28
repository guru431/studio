"""MCP text translations use the same history and sharing lifecycle as gateway translations."""
import asyncio
import json
from urllib.parse import quote, urlsplit

import pytest

import mcp_sections
import state
import translate_text
from http_checks import wait_http_state
from test_mcp import add
from test_mcp_sections import JOB, service


@pytest.mark.parametrize("accepts_instructions", [False, True])
def test_mcp_translation_uses_account_preferences_and_continues_context(studio, monkeypatch, accepts_instructions):
    sid = add(studio)
    schema = {"text": {"type": "string", "maxLength": 15}}
    if accepts_instructions:
        schema["instructions"] = {"type": "string", "default": "Keep product names."}
    calls = service(studio.gw, translate_schema=schema)
    monkeypatch.setattr(translate_text, "CHUNK_CHARS", 34)
    response = studio.c.put("/api/translate/glossary", json={"tone": "formal", "glossary": [
        {"term": "Acme", "translation": "Акме"}, {"term": "missing", "translation": "отсутствует"},
    ]})
    assert response.status_code == 200, response.text
    selected = quote(json.dumps({"server_id": sid, "tool": "text_translate"}))
    response = studio.c.post("/api/translate", headers={"X-Studio-MCP": selected}, json={
        "source_lang": "en", "target_lang": "ru",
        "text": "Acme starts.\n\nAcme repeats.\n\nAcme repeats.\n\nLast one.",
    })
    assert response.status_code == 202, response.text
    item = wait_http_state(studio, f"/api/translate/{response.json()['id']}", {"done", "error"})
    assert item["state"] == "done", item
    assert [args["text"] for _, args in calls] == ["Acme starts.", "Acme repeats.", "Acme repeats.", "Last one."]
    if not accepts_instructions:
        assert all(set(args) == {"text", "source_lang", "target_lang"} for _, args in calls)
        return
    instructions = [args["instructions"] for _, args in calls]
    assert all(value.startswith("Keep product names.\n\n") for value in instructions)
    assert all(translate_text.TONES["formal"] in value for value in instructions)
    assert all('["Acme", "Акме"]' in value and "отсутствует" not in value for value in instructions[:3])
    assert "<glossary>" not in instructions[3]
    assert "<previous_translation>" not in instructions[0]
    assert "<previous_translation>\nTranslated text\n</previous_translation>" in instructions[1]
    assert "<previous_translation>" not in instructions[2]
    assert "<previous_translation>\nTranslated text\n</previous_translation>" in instructions[3]


@pytest.mark.parametrize("background", [False, True])
def test_mcp_text_translation_has_one_ordinary_record(studio, background):
    sid = add(studio)
    results = {"text_translate": {"id": JOB}, "job_result": {"result": {"text": "Translated text"}}}
    service(studio.gw, catalog_results=results if background else None)
    response = studio.c.post(f"/api/mcp-tools/translate/servers/{sid}/run", json={
        "tool": "text_translate", "record": True,
        "arguments": {"text": "Текст для перевода", "source_lang": "ru", "target_lang": "en"},
    })
    assert response.status_code == 200, response.text
    tid = response.json()["history"]["id"]
    job_path = f"/api/mcp-tools/translate/history/{tid}"
    if background:
        assert studio.c.get("/api/translate").json() == {"items": []}
        assert studio.c.get(job_path).json()["active"]
        for _ in range(2):
            row = state.DB.execute("SELECT * FROM mcp_section_jobs WHERE id = ?", (tid,)).fetchone()
            asyncio.run(mcp_sections.refresh_history(row))

    assert studio.c.get(job_path).json()["result"]["translation_id"] == tid
    assert studio.c.get("/api/mcp-tools/translate/history").json()["items"] == []
    assert [row["id"] for row in studio.c.get("/api/translate").json()["items"]] == [tid]
    path = f"/api/translate/{tid}"
    record = studio.c.get(path).json()
    assert (record["source_lang"], record["target_lang"], record["source"]) == ("ru", "en", "Текст для перевода")
    assert [(part["source"], part["text"]) for part in record["parts"]] == [("Текст для перевода", "Translated text")]
    assert studio.c.get(path + "/export?format=txt").text == "Translated text"
    assert studio.c.delete(job_path).status_code == 404
    assert studio.c.get(path).status_code == 200

    shared = studio.c.post(path + "/share", json={"pin": "0123"})
    assert shared.status_code == 201, shared.text
    unlock = {"token": urlsplit(shared.json()["url"]).fragment, "pin": "0123"}
    assert studio.c.post("/share/unlock", json=unlock).json()["item"]["text"] == "Translated text"
    state.DB.execute("UPDATE mcp_servers SET protected = 1 WHERE id = ?", (sid,))
    assert studio.c.get(path).json()["mcp_share_blocked"]
    assert studio.c.post(path + "/share", json={"pin": "0123"}).status_code == 409
    assert studio.c.post("/share/unlock", json=unlock).status_code == 404

    assert studio.c.delete(path).status_code == 204
    assert studio.c.post("/api/trash/empty", json={"password": "password-123"}).json() == {"purged": 1}
    assert studio.c.get(job_path).status_code == 404
