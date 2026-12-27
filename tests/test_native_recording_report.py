"""Одна и несколько частей записи, подготовка текста, Markdown и XML протокола."""
from docx import Document
from docx.oxml import parse_xml

from speech import Segment
from studio_native import core, reference


def test_recording_batch_offsets_empty_parts_and_speaker_names():
    parts = [[Segment(0, 1, "b", "Первый"), Segment(1, 2, "b", "ещё")], [],
             [Segment(1, 2, "a", "Ответ"), Segment(2, 3, None, "Конец")]]

    def record(api, minutes):
        batch = api.RecordingBatch(minutes)
        assert batch.result() == ([], 0, "", "" if minutes else None)
        for i, segments in enumerate(parts):
            batch.append(segments, i * 10.0, f"Часть {i + 1}")
        rows, speakers, text, draft = batch.result()
        assert rows[1]["text"] == "Часть 3"
        assert [s["turn"] for s in batch.raw] == [0, 0, 2, 3]
        assert batch.raw[2]["start"] == 21
        return rows, speakers, text, draft, batch.raw

    for minutes in (True, False):
        assert record(core, minutes) == record(reference, minutes)


def test_minutes_document_heading_quotes_and_watermark():
    forms = {"meeting": ("Итоги", "Темы", "Решения", "Задачи")}
    marks = {"draft": 'Проект "А" & <Б>', "none": ""}

    def render(api, text, mark):
        result = api.minutes_document(text, "meeting", mark, forms, marks, Document, parse_xml)
        if result is None:
            return None
        doc, md = result
        return doc.element.body.xml, doc.sections[0].header._element.xml, md

    for text, mark in (("  ", "none"), ("Текст", "unknown"), ("Согласовали. Срок до 5 числа.", "draft"),
                       ("Первый\nВторой", "none")):
        assert render(core, text, mark) == render(reference, text, mark)
