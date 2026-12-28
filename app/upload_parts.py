"""Обычные формы разбирает ядро. Расширенные заголовки и кодировки обрабатывает MIME-парсер."""
from email import policy
from email.parser import BytesParser

from studio_native import core


def parse(raw, content_type, expected, error):
    return core.multipart_form(raw, content_type, expected, error, _mime)


def _mime(raw, content_type, error):
    return core.mime_fallback(raw, content_type, error, BytesParser(policy=policy.default).parsebytes, core.mime_entry)
