"""Экспорт таблиц и документов, координаты и PDF. Эталон разработки без сборки Rust."""
from collections import namedtuple
import csv
import html
import io
import math
import re
from xml.sax.saxutils import escape

from .reference_speech import CONTROL


#: Тег — только элемент HTML по имени и в пределах строки: голые «<» и «>» (`<18`, `$x<5$`, `a < b > c`,
#: `x<y и z>w`) и обобщения вроде `List<int>` — текст, а не разметка; прежнее `<[^>]+>` резало их через абзацы.
HTML_TAG = re.compile(
    r"</?(?:a|abbr|b|bdi|bdo|big|blockquote|body|br|caption|center|cite|code|col|colgroup|dd|del|dfn|div|dl|dt|em|"
    r"figcaption|figure|font|h[1-6]|head|header|footer|hr|html|i|img|ins|kbd|li|mark|math|ol|p|pre|q|s|samp|small|"
    r"span|strike|strong|sub|sup|table|tbody|td|tfoot|th|thead|tr|tt|u|ul|var|wbr)"
    r"(?:\s[^<>\n]*)?/?>", re.I)

_SUP = str.maketrans("0123456789+-=()ni", "⁰¹²³⁴⁵⁶⁷⁸⁹⁺⁻⁼⁽⁾ⁿⁱ")
_SUB = str.maketrans("0123456789+-=()", "₀₁₂₃₄₅₆₇₈₉₊₋₌₍₎")
_SCRIPT = re.compile(r"<(sup|sub)\b[^<>\n]*>([^<>\n]*)</\1\s*>", re.I)


def _tags(name: str) -> tuple["re.Pattern", "re.Pattern"]:
    return re.compile(rf"<{name}\b", re.I), re.compile(rf"</{name}\s*>", re.I)


_TABLE, _CAPTION, _TR, _CELL = _tags("table"), _tags("caption"), _tags("tr"), _tags("t[dh]")


def _elements(tags: tuple["re.Pattern", "re.Pattern"], text: str) -> list[tuple[int, int, str, str]]:
    """Внешние элементы с учётом вложенности одноимённых тегов за один проход."""
    opening, closing = tags
    out, pos = [], 0
    while m := opening.search(text, pos):
        gt = text.find(">", m.end())
        end = closing.search(text, gt + 1) if gt >= 0 else None
        nested = opening.search(text, gt + 1) if end else None
        depth = 1
        while end:
            if nested and nested.start() < end.start():
                depth += 1
                nested = opening.search(text, nested.end())
            else:
                depth -= 1
                if not depth:
                    break
                end = closing.search(text, end.end())
        if not end:
            break
        out.append((m.start(), end.end(), text[m.end():gt], text[gt + 1:end.start()]))
        pos = end.end()
    return out


SPAN_MAX = 50                    # colspan/rowspan больше — разметка сломана или чужая: не раздувать текст
_PIPE_RULE = re.compile(r"^\s*\|?\s*:?-{3,}:?\s*(?:\|\s*:?-{3,}:?\s*)+\|?\s*$|^\s*\|\s*:?-{3,}:?\s*\|\s*$")
_PIPE = re.compile(r"(?<!\\)\|")


def _script(m: "re.Match") -> str:
    """`m<sup>2</sup>` → «m²», `H<sub>2</sub>O` → «H₂O»; знаков индекса нет — `^(…)` / `_(…)`."""
    table, mark = (_SUP, "^") if m.group(1).lower() == "sup" else (_SUB, "_")
    inner = m.group(2).strip()
    if inner and all(ord(c) in table for c in inner):
        return inner.translate(table)
    return f"{mark}{inner}" if len(inner) <= 1 else f"{mark}({inner})"


def _span(attrs: str, name: str) -> int:
    found = re.search(rf"\b{name}\s*=\s*[\"']?(\d+)", attrs, re.I)
    return max(1, min(SPAN_MAX, int(found.group(1).lstrip("0")[:6] or "0"))) if found else 1


def _flat(cell: str) -> str:
    """Ячейка одной строкой: перенос внутри — пробел, иначе строка таблицы распалась бы."""
    return " ".join(re.sub(r"<br\s*/?>", " ", cell, flags=re.I).split())


#: ячейка таблицы: текст, colspan, rowspan, заголовок (`th`, первая строка таблицы Markdown)
Cell = tuple[str, int, int, bool]


def _html_table(body: str, clean) -> tuple[list[str], list[list[Cell]]]:
    """Тело `<table>` — подписи (`caption`) и строки ячеек; `clean` — текст ячейки и подписи из её HTML."""
    rows = [[(clean(inner), _span(attrs, "colspan"), _span(attrs, "rowspan"), row[start + 2] in "hH")
             for start, _, attrs, inner in _elements(_CELL, row)] for *_, row in _elements(_TR, body)]
    return [clean(inner) for *_, inner in _elements(_CAPTION, body)], rows


def table_grid(rows: list[list[Cell]]) -> list[list[tuple]]:
    """Строки ячеек — сетка без сдвигов: место — `("cell", ячейка)` у её левого верхнего угла, `("up", ячейка)` —
    первый столбец ячейки сверху (rowspan), `("covered",)` — прочие места объединённой ячейки, `None` — пусто.
    Ячейки ниже и правее объединённой не съезжают; все строки — одной ширины. Ячейка, чей `colspan` налезает на
    столбец, занятый `rowspan` сверху (кривой HTML модели), укорачивается до него."""
    grid: list[list[tuple]] = []
    width_limit = min(16_384, 200_000 // max(1, len(rows)))
    below: dict[int, list] = {}      # столбец → [сколько ещё строк занимает ячейка сверху, ячейка, первый ли столбец]
    for row in rows:
        out: list = []

        def fill_spanned() -> None:
            while below.get(len(out)):
                left, cell, first = below[len(out)]
                if left == 1:
                    del below[len(out)]
                else:
                    below[len(out)][0] -= 1
                out.append(("up", cell) if first else ("covered",))

        for cell in row:
            fill_spanned()
            if len(out) + cell[1] > width_limit:
                return [[("cell", ("\t".join(c[0] for c in r), 1, 1, False))] for r in rows]
            span = 1                 # colspan до столбца, занятого сверху: объединения не пересекаются
            while span < cell[1] and not below.get(len(out) + span):
                span += 1
            cell = cell if span == cell[1] else (cell[0], span, *cell[2:])
            for k in range(cell[1]):
                if cell[2] > 1:
                    below[len(out)] = [cell[2] - 1, cell, k == 0]
                out.append(("cell", cell) if k == 0 else ("covered",))
        last = max(below, default=-1)
        while len(out) <= last:
            if below.get(len(out)):
                fill_spanned()
            else:
                out.append(None)
        grid.append(out)
    width = max(map(len, grid), default=0)
    return [r + [None] * (width - len(r)) for r in grid]


def grid_texts(grid: list[list[tuple]]) -> list[list[str]]:
    """Сетка — тексты: ячейка — в левом верхнем углу, объединённые места — пустые."""
    return [[slot[1][0] if slot and slot[0] == "cell" else "" for slot in row] for row in grid]


def _table(body: str) -> str:
    """Таблица HTML — строки ячеек через табуляцию; объединённые ячейки (`colspan`, `rowspan`) — пустые места
    по сетке, чтобы ячейки ниже и правее не съезжали; подпись (`caption`) — строкой над таблицей."""
    captions, rows = _html_table(body, _flat)
    lines = captions + ["\t".join(r).rstrip("\t") for r in grid_texts(table_grid(rows))]
    return "\n" + "\n".join(lines) + "\n"


def _tables(text: str) -> str:
    out, pos = [], 0
    for start, end, _, body in _elements(_TABLE, text):
        out += [text[pos:start], _table(body)]
        pos = end
    return "".join(out) + text[pos:]


def _pipe_lines(lines: list[str]) -> list[bool]:
    """Строки таблиц Markdown (`| a | b |` и строка `|---|---|` под заголовком)."""
    table = [False] * len(lines)
    for i, line in enumerate(lines):
        if i and _PIPE_RULE.match(line) and "|" in lines[i - 1]:
            table[i - 1] = table[i] = True
            j = i + 1
            while j < len(lines) and "|" in lines[j] and lines[j].strip():
                table[j] = True
                j += 1
    return table


def _pipe_cells(line: str) -> list[str]:
    return [re.sub(r"<br\s*/?>", " ", c, flags=re.I).strip().replace("\\|", "|")
            for c in _PIPE.split(line.strip().removeprefix("|").removesuffix("|"))]


def _pipes(text: str) -> str:
    """Таблица Markdown — ячейки через табуляцию."""
    lines = text.split("\n")
    out = []
    for line, inside in zip(lines, _pipe_lines(lines)):
        if not inside:
            out.append(line)
        elif not _PIPE_RULE.match(line):
            out.append("\t".join(_pipe_cells(line)).rstrip("\t"))
    return "\n".join(out)


_CELL_END = re.compile(r"</t[dh]\s*>\s*", re.I)
_ROW_END = re.compile(r"</tr\s*>\s*", re.I)
_LOOSE_OPEN = re.compile(r"<(?:table|thead|tbody|tfoot|tr|t[dh])\b", re.I)
_SPACES = re.compile(r"\s*")


def loose_table(text: str) -> str:
    """Теги таблицы вне целой `<table>` (обрывок куска перевода): ячейки — табуляцией, строки — переносом.
    Пробелы перед закрывающим тегом снимает `rstrip`, а не `\\s*` в начале выражения: оно перебирало бы длинный
    пробельный ряд с каждой его позиции — квадратично (20 000 пробелов — полсекунды). Открывающий тег с пробелами
    за ним снимается проходом, как в `_elements`: `<td\\b[^>]*>` искал бы `>` с каждого повторённого `<td ` (FXg G1)."""
    out, pos = [], 0
    while (m := _LOOSE_OPEN.search(text, pos)) and (gt := text.find(">", m.end())) >= 0:
        out.append(text[pos:m.start()])
        pos = _SPACES.match(text, gt + 1).end()
    text = "".join(out) + text[pos:]
    parts = _CELL_END.split(text)
    text = "\t".join([part.rstrip() for part in parts[:-1]] + parts[-1:])
    parts = _ROW_END.split(text)
    return "\n".join([part.rstrip("\t") for part in parts[:-1]] + parts[-1:])


_INLINE_MARKDOWN = re.compile(
    r"(?<!\\)`([^`\n]+)`|(?<!\*)\*\*(?=\S)([^*\n\t]*?\S)\*\*(?!\*)"
    r"|(?<![\w\\])__(?=\S)((?:(?!__)[^\n\t])*?\S)__(?![\w_])"
)


def _inline_markdown(text: str) -> str:
    return _INLINE_MARKDOWN.sub(lambda match: next(value for value in match.groups() if value is not None), text)


def md_plain(md: str) -> str:
    """Markdown модели — простым текстом: таблица HTML и Markdown — строки ячеек через табуляцию (объединённые
    ячейки — пустыми местами, `_table`), индексы `sup`/`sub` — знаками индекса, прочие теги убраны (`<br>` —
    перенос), сущности раскрыты; знаки заголовков, `**`, `__` и `` ` `` сняты."""
    text = loose_table(_pipes(_tables(_SCRIPT.sub(_script, md))))
    text = re.sub(r"<br\s*/?>", "\n", text, flags=re.I)
    text = html.unescape(HTML_TAG.sub("", text))
    text = re.sub(r"^[ \t]{0,3}#{1,6}[ \t]+", "", text, flags=re.M)
    text = _inline_markdown(text)
    return re.sub(r"\n{3,}", "\n\n", text).strip("\n ")       # табуляция — пустая первая ячейка, не пробел


# ---- структура для docx, xlsx и csv (аудит 05:I4): заголовки, списки, таблицы с объединёнными ячейками ----

#: хвост «## Заголовок ##» снимает `_heading_text`, не выражение: `(.*?)(?:[ \t]+#+)?$` перебирало бы пробелы квадратично
_HEADING = re.compile(r"^[ \t]{0,3}(#{1,6})[ \t]+(.*)$")
_HTML_HEADING = re.compile(r"^\s*<h([1-6])\b[^>]*>(.*?)</h\1\s*>\s*$", re.I)
_ITEM = re.compile(r"^([ \t]*)(?:([-*+•])|(\d{1,9})([.)]))[ \t]+(.*)$")


def _heading_text(text: str) -> str:
    text = text.rstrip()
    bare = text.rstrip("#")
    return bare.rstrip() if bare != text and (not bare or bare[-1] in " \t") else text


def _inline(text: str) -> str:
    """Текст заголовка, пункта, ячейки: индексы — знаками, теги сняты, сущности раскрыты, `**`, `__`, `` ` `` сняты."""
    text = html.unescape(HTML_TAG.sub("", _SCRIPT.sub(_script, text)))
    return _inline_markdown(text).strip(" \r\n")    # табуляция — пустая ячейка


def _text_blocks(text: str) -> list[tuple]:
    lines = loose_table(text).split("\n")
    pipes = _pipe_lines(lines)
    out: list[tuple] = []
    for i, line in enumerate(lines):
        if not pipes[i] and re.search(r"<br\s*/?>", line, flags=re.I):
            out.extend(_text_blocks(re.sub(r"<br\s*/?>", "\n", line, flags=re.I)))
            continue
        if pipes[i]:
            if _PIPE_RULE.match(line):
                continue
            row = [(_inline(c), 1, 1, i + 1 < len(lines) and pipes[i + 1] and bool(_PIPE_RULE.match(lines[i + 1])))
                   for c in _pipe_cells(line)]
            if i and pipes[i - 1] and out and out[-1][0] == "table":
                out[-1][1].append(row)
            else:
                out.append(("table", [row]))
            continue
        heading = _HTML_HEADING.match(line) or _HEADING.match(line)
        item = None if heading else _ITEM.match(line)
        if heading:
            level, value = (int(heading[1]) if heading[1].isdigit() else len(heading[1])), _inline(_heading_text(heading[2]))
            block = ("h", level, value)
        elif item:
            value = _inline(item[5])
            numbered = (int(item[3]), item[4]) if item[3] else None
            block = ("li", numbered, min(len(item[1].expandtabs(4)) // 2, 8), value)
        else:
            value = _inline(line)
            block = ("p", value)
        if value.strip():
            out.append(block)
    return out


def document_blocks(md: str, with_captions: bool) -> list[tuple]:
    """Markdown распознавания — блоки: `("h", уровень, текст)`, `("li", (номер, "." | ")") | None, уровень, текст)`,
    `("table", строки ячеек Cell)`, `("p", текст)` (ячейки строки таблицы вне целой `<table>` — через табуляцию).
    Таблицы — HTML (как пишет HunyuanOCR, с `colspan`/`rowspan`) и Markdown; подпись таблицы — абзацем над ней."""
    out: list[tuple] = []
    pos = 0
    for start, end, _, body in _elements(_TABLE, md):
        out += _text_blocks(md[pos:start])
        captions, rows = _html_table(body, lambda cell: _inline(_flat(cell)))
        out += [("p", c) for c in captions if c]
        if any(rows):
            table = ("table", rows)
            out.append((*table, " · ".join(c for c in captions if c)) if with_captions else table)
        pos = end
    return out + _text_blocks(md[pos:])


_SHEET = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
_NUMBER = re.compile(r"-?(?:0|[1-9]\d{0,14})(?:\.\d+)?")     # число — числом; «007», «1 250,00» — текстом


def _column(n: int) -> str:
    """0 → A, 25 → Z, 26 → AA."""
    out = ""
    n += 1
    while n:
        n, rest = divmod(n - 1, 26)
        out = chr(65 + rest) + out
    return out


def worksheet(grid: list[list[tuple]]) -> str:
    rows, merges = [], []
    for r, (texts, slots) in enumerate(zip(grid_texts(grid), grid), 1):
        cells = []
        for c, (text, slot) in enumerate(zip(texts, slots)):
            ref = f"{_column(c)}{r}"
            if slot and slot[0] == "cell" and (slot[1][1] > 1 or (slot[1][2] > 1 and r < len(grid))):
                merges.append(f'<mergeCell ref="{ref}:{_column(c + slot[1][1] - 1)}{min(len(grid), r + slot[1][2] - 1)}"/>')
            text = CONTROL.sub(" ", text)
            if _NUMBER.fullmatch(text) and len(text.lstrip("-").replace(".", "").lstrip("0").rstrip("0")) <= 15:
                cells.append(f'<c r="{ref}"><v>{text}</v></c>')
            elif text:
                cells.append(f'<c r="{ref}" t="inlineStr"><is><t xml:space="preserve">{escape(text)}</t></is></c>')
        rows.append(f'<row r="{r}">{"".join(cells)}</row>')
    merged = f'<mergeCells count="{len(merges)}">{"".join(merges)}</mergeCells>' if merges else ""
    return (f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?><worksheet xmlns="{_SHEET}">'
            f'<sheetData>{"".join(rows)}</sheetData>{merged}</worksheet>')


def grid_csv(grid: list[list[tuple]]) -> bytes:
    """Таблица CSV (RFC 4180, CRLF), UTF-8 с BOM — Excel иначе читает кириллицу в кодировке системы;
    объединённые ячейки — текст в левой верхней, остальные места пустые (как txt)."""
    out = io.StringIO()
    csv.writer(out, lineterminator="\r\n").writerows([CONTROL.sub(" ", t) for t in row] for row in grid_texts(grid))
    return ("﻿" + out.getvalue()).encode("utf-8")


_W = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"'


def _paragraph(text: str, bold: bool = False, size: "int | None" = None) -> str:
    props = ("<w:b/>" if bold else "") + (f'<w:sz w:val="{size}"/>' if size else "")
    run_props = f"<w:rPr>{props}</w:rPr>" if props else ""
    return f'<w:p><w:r>{run_props}<w:t xml:space="preserve">{escape(CONTROL.sub(" ", text))}</w:t></w:r></w:p>'


def _cells(line: str, rtl: bool = False, style: str = "", num: "tuple[int, int] | None" = None,
           bold: bool = False) -> str:
    """Абзац DOCX: ячейки строки таблицы — через `<w:tab/>`; `style` — стиль абзаца (`Heading1`…), `num` — пункт
    списка (`w:numId`, уровень); `rtl` — абзац справа налево (`w:bidi`, `w:rtl`)."""
    runs = "<w:tab/>".join(f'<w:t xml:space="preserve">{escape(CONTROL.sub(" ", cell))}</w:t>'
                           for cell in line.split("\t"))
    para = ((f'<w:pStyle w:val="{style}"/>' if style else "")
            + (f'<w:numPr><w:ilvl w:val="{num[1]}"/><w:numId w:val="{num[0]}"/></w:numPr>' if num else "")
            + ("<w:bidi/>" if rtl else ""))
    run = ("<w:b/>" if bold else "") + ("<w:rtl/>" if rtl else "")
    return ((f"<w:p><w:pPr>{para}</w:pPr>" if para else "<w:p>")
            + (f"<w:r><w:rPr>{run}</w:rPr>" if run else "<w:r>") + f"{runs}</w:r></w:p>")


TEXT_WIDTH = 9638                # ширина текста A4 с полями по 2 см, твипы: столбцы таблицы делят её поровну
BORDERS = "".join(f'<w:{side} w:val="single" w:sz="4" w:space="0" w:color="auto"/>'
                  for side in ("top", "left", "bottom", "right", "insideH", "insideV"))


class _Doc:
    """Тело DOCX из блоков (`blocks`): заголовки — стилями Heading, списки — нумерацией Word, таблицы — `w:tbl` с
    `w:gridSpan`/`w:vMerge`. Нумерованный пункт продолжает список, только если его номер — следующий на том же
    уровне: иначе — новый `w:num` со своим началом, номера документа остаются на местах."""

    def __init__(self, rtl: bool = False):
        self.rtl = rtl
        self.nums: list[tuple[int, int, int]] = []      # (abstractNum, уровень, начало) для w:num 2, 3, …
        self.open: dict[tuple[int, str], tuple[int, int]] = {}   # (уровень, знак) → (numId, следующий номер)

    def render(self, items: list[tuple], rtl: "bool | None" = None) -> list[str]:
        rtl = self.rtl if rtl is None else rtl
        out = []
        for b in items:
            if b[0] != "li" or b[1] is None:
                self.open = {k: v for k, v in self.open.items() if b[0] == "li" and k[0] < b[2]}
            if b[0] == "h":
                out.append(_cells(b[2], rtl, style=f"Heading{b[1]}"))
            elif b[0] == "li":
                out.append(_cells(b[3], rtl, num=(self._number(b[1], b[2]) if b[1] else 1, b[2])))
            elif b[0] == "table":
                if out and out[-1].startswith("<w:tbl>"):
                    out.append("<w:p/>")             # таблицы подряд Word склеил бы в одну
                out.append(self.table(table_grid(b[1]), rtl))
            else:
                out.append(_cells(b[1], rtl))
        return out

    def _number(self, numbered: tuple[int, str], level: int) -> int:
        value, mark = numbered
        self.open = {k: v for k, v in self.open.items() if k[0] <= level}
        known = self.open.get((level, mark))
        if known is None or known[1] != value:
            self.nums.append((1 if mark == "." else 2, level, value))
            known = (len(self.nums) + 1, value)
        self.open[(level, mark)] = (known[0], value + 1)
        return known[0]

    def table(self, grid: list[list[tuple]], rtl: bool, header: bool = False, cells=None) -> str:
        """Таблица из сетки (`_grid`); `cells(ячейка, столбец)` — XML содержимого ячейки (по умолчанию — абзац,
        заголовочная — жирным); `header` — первая строка повторяется на каждой странице."""
        width = len(grid[0]) if grid else 1
        col = TEXT_WIDTH // width
        rows = []
        for n, row in enumerate(grid):
            tcs = []
            for k, slot in enumerate(row):
                if slot and slot[0] == "covered":
                    continue
                cell = slot[1] if slot else ("", 1, 1, False)
                props = (f'<w:tcW w:w="{col * cell[1]}" w:type="dxa"/>'
                         + (f'<w:gridSpan w:val="{cell[1]}"/>' if cell[1] > 1 else "")
                         + ('<w:vMerge w:val="restart"/>' if slot and slot[0] == "cell" and cell[2] > 1 else "")
                         + ("<w:vMerge/>" if slot and slot[0] == "up" else ""))
                if not slot or slot[0] != "cell":
                    inner = "<w:p/>"
                else:
                    inner = cells(cell, k) if cells else _cells(cell[0], rtl, bold=cell[3])
                tcs.append(f"<w:tc><w:tcPr>{props}</w:tcPr>{inner}</w:tc>")
            head = "<w:trPr><w:tblHeader/></w:trPr>" if header and n == 0 else ""
            rows.append(f"<w:tr>{head}{''.join(tcs)}</w:tr>")
        cols = f'<w:gridCol w:w="{col}"/>' * width
        return (f'<w:tbl><w:tblPr>{"<w:bidiVisual/>" if rtl else ""}<w:tblW w:w="0" w:type="auto"/>'
                f"<w:tblBorders>{BORDERS}</w:tblBorders></w:tblPr>"
                f'<w:tblGrid>{cols}</w:tblGrid>{"".join(rows)}</w:tbl>')

    def cell(self, text: str, markdown: bool, rtl: bool) -> str:
        """Содержимое ячейки двуязычной таблицы: блоки Markdown или абзац на строку; ячейка кончается абзацем."""
        items = document_blocks(text, False) if markdown else [("p", line) for line in text.split("\n") if line.strip()]
        out = "".join(self.render(items, rtl))
        return out if out.endswith("</w:p>") else out + "<w:p/>"


def word_transcript(title, turns):
    body = [_paragraph(title, bold=True, size=32)]
    for head, text in turns:
        body += [_paragraph(head, bold=True), _paragraph(text)]
    return _word_parts(body)


def word_pages(title, pages):
    doc = _Doc()
    body = [_paragraph(title, bold=True, size=32)]
    for head, text, recognized in pages:
        body.append(_paragraph(head, bold=True))
        if recognized:
            body += doc.render(document_blocks(text, False))
        else:
            body.append(_cells(text))
    return _word_parts(body, doc.nums)


def word_text(title, text, markdown, rtl):
    doc = _Doc(rtl)
    items = document_blocks(text, False) if markdown else [("p", line) for line in text.split("\n") if line.strip()]
    return _word_parts([_paragraph(title, bold=True, size=32), *doc.render(items)], doc.nums)


def word_pairs(title, heads, pairs, markdown, rtl):
    doc = _Doc()
    grid = [[("cell", (h, 1, 1, True)) for h in heads]]
    grid += [[("cell", (source, 1, 1, False)), ("cell", (text, 1, 1, False))] for source, text in pairs]

    def cell(c: Cell, col: int) -> str:
        return _cells(c[0], rtl[col], bold=True) if c[3] else doc.cell(c[0], markdown, rtl[col])

    return _word_parts([_paragraph(title, bold=True, size=32), doc.table(grid, False, header=True, cells=cell)], doc.nums)


def _word_parts(body, nums=()):
    document = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
                f'<w:body>{"".join(body)}</w:body></w:document>')
    return document, _numbering(nums)


def _levels(fmt: str, text) -> str:
    return "".join(f'<w:lvl w:ilvl="{k}"><w:start w:val="1"/><w:numFmt w:val="{fmt}"/><w:lvlText w:val="{text(k)}"/>'
                   f'<w:lvlJc w:val="left"/><w:pPr><w:ind w:left="{720 * (k + 1)}" w:hanging="360"/></w:pPr></w:lvl>'
                   for k in range(9))


def _numbering(nums: "list[tuple[int, int, int]]") -> str:
    """Списки: `w:num` 1 — маркеры; 2, 3, … — нумерованные отрезки (`_Doc.nums`) со своим началом на своём уровне.
    Номер пункта — только своего уровня («5.», «5)»), как в распознанном тексте."""
    abstract = (f'<w:abstractNum w:abstractNumId="0">{_levels("bullet", lambda k: "•◦▪"[k % 3])}</w:abstractNum>'
                f'<w:abstractNum w:abstractNumId="1">{_levels("decimal", lambda k: f"%{k + 1}.")}</w:abstractNum>'
                f'<w:abstractNum w:abstractNumId="2">{_levels("decimal", lambda k: f"%{k + 1})")}</w:abstractNum>')
    own = "".join(f'<w:num w:numId="{n}"><w:abstractNumId w:val="{a}"/><w:lvlOverride w:ilvl="{level}">'
                  f'<w:startOverride w:val="{start}"/></w:lvlOverride></w:num>'
                  for n, (a, level, start) in enumerate(nums, 2))
    return (f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?><w:numbering {_W}>{abstract}'
            f'<w:num w:numId="1"><w:abstractNumId w:val="0"/></w:num>{own}</w:numbering>')


Line = namedtuple("Line", "text box")


_POINT = r"\((\d+),(\d+)\)"
#: ищутся пары точек, а не текст перед ними: ленивое `(.*?)` до пары на ответе без координат — O(n²)
_BOX = re.compile(rf"{_POINT},{_POINT}((?:,\(\d+,\d+\))*)")
_NUMBERS = re.compile(r"\d+")


def spot_lines(content, scale):
    def _clamp(v):
        return min(scale, max(0, int(v)))

    lines, pos = [], 0
    for m in _BOX.finditer(content):
        text, pos = content[pos:m.start()].strip(), m.end()
        if not text:
            continue
        values = [_clamp(v) for v in m.groups()[:4]] + [_clamp(v) for v in _NUMBERS.findall(m.group(5))]
        xs, ys = values[0::2], values[1::2]
        lines.append(Line(text, (min(xs), min(ys), max(xs), max(ys))))
    return lines


def _fits(last: Line, line: Line, gap, heights) -> bool:
    """`line` — следующая строка того же блока, что `last`."""
    lx1, ly1, lx2, ly2 = last.box
    x1, y1, x2, y2 = line.box
    h, lh = y2 - y1, ly2 - ly1
    return (ly1 < y1 and y1 - ly2 <= gap * h and x1 < lx2 and lx1 < x2
            and max(h, lh) <= heights * min(h, lh))


def _join(text: str, more: str) -> str:
    if text.endswith("-") and more[:1].islower():
        return text[:-1] + more
    return f"{text} {more}"


def spot_blocks(lines, gap, heights):
    """Блоки `{"source", "box": [x1, y1, x2, y2]}` в порядке первых строк."""
    blocks: list[dict] = []
    for row in lines:
        line = Line(*row)
        block = next((b for b in reversed(blocks) if _fits(b["last"], line, gap, heights)), None)
        if block is None:
            blocks.append({"source": line.text, "box": list(line.box), "last": line})
            continue
        box = block["box"]
        block["source"] = _join(block["source"], line.text)
        block["box"] = [min(box[0], line.box[0]), min(box[1], line.box[1]),
                        max(box[2], line.box[2]), max(box[3], line.box[3])]
        block["last"] = line
    return [(b["source"], tuple(b["box"])) for b in blocks]


def pdf_flow(text, scale, top, step, width):
    rows = [" ".join(line.split()) for line in text.splitlines()]
    rows = [r for r in rows if r]
    if not rows:
        return []
    step = min(step, (scale - 2 * top) / len(rows))
    return [(r, (top, top + k * step, min(scale - top, top + width * len(r)),
                 top + (k + 1) * step)) for k, r in enumerate(rows)]


def _utf16(char: str) -> str:
    return char.encode("utf-16-be").hex().upper()


def _num(v: float) -> str:
    return f"{v:.2f}".rstrip("0").rstrip(".")


class PdfFonts:
    """Знаки документа → (шрифт, код); шрифты пишутся в конце (`write`), когда известны все знаки."""

    def __init__(self):
        self.codes: dict[str, tuple[int, int]] = {}

    def code(self, char: str) -> tuple[int, int]:
        if char not in self.codes:
            n = len(self.codes)
            self.codes[char] = (n // 256, n % 256)
        return self.codes[char]

    def count(self) -> int:
        return (len(self.codes) + 256 - 1) // 256

    def cmap(self, k):
        chars = sorted((code, char) for char, (font, code) in self.codes.items() if font == k)
        last = chars[-1][0]
        blocks = []
        for at in range(0, len(chars), 100):
            part = chars[at:at + 100]
            blocks.append(f"{len(part)} beginbfchar\n"
                          + "".join(f"<{code:02X}> <{_utf16(char)}>\n" for code, char in part) + "endbfchar\n")
        return last, ("/CIDInit /ProcSet findresource begin\n12 dict begin\nbegincmap\n"
                         "/CIDSystemInfo << /Registry (Adobe) /Ordering (UCS) /Supplement 0 >> def\n"
                         "/CMapName /Adobe-Identity-UCS def\n/CMapType 2 def\n"
                         "1 begincodespacerange\n<00> <FF>\nendcodespacerange\n" + "".join(blocks)
                         + "endcmap\nCMapName currentdict /CMap defineresource pop\nend\nend\n").encode("ascii")

    def text(self, lines, box, scale, baseline, glyph):
        """Операторы невидимого текста: `box` — видимая область страницы (left, bottom, right, top) в pt."""
        left, bottom, right, top = box
        width, height = right - left, top - bottom
        out = ["BT 3 Tr"]
        for text, (x1, y1, x2, y2) in lines:
            chars = [c for c in text if c.isprintable() or c == " "]
            if not chars or x2 <= x1 or y2 <= y1:
                continue
            size = (y2 - y1) / scale * height
            x, y = left + x1 / scale * width, top - y2 / scale * height + baseline * size
            out.append(f"{_num(100 * (x2 - x1) / scale * width / (len(chars) * glyph / 1000 * size))} Tz"
                       f" 1 0 0 1 {_num(x)} {_num(y)} Tm")
            run, font = [], None
            for c in chars:
                k, code = self.code(c)
                if k != font and run:
                    out.append(f"/StudioOcr{font} {_num(size)} Tf <{''.join(run)}> Tj")
                    run = []
                font = k
                run.append(f"{code:02X}")
            out.append(f"/StudioOcr{font} {_num(size)} Tf <{''.join(run)}> Tj")
        out.append("ET")
        return "\n".join(out) if len(out) > 2 else ""


def text_rows(text, delimiter, limit):
    def parse(char):
        rows = []
        for row in csv.reader(io.StringIO(text), delimiter=char, strict=True):
            if any(len(field) > limit for field in row):
                raise csv.Error(f"field larger than field limit ({limit})")
            if row:
                rows.append(row)
        return rows

    choices = ("\t", ";", "|", ",")
    if delimiter in choices:
        rows = parse(delimiter)
    else:
        matches = []
        for char in choices:
            try:
                trial = parse(char)
            except csv.Error:
                continue
            if trial and len(trial[0]) > 1 and all(len(r) == len(trial[0]) for r in trial):
                matches.append(char)
        if len(matches) > 1:
            raise ValueError("укажите разделитель столбцов")
        if not matches and any(char in text for char in choices):
            raise ValueError("проверьте разделитель и число столбцов в каждой строке")
        rows = parse(matches[0] if matches else "\t")
    if not rows or any(len(r) != len(rows[0]) for r in rows):
        raise ValueError("проверьте число столбцов в каждой строке")
    return rows


def object_rows(items, limit):
    if not items or not all(isinstance(item, dict) for item in items):
        raise ValueError("нужен непустой массив объектов JSON")
    if any(isinstance(v, (list, dict)) or (isinstance(v, float) and not math.isfinite(v))
           for row in items for v in row.values()):
        raise ValueError("проверьте массив JSON")
    columns = list(dict.fromkeys(key for item in items for key in item))
    if not columns or (len(items) + 1) * len(columns) > limit:
        raise ValueError("проверьте размер таблицы")
    return [columns, *[[item.get(key) for key in columns] for item in items]]
