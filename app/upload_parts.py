"""Обычные формы разбирает ядро. Расширенные заголовки и кодировки обрабатывает MIME-парсер."""
from email import policy
from email.parser import BytesParser

from studio_native import core


def parse(raw, content_type, expected, error):
    return core.multipart_form(raw, content_type, expected, error, _mime)


def _mime(raw, content_type, error):
    try:
        message = BytesParser(policy=policy.default).parsebytes(
            b"Content-Type: " + content_type.encode("ascii") + b"\r\nMIME-Version: 1.0\r\n\r\n" + raw)
    except UnicodeError:
        raise error("некорректный Content-Type", 400) from None
    if not message.is_multipart() or message.defects:
        raise error("некорректный multipart", 400)
    parts = list(message.iter_parts())
    return len(parts), map(core.mime_entry, parts)
