"""Extractive minutes. Decisions and tasks are candidate quotations from the original."""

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
    return core.recording_minutes(text, kind, mark, FORMS, MARKS, documents.DocumentError)
