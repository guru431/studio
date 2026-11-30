"""Проверки выдачи OCR и осторожная сверка похожих букв внутри документа."""

import html
import re
import unicodedata
from collections import Counter
from itertools import groupby

SHORT = "возможно, часть текста страницы пропущена — сверьте со сканом"
TRUNCATED = "сохранена только распознанная часть страницы — сверьте со сканом"
INCOMPLETE = (SHORT, TRUNCATED)
CHECK_TEXT = "в тексте есть подозрительные символы — сверьте со сканом"
REPEAT = "модель зациклилась на повторе текста"
MIN_GLYPHS = 250

_TAG = re.compile(r"<[/!?a-zA-Z][^>\n]{0,2000}>")
_MARKDOWN_IMAGE = re.compile(r"!\[[^\]\n]{0,500}\]\([^\)\n]{0,2000}\)")
_FENCE = re.compile(r"(`{3,}|~{3,})[ \t]*(markdown|md|json)?", re.I)
_LINE_FENCE = re.compile(r"^ {0,3}(`{3,}|~{3,})(.*)$")
_WORD = re.compile(r"(?<![^\s(«])[^\W\d_]{4,}(?=[\s,!?;:)»]|\.(?:\s|$)|$)")
_PROTECTED = re.compile(r"[<>{}\[\]`|$@\\/_*=:#~]")
_MARKERS = re.compile(r"^\s*(?:[-+>#]|\d+\.)\s", re.M)
_LOOKALIKE = str.maketrans("aceopxy", "асеорху")
_CYRILLIC = re.compile(r"[а-яё]")
_LATIN = re.compile(r"[a-z]")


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
    return text.count("(cid:") + sum(c == "\ufffd" or unicodedata.category(c) == "Co" for c in text)


def repeated(text: str) -> bool:
    """Узкий случай Translate: 8 одинаковых соседних строк от 12 знаков."""
    for line, run in groupby(map(str.strip, text.splitlines())):
        if len(line) >= 12 and sum(c.isalnum() for c in line) >= 6 and sum(1 for _ in run) >= 8:
            return True
    return False


def visible_chars(markdown: str) -> int:
    text = html.unescape(_TAG.sub(" ", _MARKDOWN_IMAGE.sub(" ", markdown)))
    return sum(c.isalnum() for c in text)


def short_read(text: str, glyphs: int) -> bool:
    # Сигнал сильного недобора, как в Translate. По растру нельзя подтвердить полноту текста.
    return glyphs >= MIN_GLYPHS and visible_chars(text) < 0.40 * glyphs


def extends(original: str, candidate: str) -> bool:
    """Дополнительный результат сохраняет все исходные строки дословно и в том же порядке."""
    count = visible_chars(original)
    if visible_chars(candidate) < count + max(20, count // 4):
        return False
    lines = iter(candidate.splitlines())
    return all(any(line == expected for line in lines)
               for expected in original.splitlines() if expected.strip())


def _plain_lines(text: str):
    if _TAG.search(text):                      # HTML-блок может содержать строки без тегов
        return
    fence = None
    for index, line in enumerate(text.splitlines(keepends=True)):
        marker = _LINE_FENCE.match(line)
        if fence:
            if marker and marker[1].startswith(fence) and not marker[2].strip():
                fence = None
        elif marker:
            fence = marker[1]
        elif not (_PROTECTED.search(line) or _MARKERS.match(line) or line.startswith(("    ", "\t"))):
            yield index, line


def _variant(word: str) -> str:
    if len(_LATIN.findall(word)) != 1 or len(_CYRILLIC.findall(word)) != len(word) - 1:
        return word
    return word.translate(_LOOKALIKE)


def text_warning(text: str) -> str | None:
    if garbled_chars(text) or any(_variant(m[0]) != m[0] for _, line in _plain_lines(text) for m in _WORD.finditer(line)):
        return CHECK_TEXT
    return None


def reconcile(pages: dict[int, str], targets: set[int]) -> dict[int, str]:
    """Сверить свежие страницы с двумя другими версиями той же строки.

    Меняется одна визуально похожая строчная буква в слове обычного текста.
    Реквизиты, разметка, имена с заглавной и строки без двух свидетелей остаются посимвольно прежними.
    """
    if len(pages) < 3:
        return {}
    page_lines = {n: {line.strip() for _, line in _plain_lines(text)} for n, text in pages.items()}
    witnesses = Counter(line for lines in page_lines.values() for line in lines)
    result = {}
    for n in targets:
        text = pages[n]
        lines = text.splitlines(keepends=True)
        own = page_lines[n]
        for index, line in _plain_lines(text):
            candidate = _WORD.sub(lambda m: _variant(m[0]), line)
            if candidate != line and witnesses[candidate.strip()] - (candidate.strip() in own) >= 2:
                lines[index] = candidate
        corrected = "".join(lines)
        if corrected != text:
            result[n] = corrected
    return result
