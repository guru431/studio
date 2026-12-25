"""Разбор MIME стандартной библиотекой. Ограничения отдельных форм проверяет ядро."""
from email import policy
from email.parser import BytesParser


def parse(raw, content_type, expected, error):
    if not content_type.lower().startswith("multipart/form-data;"):
        raise error(f"ожидается multipart/form-data с {expected}", 400)
    try:
        message = BytesParser(policy=policy.default).parsebytes(
            b"Content-Type: " + content_type.encode("ascii") + b"\r\nMIME-Version: 1.0\r\n\r\n" + raw)
    except UnicodeError:
        raise error("некорректный Content-Type", 400) from None
    if not message.is_multipart() or message.defects:
        raise error("некорректный multipart", 400)
    return list(message.iter_parts())


def decoded(parts):
    for part in parts:
        key = part.get_param("name", header="content-disposition")
        data = part.get_payload(decode=True)
        if part.defects or not key or not isinstance(data, bytes):
            yield None
        else:
            mime = part.get_content_type() if key == "audio" and part.get("content-type") else ""
            yield key, data, part.get_filename(), mime
