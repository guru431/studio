"""Extractive minutes. Decisions and tasks are candidate quotations from the original."""
from io import BytesIO

import documents
from studio_native import core

FORMS = {
    "meeting": ("Протокол встречи", "Обсуждение", "Решения", "Поручения и сроки"),
    "conference": ("Сводка конференции", "Темы выступлений", "Выводы", "Рекомендации"),
    "lecture": ("Конспект лекции", "Основные тезисы", "Определения и выводы", "Задания"),
    "review": ("Обзор материала", "Содержание", "Ключевые выводы", "Следующие шаги"),
    "interview": ("Сводка интервью", "Ответы", "Позиции", "Вопросы"),
    "briefing": ("Конспект инструктажа", "Порядок действий", "Ограничения", "Контроль"),
    "incident": ("Разбор инцидента", "Хронология", "Причины и последствия", "Меры"),
}
MARKS = {"none": "", "internal": "Для внутреннего пользования", "confidential": "Конфиденциально",
         "sample": "Образец", "draft": "Черновик"}


outline = core.minutes_outline


def build(text, kind="meeting", mark="none"):
    from docx import Document
    from docx.oxml import parse_xml

    report = core.minutes_document(text, kind, mark, FORMS, MARKS, Document, parse_xml)
    if report is None:
        raise documents.DocumentError("Проверьте текст и форму протокола")
    doc, md = report
    output = BytesIO()
    doc.save(output)
    return [("minutes.md", md), ("minutes.docx", output.getvalue())]
