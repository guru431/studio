"""Выгрузки расшифровки (спека 2026-10-20-studio-sections-voice-design, 6.3): txt — реплики с
именами и временем, srt — субтитры не длиннее SRT_MAX_SEC и SRT_MAX_CHARS (спека
2026-10-21-studio-transcript-edit-chat-design, раздел 7), docx — то же в Word.

Для DOCX ядро составляет XML текста, нумерации, стилей и связей и собирает пакет ZIP.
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
from typing import Literal

import i18n_words
from studio_native import core

SRT_MAX_SEC = 7
SRT_MAX_CHARS = 84               # две строки по 42
DOCX_MIME = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
TYPES = {"txt": "text/plain; charset=utf-8", "srt": "application/x-subrip; charset=utf-8", "docx": DOCX_MIME,
         "md": "text/markdown; charset=utf-8", "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
         "csv": "text/csv; charset=utf-8", "zip": "application/zip"}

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
    return core.transcript_docx(segments, title, lang, ENGLISH, server_word)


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
    return core.scan_tables(pages)


def table_catalog(pages: list[dict]) -> list[tuple[list, int, str]]:
    return core.table_catalog(pages)


def pages_txt(pages: list[dict], lang: Lang = "ru") -> str:
    return core.scan_pages_text(pages, lang, ENGLISH, server_word, False)


def pages_md(pages: list[dict], lang: Lang = "ru") -> str:
    return core.scan_pages_text(pages, lang, ENGLISH, server_word, True)


def pages_docx(pages: list[dict], title: str, lang: Lang = "ru") -> bytes:
    return core.scan_docx(pages, title, lang, ENGLISH, server_word)


def text_docx(text: str, title: str, markdown: bool = True, rtl: bool = False) -> bytes:
    """Перевод (спека 2026-10-28-studio-translator-design, 6.2): заголовок, затем текст — как pages_docx без
    страниц. Markdown распознавания (`markdown`) — блоками (заголовки, списки, таблицы); простой текст —
    абзац на строку как есть: `List<int>` и обратные кавычки остаются. `rtl` — перевод на язык письма справа
    налево (`translate_text.RTL`): абзацы и таблицы текста — справа налево."""
    return core.text_docx(text, title, markdown, rtl)


def pairs_docx(pairs: list[tuple[str, str]], title: str, heads: tuple[str, str], markdown: bool = True,
               rtl: tuple[bool, bool] = (False, False)) -> bytes:
    """Двуязычный перевод (аудит 05:I5): заголовок и таблица в два столбца — кусок исходника и его перевод строкой,
    шапка (`heads`) повторяется на каждой странице; `rtl` — письмо справа налево у исходника и у перевода."""
    return core.pairs_docx(pairs, title, heads, markdown, rtl)


# ---- таблицы распознанного документа — книга .xlsx (лист на таблицу) и .csv (аудит 05:I4) ----

def _sheet(grid: list[list[tuple]]) -> str:
    return core.worksheet(grid)


def xlsx(grids: list[list[list[tuple]]], lang: Lang = "ru", *, index=None) -> bytes:
    """Книга без новых зависимостей: лист «Таблица N» на таблицу (`tables`), объединённые ячейки — `mergeCells`."""
    return core.scan_workbook(grids, word("Таблица {}", lang, "{}"), index, lang == "en")


def tables_csv(grids: list[list[list[tuple]]], stem: str, *, index=None, lang: Lang = "ru") -> tuple[bytes, str]:
    """Таблицы CSV: одна — файл «<имя>.csv», несколько — ZIP «<имя>.csv.zip» с «<имя>-N.csv» (в CSV листов нет,
    а книга с листами — уже xlsx). Итог — (содержимое, имя файла)."""
    return core.scan_csv(grids, stem, index, lang == "en")
