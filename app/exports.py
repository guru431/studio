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


# Слова Studio в выгрузке на языке `lang`; `values` — подстановки `{}` (пользовательское — как есть).
word = core.export_word


# Слова сервера или моста из базы (отказ, причина) на языке `lang` — так же, как их переводит страница.
server_word = core.export_server_word
stamp = core.transcript_stamp
txt = core.export_transcript_text


# Субтитры не длиннее SRT_MAX_SEC и SRT_MAX_CHARS. Реплика без правки текста — по своим сегментам
# распознавания (`raw`, поле `turn`), иначе — по своему тексту; имя — у первого субтитра реплики.
# Время не убывает, субтитры не перекрываются; без длительности (внешний сервис) — 1 с, но не дальше
# начала следующего.
srt = core.export_transcript_srt
docx = core.export_transcript_docx


# ---- распознавание (спека 2026-10-27-studio-ocr-design, 6.4): страница — {"n", "state", "text", "detail"} ----

SPAN_MAX = core.SPAN_MAX
Cell = tuple[str, int, int, bool]


_grid = core.table_grid


_texts = core.grid_texts


_loose = core.loose_table


md_plain = core.md_plain


# Markdown распознавания — блоки: `("h", уровень, текст)`, `("li", (номер, "." | ")") | None, уровень, текст)`,
# `("table", строки ячеек Cell)`, `("p", текст)` (ячейки строки таблицы вне целой `<table>` — через табуляцию).
# Таблицы — HTML (как пишет HunyuanOCR, с `colspan`/`rowspan`) и Markdown; подпись таблицы — абзацем над ней.
blocks = core.export_blocks
tables = core.scan_tables
table_catalog = core.table_catalog
pages_txt = core.export_scan_txt
pages_md = core.export_scan_md
pages_docx = core.export_scan_docx


# Перевод (спека 2026-10-28-studio-translator-design, 6.2): заголовок, затем текст — как pages_docx без
# страниц. Markdown распознавания (`markdown`) — блоками (заголовки, списки, таблицы); простой текст —
# абзац на строку как есть: `List<int>` и обратные кавычки остаются. `rtl` — перевод на язык письма справа
# налево (`translate_text.RTL`): абзацы и таблицы текста — справа налево.
text_docx = core.export_text_docx


# Двуязычный перевод (аудит 05:I5): заголовок и таблица в два столбца — кусок исходника и его перевод строкой,
# шапка (`heads`) повторяется на каждой странице; `rtl` — письмо справа налево у исходника и у перевода.
pairs_docx = core.export_pairs_docx


# ---- таблицы распознанного документа — книга .xlsx (лист на таблицу) и .csv (аудит 05:I4) ----

_sheet = core.worksheet


# Книга без новых зависимостей: лист «Таблица N» на таблицу (`tables`), объединённые ячейки — `mergeCells`.
xlsx = core.export_xlsx


# Таблицы CSV: одна — файл «<имя>.csv», несколько — ZIP «<имя>.csv.zip» с «<имя>-N.csv» (в CSV листов нет,
# а книга с листами — уже xlsx). Итог — (содержимое, имя файла).
tables_csv = core.export_tables_csv
