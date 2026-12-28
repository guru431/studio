"""Различие между найденными фрагментами и запасным началом документа."""
from types import SimpleNamespace as Record

import pytest

from studio_native import core, reference

pytestmark = pytest.mark.skipif(core is reference, reason="Сначала запустите app/studio_native/build.py")


def same(name, *args):
    native = getattr(core, name)(*args)
    assert native == getattr(reference, name)(*args)
    return native


def test_turn_keeps_history_stable_and_records_actual_hits_only():
    def run(module):
        def head(doc, name, limit):
            assert limit == 3
            return [Record(doc_name=name, n=1, text="начало", doc_id=doc)]

        turn, found = module.KnowledgeTurn(3), []
        for att in ("old", "new", "missing"):
            row = dict(id=att+"-doc", name=att+".txt")
            docs = turn.prepare(att, row, ["new", "missing"], head)
            if docs is not None:
                rows = [Record(doc_name=row["name"], n=2, text="ответ", doc_id=row["id"])] if att == "new" else []
                turn.attach(att, row, rows, found, head)
        assert turn.prepare("gone", None, (), head) is None
        block = [Record(doc_name="old.txt", n=4, text="из истории", doc_id="old-doc")]
        result = turn.finish(block, found)
        return turn.history, result, found

    history, (material, knowledge), hits = run(core)
    assert (history, (material, knowledge), hits) == run(reference)
    assert history == {"old-doc": "old.txt"}
    assert "начало" in material["missing"] and "начало" in material["old"]
    assert "ответ" in material["new"] and "из истории" in knowledge
    assert [h.n for h in hits] == [2, 4]


def test_document_stop_only_targets_running_tasks_of_the_owner():
    for module in (core, reference):
        for lanes in (True, False):
            a = Record(user_id=1, stopped=False)
            b = Record(user_id=2, stopped=False)
            task = Record(done=lambda: False)
            tasks = {(1, "file"): task, (2, "text"): task, (1, "text"): Record(done=lambda: True)} if lanes else {1: task}
            assert module.document_stop_tasks(1, {"a": a, "b": b}, tasks, lanes) == [task]
            assert a.stopped and not b.stopped
    assert same("scan_users", [dict(id="a"), dict(id="b")], {"a": Record(user_id=2)}) == {2}
    assert same("scan_leases", {"a": Record(user_id=2, id=1), "b": Record(user_id=2, id=1)}) == "[[2, 1]]"


def test_scan_payload_and_edit_parameters_preserve_user_text():
    assert same("scan_model", [Record(connection=Record(id=4), models=["m"])], 4) == "m"
    for compact in (True, False):
        same("scan_payload", "m", b"image", "prompt", "prompt", lambda key: "custom", 200, compact)
    for restore in (True, False):
        for text in ("исходник", "abc", None):
            same("scan_page_change", "sid", 4, text, restore, ("short", "cut"), "check")
    row = dict(id="a", name="name", state="working", connection_id=2, model="m", pages=2, done_pages=1,
               failed_pages=0, origin="section", created=0, finished=None, mcp_source="hidden", source_media_id="s")
    view = same("document_card", row, {"a": Record()}, lambda job: "stage", lambda raw: "public", None, None)
    assert view["detail"] == "stage" and view["mcp"] == "public"
    assert same("scan_files", row, [dict(media_id=None), dict(media_id="s"), dict(media_id="p")]) == {"s", "p"}
    assert same("scan_to_chat", "name.pdf", "ё", 1) == ("name.md", "ё".encode())
    with pytest.raises(ValueError, match="1 000"):
        core.scan_to_chat("n", "x"*1001, 1000)
    same("scan_attachment_view", "id", "n", "ё", "file", len)


def test_translation_progress_and_subtitle_selection():
    stages = ("s", lambda ids: (4, 4), "ошибка", "стр.")
    assert same("translation_scan_stage", {"state": "working"}, *stages) == "стр. 4 из 4"
    assert same("translation_scan_stage", {"state": "done"}, *stages) is None
    with pytest.raises(ValueError, match="сбой"):
        core.translation_scan_stage({"state": "error", "detail": "сбой"}, *stages)
    row = dict(kind="file", name="x.SRT")
    for layout in (True, False):
        for mcp in (True, False):
            mode = same("translation_work", row, layout, mcp, [{"box": '{"layout":".srt"}'}])
            assert mode == ("subtitles" if layout and not mcp else "parts")
    assert same("translation_choices", "auto", "en", "auto", {"en": 1})
    same("translation_scan_failure", 2, 3, "missing", None, "{} из {}")
