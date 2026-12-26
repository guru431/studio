"""Имена и общая длина вложений до отправки задания мосту."""
import base64


def _field(item, key, message):
    if not isinstance(item, dict) or not isinstance(item.get(key), str):
        raise ValueError(message)
    return item[key]


def _decoded_size(item, message):
    data = _field(item, "data", message)
    try:
        return len(base64.b64decode(data, validate=True))
    except ValueError:
        raise ValueError(message) from None


def turn_images(images, limit, maximum):
    total = 0
    for image in images:
        size = _decoded_size(image, "изображение не читается")
        total += size
        if not size:
            raise ValueError("изображение пустое")
        if size > limit or total > maximum:
            raise OverflowError("изображения больше предела: 10 МиБ на файл, 30 МиБ всего")
    return [image for image in images]


def turn_attachments(items, images, limit, maximum):
    # Изображения уже проверены _turn_images; размер вычисляется без повторного декодирования.
    total = 0
    for image in images:
        data = _field(image, "data", "изображение не читается")
        total += len(data) // 4 * 3 - data[-2:].count("=")
    result = []
    for item in items:
        name = _field(item, "name", "нужно имя вложения").replace("\\", "/").rsplit("/", 1)[-1]
        name = "".join(c for c in name if c.isprintable()).strip(" .")
        if not name:
            raise ValueError("нужно имя вложения")
        size = _decoded_size(item, "вложение не читается")
        total += size
        if size > limit or total > maximum:
            raise OverflowError("вложения больше предела: 10 МиБ на файл, 30 МиБ всего")
        result.append({**item, "name": name})
    return result
