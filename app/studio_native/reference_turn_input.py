"""Имена и общая длина вложений до отправки задания мосту."""
import base64


def turn_images(images, limit, maximum):
    total = 0
    for image in images:
        try:
            raw = base64.b64decode(image["data"], validate=True)
        except ValueError:
            raise ValueError("изображение не читается") from None
        total += len(raw)
        if not raw:
            raise ValueError("изображение пустое")
        if len(raw) > limit or total > maximum:
            raise OverflowError("изображения больше предела: 10 МиБ на файл, 30 МиБ всего")
    return [image for image in images]


def turn_attachments(items, images, limit, maximum):
    # Изображения уже проверены _turn_images; размер вычисляется без повторного декодирования.
    total = sum(len(image['data']) // 4 * 3 - image['data'][-2:].count('=') for image in images)
    result = []
    for item in items:
        name = item["name"].replace("\\", "/").rsplit("/", 1)[-1]
        name = "".join(c for c in name if c.isprintable()).strip(" .")
        if not name:
            raise ValueError("нужно имя вложения")
        try:
            raw = base64.b64decode(item["data"], validate=True)
        except ValueError:
            raise ValueError("вложение не читается") from None
        total += len(raw)
        if len(raw) > limit or total > maximum:
            raise OverflowError("вложения больше предела: 10 МиБ на файл, 30 МиБ всего")
        result.append({**item, "name": name})
    return result
