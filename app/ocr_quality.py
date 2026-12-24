"""Проверки выдачи OCR и осторожная сверка похожих букв внутри документа."""

from studio_native import core

SHORT = "возможно, часть текста страницы пропущена — сверьте со сканом"
TRUNCATED = "сохранена только распознанная часть страницы — сверьте со сканом"
INCOMPLETE = (SHORT, TRUNCATED)
CHECK_TEXT = "в тексте есть подозрительные символы — сверьте со сканом"
REPEAT = "модель зациклилась на повторе текста"
MIN_GLYPHS = 250


def unwrap(text: str, *, layout: bool = False) -> str:
    """Снять обёртку с ответов вида ```markdown …```, сохраняя внутреннюю разметку."""
    return core.unwrap_ocr(text, layout)


def garbled_chars(text: str) -> int:
    return core.garbled_chars(text)


def repeated(text: str) -> bool:
    """Узкий случай Translate: 8 одинаковых соседних строк от 12 знаков."""
    return core.repeated(text)


def visible_chars(markdown: str) -> int:
    return core.visible_chars(markdown)


def short_read(text: str, glyphs: int) -> bool:
    # Сигнал сильного недобора, как в Translate. По растру нельзя подтвердить полноту текста.
    return glyphs >= MIN_GLYPHS and visible_chars(text) < 0.40 * glyphs


def extends(original: str, candidate: str) -> bool:
    """Дополнительный результат сохраняет все исходные строки дословно и в том же порядке."""
    return core.extends_ocr(original, candidate)


def heading(text: str) -> tuple[int, str] | None:
    """Смещение и начало заголовка из четырёх слов без цифр, кодов и ссылок."""
    return core.ocr_heading(text)


def correct_heading(text: str, start: tuple[int, str], crop: str) -> str:
    """Заменить одну букву, если три слова привязывают чтение к тому же заголовку на скане."""
    return core.repair_heading(text, start, crop)


def text_warning(text: str) -> str | None:
    return CHECK_TEXT if core.ocr_warning(text) else None


def reconcile(pages: dict[int, str], targets: set[int]) -> dict[int, str]:
    """Сверить свежие страницы с двумя другими версиями той же строки.

    Меняется одна визуально похожая строчная буква в слове обычного текста.
    Реквизиты, разметка, имена с заглавной и строки без двух свидетелей остаются посимвольно прежними.
    """
    # В HTML-блоке могут быть строки без тегов. Исключаем страницу целиком.
    return core.reconcile_ocr(pages, list(targets))
