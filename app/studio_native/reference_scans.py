"""Выбор страниц, карты OCR и статистика серого изображения."""
import json

from PIL import ImageStat

from .reference_pages import page_indices


def scan_numbers(total, first, last, selected, tiff, limit):
    if selected:
        if len(selected) > 400 or first is not None or last is not None:
            raise ValueError("pages")
        pages = sorted(i+1 for i in page_indices(selected, total))
        if len(pages) > limit:
            raise ValueError("pages")
        return pages
    if tiff or first is None and last is None:
        if total > limit:
            raise ValueError("many")
        return list(range(1, total+1))
    first, last = 1 if first is None else first, total if last is None else last
    if not 1 <= first <= last <= total or last - first + 1 > limit:
        raise ValueError("pages")
    return list(range(first, last + 1))


def layout_only(text: str) -> bool:
    """Ответ HunyuanOCR — карта блоков с координатами без содержимого, а не текст страницы (cleaner
    `_layout_only`): массив объектов без поля с текстом."""
    from .reference import unwrap_ocr
    text = unwrap_ocr(text, layout=True)
    if not text.startswith("[") or "layout_type" not in text:
        return False
    try:
        blocks = json.loads(text)
    except ValueError:
        return not any(f'"{key}"' in text for key in ("text", "content", "markdown"))  # оборванная карта
    return isinstance(blocks, list) and bool(blocks) and all(
        isinstance(block, dict) and not any(str(block.get(key) or "").strip() for key in ("text", "content", "markdown"))
        for block in blocks)


def dark_scan(hist):
    return ImageStat.Stat(hist).median[0] < 96


def scan_contrast(hist, low, high):
    median = ImageStat.Stat(hist).median[0]
    if median < 96 and high - median >= 40:
        return True
    if 12 <= high - low < 155:
        return False
    return None


def blank_scan(hist, threshold, reduced):
    stats = ImageStat.Stat(hist)
    if stats.stddev[0] >= threshold:
        return False
    median = stats.median[0]
    return sum(count for value, count in enumerate(reduced()) if abs(value - median) >= 12) < 8
