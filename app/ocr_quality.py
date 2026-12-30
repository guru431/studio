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


garbled_chars = core.garbled_chars


# Узкий случай Translate: 8 одинаковых соседних строк от 12 знаков.
repeated = core.repeated


visible_chars = core.visible_chars


# Дополнительный результат сохраняет все исходные строки дословно и в том же порядке.
extends = core.extends_ocr


# Смещение и начало заголовка из четырёх слов без цифр, кодов и ссылок.
heading = core.ocr_heading


# Заменить одну букву, если три слова привязывают чтение к тому же заголовку на скане.
correct_heading = core.repair_heading


def text_warning(text: str) -> str | None:
    return CHECK_TEXT if core.ocr_warning(text) else None


def reconcile(pages: dict[int, str], targets: set[int]) -> dict[int, str]:
    """Сверить свежие страницы с двумя другими версиями той же строки.

    Меняется одна визуально похожая строчная буква в слове обычного текста.
    Реквизиты, разметка, имена с заглавной и строки без двух свидетелей остаются посимвольно прежними.
    """
    # В HTML-блоке могут быть строки без тегов. Исключаем страницу целиком.
    return core.reconcile_ocr(pages, list(targets))
