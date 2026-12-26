"""Выгрузки расшифровки (спека 2026-10-20-studio-sections-voice-design, 6.3): txt — реплики с
именами и временем, srt — субтитры не длиннее SRT_MAX_SEC и SRT_MAX_CHARS (спека
2026-10-21-studio-transcript-edit-chat-design, раздел 7), docx — то же в Word.

Для DOCX ядро составляет XML текста и нумерации, сервер упаковывает его со стилями и связями в ZIP.
Заголовок — имя записи, на реплику — строка «Собеседник N · мм:сс» жирным и абзац текста.
Текст экранируется: в расшифровке бывают `<`, `>` и `&`.
Управляющих знаков в SRT и DOCX нет: пустая строка внутри субтитра для плеера — его
конец, а `\\x0b` и прочие C0 делают XML DOCX недействительным.
Сегмент — словарь `{"speaker", "start", "end", "text"}` (итог transcripts.py).

Распознанный документ (ocr.py) — `pages_txt`, `pages_md`, `pages_docx`: страница за страницей с
заголовком «Страница N»; в txt Markdown модели — простым текстом (`md_plain`: таблицы — строками с
табуляцией), в md — как есть, в docx — структурой (`blocks`): заголовки — стилями Heading, списки —
нумерацией Word, таблицы — `w:tbl` с объединёнными ячейками (`w:gridSpan`, `w:vMerge`). Таблицы документа
(`tables`) — ещё книгой `xlsx` (лист на таблицу) и `tables_csv`. Двуязычный перевод — `pairs_docx`.

Язык выгрузки (`Lang`) — язык интерфейса устройства: страница передаёт его запросом (`?lang=`, у чата — поле
`lang`), без него — русский (скрипты, прежние страницы). Переводятся только слова Studio: подписи выгрузки
(`ENGLISH`, `word`) и сохранённые в базе слова сервера — причина нераспознанной страницы, ошибка ответа и шага чата,
имя шага моста (`server_word`, как страница — `i18n_words.message`); имена собеседников, заданные пользователем,
тексты и имена файлов остаются как есть."""
import io
import zipfile
from typing import Literal

import i18n_words
from studio_native import core

SRT_MAX_SEC = 7
SRT_MAX_CHARS = 84               # две строки по 42
DOCX_MIME = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
TYPES = {"txt": "text/plain; charset=utf-8", "srt": "application/x-subrip; charset=utf-8", "docx": DOCX_MIME,
         "md": "text/markdown; charset=utf-8", "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
         "csv": "text/csv; charset=utf-8", "zip": "application/zip"}

CONTENT_TYPES = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                 '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
                 '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
                 '<Default Extension="xml" ContentType="application/xml"/>'
                 '<Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.'
                 'wordprocessingml.document.main+xml"/>'
                 '<Override PartName="/word/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.'
                 'wordprocessingml.styles+xml"/>'
                 '<Override PartName="/word/numbering.xml" ContentType="application/vnd.openxmlformats-officedocument.'
                 'wordprocessingml.numbering+xml"/></Types>')
_REL = "http://schemas.openxmlformats.org/officeDocument/2006/relationships/"
RELS = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        f'<Relationship Id="rId1" Type="{_REL}officeDocument" Target="word/document.xml"/></Relationships>')
DOCUMENT_RELS = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                 '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                 f'<Relationship Id="rId1" Type="{_REL}styles" Target="styles.xml"/>'
                 f'<Relationship Id="rId2" Type="{_REL}numbering" Target="numbering.xml"/></Relationships>')
_W = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"'
#: стили абзацев: Normal и встроенные «heading 1…6» (Word узнаёт их по имени: навигация, оглавление)
STYLES = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
          f'<w:styles {_W}><w:style w:type="paragraph" w:default="1" w:styleId="Normal"><w:name w:val="Normal"/>'
          '</w:style>' + "".join(
              f'<w:style w:type="paragraph" w:styleId="Heading{n}"><w:name w:val="heading {n}"/>'
              '<w:basedOn w:val="Normal"/><w:next w:val="Normal"/><w:qFormat/><w:pPr><w:keepNext/>'
              f'<w:spacing w:before="240" w:after="80"/><w:outlineLvl w:val="{n - 1}"/></w:pPr>'
              f'<w:rPr><w:b/><w:sz w:val="{size}"/></w:rPr></w:style>'
              for n, size in enumerate((32, 28, 26, 24, 22, 22), 1)) + '</w:styles>')

Lang = Literal["ru", "en"]
#: слова скачиваемых файлов (расшифровка, сканы, перевод, чат) по-английски; где страница пишет то же самое
#: (`app/static/en.js`), перевод совпадает — сверяет tests/test_exports.py
ENGLISH = {
    "Собеседник {}": "Speaker {}",
    "Страница {}": "Page {}",
    "[пустая страница]": "[empty page]",
    "[не распознана: {}]": "[not recognized: {}]",
    "[не распознана]": "[not recognized]",
    "Перевод": "Translation",
    "Исходник": "Source",
    "Таблица {}": "Table {}",
    "Чат": "Chat",
    "Пользователь": "User",
    "Помощник": "Assistant",
    "(ответ не дописан)": "(answer not finished)",
    "Ошибка: {}": "Error: {}",
    "Поиск: «{}»": "Search: “{}”",
    "Поиск": "Search",
    "Страница: {}": "Page: {}",
    "Ролик: {}": "Video: {}",
    "Инструмент": "Tool",
    "Знания": "Knowledge",
    "Источники ({})": "Sources ({})",
    "Вызовы инструментов ({})": "Tool calls ({})",
    "Команда": "Command",
    "Рассуждение": "Reasoning",
    "Вложение: {}": "Attachment: {}",
    "Файл": "File",
    "Навык: {}": "Skill: {}",
    "Часть: {}": "Part: {}",
}


def word(text: str, lang: str, *values) -> str:
    """Слова Studio в выгрузке на языке `lang`; `values` — подстановки `{}` (пользовательское — как есть)."""
    return (ENGLISH[text] if lang == "en" else text).format(*values)


def server_word(text: str, lang: str) -> str:
    """Слова сервера или моста из базы (отказ, причина) на языке `lang` — так же, как их переводит страница."""
    return i18n_words.message(text) if lang == "en" else text


def stamp(seconds: float) -> str:
    """мм:сс, с часом — ч:мм:сс."""
    return core.transcript_stamp(seconds)


def txt(segments: list[dict], lang: Lang = "ru") -> str:
    return core.transcript_txt(segments, lang, ENGLISH, server_word)


def srt(segments: list[dict], raw: "list[dict] | None" = None, lang: Lang = "ru") -> str:
    """Субтитры не длиннее SRT_MAX_SEC и SRT_MAX_CHARS. Реплика без правки текста — по своим сегментам
    распознавания (`raw`, поле `turn`), иначе — по своему тексту; имя — у первого субтитра реплики.
    Время не убывает, субтитры не перекрываются; без длительности (внешний сервис) — 1 с, но не дальше
    начала следующего."""
    return core.transcript_captions(segments, raw or (), (SRT_MAX_SEC, SRT_MAX_CHARS), lang, ENGLISH, server_word)


def docx(segments: list[dict], title: str, lang: Lang = "ru") -> bytes:
    return _package(*core.transcript_word(segments, title, lang, ENGLISH, server_word))


# ---- распознавание (спека 2026-10-27-studio-ocr-design, 6.4): страница — {"n", "state", "text", "detail"} ----

SPAN_MAX = core.SPAN_MAX
Cell = tuple[str, int, int, bool]


def _grid(rows: list[list[Cell]]) -> list[list[tuple]]:
    """Общая прямоугольная сетка с учётом colspan, rowspan и предела числа ячеек."""
    return core.table_grid(rows)


def _texts(grid: list[list[tuple]]) -> list[list[str]]:
    return core.grid_texts(grid)


def _loose(text: str) -> str:
    return core.loose_table(text)


def md_plain(md: str) -> str:
    """Простой текст распознанной страницы с таблицами через табуляцию."""
    return core.md_plain(md)


def blocks(md: str, *, with_captions=False) -> list[tuple]:
    """Markdown распознавания — блоки: `("h", уровень, текст)`, `("li", (номер, "." | ")") | None, уровень, текст)`,
    `("table", строки ячеек Cell)`, `("p", текст)` (ячейки строки таблицы вне целой `<table>` — через табуляцию).
    Таблицы — HTML (как пишет HunyuanOCR, с `colspan`/`rowspan`) и Markdown; подпись таблицы — абзацем над ней."""
    return core.document_blocks(md, with_captions)


def tables(pages: list[dict]) -> list[list[list[tuple]]]:
    """Таблицы распознанных страниц по порядку — сетками (`_grid`)."""
    return [grid for grid, _, _ in table_catalog(pages)]


def table_catalog(pages: list[dict]) -> list[tuple[list, int, str]]:
    return core.table_catalog(pages)


def _page_sections(pages, lang):
    return core.scan_sections(pages, lang, ENGLISH, server_word)


def pages_txt(pages: list[dict], lang: Lang = "ru") -> str:
    return core.page_text(_page_sections(pages, lang), False)


def pages_md(pages: list[dict], lang: Lang = "ru") -> str:
    return core.page_text(_page_sections(pages, lang), True)


def pages_docx(pages: list[dict], title: str, lang: Lang = "ru") -> bytes:
    return _package(*core.word_pages(title, _page_sections(pages, lang)))


def text_docx(text: str, title: str, markdown: bool = True, rtl: bool = False) -> bytes:
    """Перевод (спека 2026-10-28-studio-translator-design, 6.2): заголовок, затем текст — как pages_docx без
    страниц. Markdown распознавания (`markdown`) — блоками (заголовки, списки, таблицы); простой текст —
    абзац на строку как есть: `List<int>` и обратные кавычки остаются. `rtl` — перевод на язык письма справа
    налево (`translate_text.RTL`): абзацы и таблицы текста — справа налево."""
    return _package(*core.word_text(title, text, markdown, rtl))


def pairs_docx(pairs: list[tuple[str, str]], title: str, heads: tuple[str, str], markdown: bool = True,
               rtl: tuple[bool, bool] = (False, False)) -> bytes:
    """Двуязычный перевод (аудит 05:I5): заголовок и таблица в два столбца — кусок исходника и его перевод строкой,
    шапка (`heads`) повторяется на каждой странице; `rtl` — письмо справа налево у исходника и у перевода."""
    return _package(*core.word_pairs(title, heads, pairs, markdown, rtl))


def _package(document: str, numbering: str) -> bytes:
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("[Content_Types].xml", CONTENT_TYPES)
        z.writestr("_rels/.rels", RELS)
        z.writestr("word/_rels/document.xml.rels", DOCUMENT_RELS)
        z.writestr("word/document.xml", document)
        z.writestr("word/styles.xml", STYLES)
        z.writestr("word/numbering.xml", numbering)
    return out.getvalue()


# ---- таблицы распознанного документа — книга .xlsx (лист на таблицу) и .csv (аудит 05:I4) ----

def _sheet(grid: list[list[tuple]]) -> str:
    return core.worksheet(grid)


def xlsx(grids: list[list[list[tuple]]], lang: Lang = "ru", *, index=None) -> bytes:
    """Книга без новых зависимостей: лист «Таблица N» на таблицу (`tables`), объединённые ячейки — `mergeCells`."""
    names = [word("Таблица {}", lang, n) for n in range(1, len(grids) + 1)]
    if index is not None:
        grids = [*grids, _table_index(names, index, lang)]
        names.append("Contents" if lang == "en" else "Оглавление")
    types, rels, book, book_rels = core.workbook_parts(names)
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("[Content_Types].xml", types)
        z.writestr("_rels/.rels", rels)
        z.writestr("xl/workbook.xml", book)
        z.writestr("xl/_rels/workbook.xml.rels", book_rels)
        for n, grid in enumerate(grids, 1):
            z.writestr(f"xl/worksheets/sheet{n}.xml", _sheet(grid))
    return out.getvalue()


def _csv(grid: list[list[tuple]]) -> bytes:
    """Таблица CSV (RFC 4180, CRLF), UTF-8 с BOM — Excel иначе читает кириллицу в кодировке системы;
    объединённые ячейки — текст в левой верхней, остальные места пустые (как txt)."""
    return core.grid_csv(grid)


def _table_index(names, index, lang):
    return core.table_index(names, list(index), lang == "en")


def tables_csv(grids: list[list[list[tuple]]], stem: str, *, index=None, lang: Lang = "ru") -> tuple[bytes, str]:
    """Таблицы CSV: одна — файл «<имя>.csv», несколько — ZIP «<имя>.csv.zip» с «<имя>-N.csv» (в CSV листов нет,
    а книга с листами — уже xlsx). Итог — (содержимое, имя файла)."""
    if len(grids) == 1:
        return _csv(grids[0]), f"{stem}.csv"
    out = io.BytesIO()
    names = [f"{stem}-{n}.csv" for n in range(1, len(grids) + 1)]
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        for name, grid in zip(names, grids):
            z.writestr(name, _csv(grid))
        if index is not None:
            z.writestr("index.csv", _csv(_table_index(names, index, lang)))
    return out.getvalue(), f"{stem}.csv.zip"
