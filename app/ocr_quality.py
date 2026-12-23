"""Проверки выдачи OCR и осторожная сверка похожих букв внутри документа."""

import html
import re

from studio_native import core

SHORT = "возможно, часть текста страницы пропущена — сверьте со сканом"
TRUNCATED = "сохранена только распознанная часть страницы — сверьте со сканом"
INCOMPLETE = (SHORT, TRUNCATED)
CHECK_TEXT = "в тексте есть подозрительные символы — сверьте со сканом"
REPEAT = "модель зациклилась на повторе текста"
MIN_GLYPHS = 250

_TAG = re.compile(r"<[/!?a-zA-Z][^>\n]{0,2000}>")
_MARKDOWN_IMAGE = re.compile(r"!\[[^\]\n]{0,500}\]\([^\)\n]{0,2000}\)")
_FENCE = re.compile(r"(`{3,}|~{3,})[ \t]*(markdown|md|json)?", re.I)
_HEADING = re.compile(r"\A(?:#{1,6}[ \t]+|\*\*|<h[1-6]>)?"
                      r"([А-ЯЁ]{4,}(?:(?:[ \t]+|[ \t]*\n[ \t]*)[А-ЯЁ]{4,}){3})(?!\w)")


def unwrap(text: str, *, layout: bool = False) -> str:
    """Снять обёртку с ответов вида ```markdown …```, сохраняя внутреннюю разметку."""
    text = text.strip()
    opening, _, tail = text.partition("\n")
    wrapped = _FENCE.fullmatch(opening.rstrip())
    if wrapped and (layout or (wrapped[2] or "").lower() in ("markdown", "md")):
        body, _, closing = tail.rpartition("\n")
        if closing.strip() == wrapped[1]:
            return body.strip()
    return text


def garbled_chars(text: str) -> int:
    return core.garbled_chars(text)


def repeated(text: str) -> bool:
    """Узкий случай Translate: 8 одинаковых соседних строк от 12 знаков."""
    return core.repeated(text)


def visible_chars(markdown: str) -> int:
    text = html.unescape(_TAG.sub(" ", _MARKDOWN_IMAGE.sub(" ", markdown)))
    return core.alnum_count(text)


def short_read(text: str, glyphs: int) -> bool:
    # Сигнал сильного недобора, как в Translate. По растру нельзя подтвердить полноту текста.
    return glyphs >= MIN_GLYPHS and visible_chars(text) < 0.40 * glyphs


def extends(original: str, candidate: str) -> bool:
    """Дополнительный результат сохраняет все исходные строки дословно и в том же порядке."""
    count = visible_chars(original)
    if visible_chars(candidate) < count + max(20, count // 4):
        return False
    return core.preserves_lines(original, candidate)


def heading(text: str) -> re.Match[str] | None:
    """Начало заголовка из четырёх слов без цифр, кодов и ссылок."""
    return _HEADING.match(text)


def correct_heading(text: str, start: re.Match[str], crop: str) -> str:
    """Заменить одну букву, если три слова привязывают чтение к тому же заголовку на скане."""
    crop = re.sub(r"^#{1,6}[ \t]+", "", crop[:8000], flags=re.M)
    corrected = core.correct_heading(start[1], crop)
    return text if corrected is None else text[:start.start(1)] + corrected + text[start.end(1):]


def text_warning(text: str) -> str | None:
    if garbled_chars(text) or (not _TAG.search(text) and core.suspect_words(text)):
        return CHECK_TEXT
    return None


def reconcile(pages: dict[int, str], targets: set[int]) -> dict[int, str]:
    """Сверить свежие страницы с двумя другими версиями той же строки.

    Меняется одна визуально похожая строчная буква в слове обычного текста.
    Реквизиты, разметка, имена с заглавной и строки без двух свидетелей остаются посимвольно прежними.
    """
    # В HTML-блоке могут быть строки без тегов. Исключаем страницу целиком.
    plain = {n: text for n, text in pages.items() if not _TAG.search(text)}
    return core.reconcile(plain, list(targets & plain.keys())) if len(plain) >= 3 else {}
