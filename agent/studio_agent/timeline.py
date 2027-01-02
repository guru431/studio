"""Порядок текста и инструментов; текст хранится один раз, сегменты ссылаются на его позиции."""

from .native import core

MAX_PARTS = core.TIMELINE_MAX
width = core.timeline_width
text_part = core.text_part
append_text = core.append_text
append_step = core.append_step
tail = core.timeline_tail
compact = core.timeline_compact
