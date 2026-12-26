"""Сверка встроенных инструментов хода, навыков и пересказа."""
from copy import deepcopy
from types import SimpleNamespace

import pytest

from studio_native import core, reference

pytestmark = pytest.mark.skipif(core is reference, reason="Сначала запустите app/studio_native/build.py")


def same(name, *args):
    original = deepcopy(args)
    expected = getattr(reference, name)(*original)
    actual = getattr(core, name)(*args)
    assert actual == expected
    assert args == original
    return actual


def test_document_plan_and_markdown():
    same("reply_markdown", " \t\u0000😀\ud800\n\r\u000b\uffff ")
    selected, missing = same("reply_documents", "Сделай Word и PDF, сохрани как отчёт.pdf", "other.docx", ["pdf", "pdf"])
    assert selected == [("pdf", "отчёт")] and missing == {"docx"}
    same("reply_documents_step", ["отчёт.pdf"], missing)
    same("reply_documents", "не делай PDF", "a", ["pdf"])


def test_native_actions_and_history_disclosure():
    commands = {"list_jobs", "job_status", "book_file"}
    for text in ("list_jobs", "\t/list_jobs 5", "//list_jobs", "/job_status-a", "list_jobs1", "LIST_JOBS"):
        same("project_commands", text, commands)
    for code in ("a" * 12, "A" * 12, [], None):
        for number in (True, 1, 2, "1"):
            same("library_command", " /book_file aaaaaaaaaaaa 1", "book_file", code, number)
    for action, args in [("list_jobs", {}), ("job_status", {"id": "test", "limit": 50})]:
        same("job_tool_request", action, args)
    for args in ({"limit": True, "id": "1"}, {"limit": 104}, {"id": ""}, {"id": None}):
        for module in reference, core:
            with pytest.raises(ValueError):
                module.job_tool_request("job_status", args)
    rows = same("job_tool_rows", [dict(id="1", title="скрыто", log="скрыто", state="done")])
    assert set(rows[0]) == {"id", "section", "state", "started", "finished"}


def test_parts_and_knowledge_result():
    calls = [SimpleNamespace(name=name) for name in ("run_part", "a", "run_part", "b")]
    assert same("tool_positions", calls, 3) == [3, 3, 4, 4]
    for args in (None, {}, {"title": 4}, {"title": "  Длинное название  "}):
        same("part_rejected", args, "error", 5)
    hits = [SimpleNamespace(doc_id=str(i), n=i, doc_name="X", text="quote") for i in range(2)]
    result = same("knowledge_tool_result", "вопрос", hits, [], "нет")
    assert result["sources"] == ["X"] and "Документ 1 · часть 1" in result["text"]
    same("knowledge_tool_result", "пусто", [], [], "нет")


def test_skill_prefix_and_summary_positions():
    for raw in ('{"parts":true,"chars":"2"}', '{"parts":1,"chars":-1}', '{"chars":true}', '{"chars":[]}', '[]', 'bad'):
        same("skill_parts", raw)
        same("skill_prefix", dict(id="x", content="😀яб", skill=raw))
    for upto in ("x", "y", "z"):
        same("saved_summary", dict(summary="done", summary_upto=upto), [dict(id="x"), dict(id="y")])
    messages = [dict(role=role, content="текст") for role in ("system", "user", "assistant", "user")]
    for limit in (10, 100):
        same("summary_fits", messages, limit, 2.8, 2, 4, 12, 0.9)
    cache = {"x": (1, "a", 0.0, "done"), "y": (1, "b", 1.0, "error")}
    same("answered_cache", cache, "z", (1, "c", 2.0, "done"), 2, 1)
    assert list(cache) == ["z"]
