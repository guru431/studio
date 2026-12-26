"""Паритет карточек «В работе» при расхождении истории и текущих этапов."""
from types import SimpleNamespace

import pytest

from studio_native import core, reference

pytestmark = pytest.mark.skipif(core is reference, reason="Сначала запустите app/studio_native/build.py")


def mark(item, section, ident):
    item["card"] = (section, ident)


def waiting(row):
    assert row["id"] == "waiting"
    return "очередь · 2"


def panels(section, jobs, **fields):
    rows = [dict(id=ident, created=2, state=state, finished=end, detail="запись", **fields)
            for ident, state, end in (("live", "working", None), ("next", "queued", None),
                                      ("waiting", "queued", None), ("end", "done", 5), ("bad", "failed", 6))]
    labels = ({"done": "done", "failed": "error"}, "/api/{}/cancel", {"m": "Модель"})
    args = section, rows, jobs, labels, mark, waiting, ({"end", "bad"}, "нет страниц")
    result = core.job_panels(*args)
    assert result == reference.job_panels(*args)
    assert ["card" in item for item in result] == [True, True, True, False, False]
    return result


@pytest.mark.parametrize("section", ["transcribe", "ocr", "translate"])
def test_stages_and_unread_scan(section):
    jobs = {key: SimpleNamespace(stage="этап") for key in ("live", "next", "end")}
    items = panels(section, jobs, name="Файл", layer_prior=1)
    assert [item["detail"] for item in items] == [
        "этап", "этап" if section == "transcribe" else "запись",
        "очередь · 2" if section == "transcribe" else "запись",
        "нет страниц" if section == "ocr" else "запись", "запись"]
    assert items[3]["state"] == ("error" if section == "ocr" else "done")


def test_series_start_and_transfer_snapshot():
    job = SimpleNamespace(started=3, detail="генерация")
    photos = panels("photo", {"live": job, "end": job}, kind="edit", model="m")
    assert photos[0]["detail"] == "генерация" and photos[3]["detail"] == "запись"
    assert [item["started"] for item in photos] == [3, 2, 2, 3, 2]
    transfers = {"live": {"received": 2, "total": None}, "next": {}}
    videos = panels("video", transfers, seconds=4, progress=90)
    assert videos[0]["progress"] is None and videos[2]["progress"] == 90
    assert videos[0]["transfer"] is not transfers["live"]
    for ident in ("live", "next", "unknown"):
        assert core.video_transfer(transfers, ident) == reference.video_transfer(transfers, ident)


def test_chat_streams_and_finished_answers():
    rows = [dict(id=i, created=1, title="", chat_id="c") for i in range(3)]
    streams = {0: SimpleNamespace(content="ответ"), 1: SimpleNamespace(content="")}
    for answers in (None, {i: (10, "c", 2, "done") for i in range(3)}):
        args = rows, streams, answers, mark
        items = core.chat_panels(*args)
        assert items == reference.chat_panels(*args)
        assert all(("card" in item) == (answers is None) for item in items)
