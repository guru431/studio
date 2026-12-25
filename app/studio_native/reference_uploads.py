"""Пределы полей multipart и размеры нормализованного изображения."""
from pathlib import Path


def _text(data):
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        raise ValueError("поля формы должны быть в UTF-8", 400) from None


def image_fields(parts, extra, keys, limit, mask_limit):
    fields, image, label = {}, None, keys[0]
    for part in parts:
        if part is None:
            raise ValueError("некорректная часть multipart", 400)
        key, data, filename, _ = part
        if key == "mask" and extra is not None:
            if key in extra or not data or len(data) > mask_limit:
                raise ValueError("нужна одна непустая маска до 10 МиБ", 400)
            extra[key] = data
        elif key in keys:
            if image is not None:
                raise ValueError(f"нужен ровно один файл {label}", 400)
            if not data or len(data) > limit:
                raise ValueError(f"фото должно быть непустым и не больше {limit >> 20} МиБ", 413)
            image = data
        else:
            if filename is not None:
                raise ValueError(f"лишний файл в поле {key[:40]!r}: картинка — в поле {label}", 400)
            if key in fields or len(data) > 128 * 1024:
                raise ValueError("повторное или слишком большое поле формы", 400)
            fields[key] = _text(data)
    if image is None:
        raise ValueError(f"нужен файл {label} (PNG, JPEG или WebP)", 400)
    return fields, image


def audio_type(mime, name, extensions):
    mime = mime.split(";")[0].strip().lower()
    if mime.startswith(("audio/", "video/")):
        return mime
    if mime in ("", "application/octet-stream"):
        return extensions.get(Path(name).suffix.lower())
    return None


def audio_fields(parts, limit, field_limit, extensions, wrong_mime):
    fields, sound = {}, None
    for part in parts:
        if part is None:
            raise ValueError("некорректная часть multipart", 400)
        key, data, filename, mime = part
        if key == "audio":
            if sound is not None:
                raise ValueError("нужна одна запись audio", 400)
            if not data:
                raise ValueError("пустая запись", 400)
            if len(data) > limit:
                raise ValueError(f"запись больше {limit >> 20} МиБ", 413)
            sound, name = data, filename or "audio"
            kind = audio_type(mime, name, extensions)
            if kind is None:
                raise ValueError(wrong_mime, 415)
        elif filename is not None or key in fields or len(data) > field_limit:
            raise ValueError("лишний файл или слишком большое поле формы", 400)
        else:
            fields[key] = _text(data)
    if sound is None:
        raise ValueError("нужна запись audio", 400)
    return fields, sound, kind, name


def document_fields(parts, count, maximum, limit, clean):
    wrong = "нужен ровно один файл в поле file" if maximum == 1 else "нужны файлы в поле file"
    if not count or maximum == 1 and count != 1:
        raise ValueError(wrong, 400)
    if count > maximum:
        raise ValueError(f"больше {maximum} файлов за раз", 422)
    out = []
    for part in parts:
        if part is None or part[0] != "file" or not part[2]:
            raise ValueError(wrong, 400)
        _, data, name, _ = part
        if not data or len(data) > limit:
            raise ValueError(f"файл должен быть непустым и не больше {limit >> 20} МиБ", 413)
        out.append((clean(name), data))
    if sum(len(data) for _, data in out) > limit:
        raise ValueError(f"файлы вместе больше {limit >> 20} МиБ", 413)
    return out


def thumbnail_size(width, height):
    scale = min(1, 2048 / width, 2048 / height, (2 * 1024 * 1024 / (width * height)) ** 0.5)
    return max(1, int(width * scale)), max(1, int(height * scale))
