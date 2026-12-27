"""Эталон multipart использует MIME-разбор для всех форм."""


def multipart_form(raw, content_type, expected, error, mime):
    if not content_type.lower().startswith("multipart/form-data;"):
        raise error(f"ожидается multipart/form-data с {expected}", 400)
    return mime(raw, content_type, error)


def history_fit(fmt, size, maximum, history):
    width, height = size
    return fmt in ("PNG", "JPEG", "WEBP") and maximum < width * height <= history


def photo_fields(fields, source):
    if source is not None:
        fields["source_media_id"] = source.decode("utf-8", "replace")
    elif "source_media_id" in fields:
        raise ValueError("нужно одно фото: файл или фото из истории")
    return fields
