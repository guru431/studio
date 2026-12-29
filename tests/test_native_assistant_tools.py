"""Сверка встроенных инструментов хода, навыков и пересказа."""
from types import SimpleNamespace

import pytest

from studio_native import core


def test_document_plan_and_markdown(golden):
    golden(core.reply_markdown, " \t\u0000😀\ud800\n\r\u000b\uffff ", track=True)
    selected, missing = golden(core.reply_documents, "Сделай Word и PDF, сохрани как отчёт.pdf", "other.docx", ["pdf", "pdf"], track=True)
    assert selected == [("pdf", "отчёт")] and missing == {"docx"}
    golden(core.reply_documents_step, ["отчёт.pdf"], missing, track=True)
    golden(core.reply_documents, "не делай PDF", "a", ["pdf"], track=True)


def test_native_actions_and_history_disclosure(golden):
    commands = {"list_jobs", "job_status", "book_file"}
    for text in ("list_jobs", "\t/list_jobs 5", "//list_jobs", "/job_status-a", "list_jobs1", "LIST_JOBS"):
        golden(core.project_commands, text, commands, track=True)
    for code in ("a" * 12, "A" * 12, [], None):
        for number in (True, 1, 2, "1"):
            golden(core.library_command, " /book_file aaaaaaaaaaaa 1", "book_file", code, number, track=True)
    for action, args in [("list_jobs", {}), ("job_status", {"id": "test", "limit": 50})]:
        golden(core.job_tool_request, action, args, track=True)
    for args in ({"limit": True, "id": "1"}, {"limit": 104}, {"id": ""}, {"id": None}):
        with pytest.raises(ValueError):
            core.job_tool_request("job_status", args)
    rows = golden(core.job_tool_rows, [dict(id="1", title="скрыто", log="скрыто", state="done")], track=True)
    assert set(rows[0]) == {"id", "section", "state", "started", "finished"}


def test_parts_and_knowledge_result(golden):
    calls = [SimpleNamespace(name=name) for name in ("run_part", "a", "run_part", "b")]
    assert golden(core.tool_positions, calls, 3, track=True) == [3, 3, 4, 4]
    for args in (None, {}, {"title": 4}, {"title": "  Длинное название  "}):
        golden(core.part_rejected, args, "error", 5, track=True)
    hits = [SimpleNamespace(doc_id=str(i), n=i, doc_name="X", text="quote") for i in range(2)]
    result = golden(core.knowledge_tool_result, "вопрос", hits, [], "нет", track=True)
    assert result["sources"] == ["X"] and "Документ 1 · часть 1" in result["text"]
    golden(core.knowledge_tool_result, "пусто", [], [], "нет", track=True)


def test_skill_prefix_and_summary_positions(golden):
    for raw in ('{"parts":true,"chars":"2"}', '{"parts":1,"chars":-1}', '{"chars":true}', '{"chars":[]}', '[]', 'bad'):
        golden(core.skill_parts, raw, track=True)
        golden(core.skill_prefix, dict(id="x", content="😀яб", skill=raw), track=True)
    for upto in ("x", "y", "z"):
        golden(core.saved_summary, dict(summary="done", summary_upto=upto), [dict(id="x"), dict(id="y")], track=True)
    messages = [dict(role=role, content="текст") for role in ("system", "user", "assistant", "user")]
    for limit in (10, 100):
        golden(core.summary_fits, messages, limit, 2.8, 2, 4, 12, 0.9, track=True)
    cache = {"x": (1, "a", 0.0, "done"), "y": (1, "b", 1.0, "error")}
    golden(core.answered_cache, cache, "z", (1, "c", 2.0, "done"), 2, 1, track=True)
    assert list(cache) == ["z"]
