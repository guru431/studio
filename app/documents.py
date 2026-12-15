"""Документы чата: файл с устройства (multipart, одно поле `file`) и его текст (спека, раздел 7.7).

- PDF — текстовый слой pypdf (страницы через пустую строку); без слоя — отказ «это скан».
- DOCX — `word/document.xml` из zip: абзацы `w:p`, текст `w:t`.
- TXT, MD, прочие текстовые файлы и код (`SUFFIXES` после DOCX) — UTF-16 со знаком порядка байтов или по доле нулевых байтов (`_utf16`; не декодируется — отказ),
  иначе UTF-8 (BOM снимается), иначе cp1251.
- Имя и текст (и текст слоя каждой страницы PDF) — в NFC (`nfc`): иначе поиск не находит их по составным буквам.
- Отказы — DocumentError со словами для человека; текст, имя файла и байты в журнал не идут:
  журнал pypdf (он пишет начало битого файла) приглушён.
"""
import asyncio
import codecs
import io
import logging
import re
import unicodedata
import zipfile
from email import policy
from email.parser import BytesParser
from pathlib import PurePosixPath
from xml.etree import ElementTree

from pypdf import PdfReader

import auth

DOC_MAX = 20 * 1024 * 1024
TEXT_MAX_CHARS = 2_000_000
SUFFIXES = (".pdf", ".docx", ".xlsx", ".pptx", ".epub", ".fb2", ".eml", ".msg", ".srt", ".txt", ".md", ".csv", ".tsv", ".json", ".jsonl", ".xml", ".yaml", ".yml", ".toml",
            ".ini", ".log", ".py", ".js", ".ts", ".html", ".css", ".sql", ".sh", ".ps1")
#: язык блока кода, в который chat._content оборачивает текст документа с таким расширением; прочие — как есть
LANG = {".json": "json", ".jsonl": "json", ".xml": "xml", ".yaml": "yaml", ".yml": "yaml", ".toml": "toml",
        ".ini": "ini", ".py": "python", ".js": "javascript", ".ts": "typescript", ".html": "html", ".css": "css",
        ".sql": "sql", ".sh": "bash", ".ps1": "powershell"}
BODY_MAX = DOC_MAX + 128 * 1024
NAME_MAX = 200
# распакованный document.xml: дальше — zip-бомба, а не документ; ElementTree берёт памяти примерно
# вдесятеро, две загрузки по 64 МиБ подошли бы к MemoryMax=2G службы
XML_MAX = 16 * 1024 * 1024
W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"

UNSUPPORTED = "поддерживаются PDF, DOCX, XLSX, PPTX, EPUB, FB2, EML, MSG, текстовые файлы и код, фото PNG, JPEG, WebP"
SCAN = "в PDF нет текстового слоя — это скан"
BROKEN = "документ повреждён"
TOO_LONG = "текст длиннее 2 млн знаков"
UNREADABLE_TEXT = "текст файла не читается — сохраните его в кодировке UTF-8"
UTF16_ZEROS = 0.3               # доля нулевых байтов в одной из позиций пары — признак UTF-16 без BOM

logging.getLogger("pypdf").setLevel(logging.CRITICAL + 1)


class DocumentError(ValueError):
    def __init__(self, message: str, status: int = 422):
        super().__init__(message)
        self.status = status


def nfc(text: str) -> str:
    """Текст в NFC. Имя и текст документа идут в поиск (триггеры search_*), а FTS5 с remove_diacritics сводит
    разложенное «й» («и» + U+0306: имена из архивов macOS, слой PDF) к «и», составное «й» запроса — нет: «Чайковский»
    в NFD не находился бы по «Чайковский». NFC — каноническая эквивалентность, видимый текст тот же."""
    return unicodedata.normalize("NFC", text)


# ---- загрузка ----------------------------------------------------------------

def clean_name(filename: str) -> str:
    """Имя без каталогов и управляющих знаков, в NFC (`nfc`), не длиннее NAME_MAX."""
    name = PurePosixPath(nfc(filename).replace("\\", "/")).name
    name = re.sub(r"[\x00-\x1f\x7f]", "", name).strip()
    return name[:NAME_MAX] or "file"


#: расширение имени файла — латиница и цифры, хоть одна буква: «.m4a», «.pdf», но не «.03» даты
_EXT = re.compile(r"\.(?=[0-9a-z]*[a-z])[0-9a-z]{1,8}", re.I)


def rename(raw: str, old: str, limit: int) -> str:
    """Новое имя записи раздела (расшифровка, скан) по вводу человека: одной строкой (управляющие знаки и
    разделители строк — пробелом, пробелы схлопнуты), в NFC (`nfc`: имя идёт в поиск). Расширение прежнего имени
    сохраняется — по нему выгрузки и вложение чата берут основу имени. Пусто или длиннее limit — ValueError."""
    name = " ".join(re.sub(r"[\x00-\x1f\x7f-\x9f  ]", " ", nfc(raw)).split())
    ext = "." + old.rsplit(".", 1)[1] if "." in old else ""
    ext = ext if _EXT.fullmatch(ext) else ""
    if ext and name.lower().endswith(ext.lower()):
        name = name[:-len(ext)].rstrip()
    if not name or len(name) + len(ext) > limit:
        raise ValueError(f"имя — от 1 до {limit - len(ext)} знаков")
    return name + ext


def _parts(raw: bytes, content_type: str, max_files: int) -> list[tuple[str, bytes]]:
    """Части `file` по порядку: от 1 до max_files, каждая непустая, вместе — не больше DOC_MAX."""
    wrong = "нужен ровно один файл в поле file" if max_files == 1 else "нужны файлы в поле file"
    if not content_type.lower().startswith("multipart/form-data;"):
        raise DocumentError("ожидается multipart/form-data с файлом в поле file", 400)
    try:
        message = BytesParser(policy=policy.default).parsebytes(
            b"Content-Type: " + content_type.encode("ascii") + b"\r\nMIME-Version: 1.0\r\n\r\n" + raw)
    except UnicodeError:
        raise DocumentError("некорректный Content-Type", 400) from None
    if not message.is_multipart() or message.defects:
        raise DocumentError("некорректный multipart", 400)
    parts = list(message.iter_parts())
    if not parts or (max_files == 1 and len(parts) != 1):
        raise DocumentError(wrong, 400)
    if len(parts) > max_files:
        raise DocumentError(f"больше {max_files} файлов за раз", 422)
    out = []
    for part in parts:
        filename = part.get_filename()
        data = part.get_payload(decode=True)
        if (part.defects or part.get_param("name", header="content-disposition") != "file"
                or not filename or not isinstance(data, bytes)):
            raise DocumentError(wrong, 400)
        if not data or len(data) > DOC_MAX:
            raise DocumentError(f"файл должен быть непустым и не больше {DOC_MAX >> 20} МиБ", 413)
        out.append((clean_name(filename), data))
    if sum(len(data) for _, data in out) > DOC_MAX:
        raise DocumentError(f"файлы вместе больше {DOC_MAX >> 20} МиБ", 413)
    return out


def _parse(raw: bytes, content_type: str) -> tuple[str, bytes]:
    return _parts(raw, content_type, 1)[0]


async def _body(request) -> bytes:
    """Тело потоком до BODY_MAX."""
    raw = bytearray()
    async for chunk in request.stream():
        raw.extend(chunk)
        if len(raw) > BODY_MAX:
            raise DocumentError(f"файл больше {DOC_MAX >> 20} МиБ", 413)
    auth.recheck(request)
    return bytes(raw)


async def read_upload(request) -> tuple[str, bytes]:
    """(имя файла, байты) единственного поля `file`; тело читается потоком до BODY_MAX."""
    return await asyncio.to_thread(_parse, await _body(request), request.headers.get("content-type", ""))


async def read_uploads(request, max_files: int) -> list[tuple[str, bytes]]:
    """(имя, байты) всех частей `file` по порядку: от 1 до max_files, вместе не больше DOC_MAX, тело —
    до BODY_MAX; отказы — DocumentError."""
    return await asyncio.to_thread(_parts, await _body(request), request.headers.get("content-type", ""), max_files)


# ---- текст -------------------------------------------------------------------

def pdf_page_texts(data: bytes) -> list[str]:
    """Текст слоя pypdf каждой страницы (пустой — "") до предела TEXT_MAX_CHARS на все страницы:
    гигабайты текста по многим страницам в память не идут."""
    return pdf_pages(data, lambda page, text: text)


def pdf_pages(data: bytes, probe) -> list:
    """`probe(страница pypdf, её текст)` каждой страницы по порядку — с пределом и отказами pdf_page_texts."""
    pages, chars = [], 0
    try:
        for page in PdfReader(io.BytesIO(data)).pages:
            text = nfc(page.extract_text() or "").strip()
            pages.append(probe(page, text))
            chars += len(text)
            if chars > TEXT_MAX_CHARS:
                break
    except Exception:                                 # noqa: BLE001 — pypdf падает на битом файле по-разному
        raise DocumentError(BROKEN) from None
    if chars > TEXT_MAX_CHARS:
        raise DocumentError(TOO_LONG)
    return pages


def _pdf(data: bytes) -> str:
    text = "\n\n".join(page for page in pdf_page_texts(data) if page)
    if not text:
        raise DocumentError(SCAN)
    return text


def zip_read_limited(archive, member, limit):
    info = archive.getinfo(member) if isinstance(member, str) else member
    if info.file_size > limit or info.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
        raise DocumentError(BROKEN)
    result = io.BytesIO()
    with archive.open(info) as source:
        while chunk := source.read(min(65536, limit - result.tell() + 1)):
            if result.tell() + len(chunk) > limit:
                raise DocumentError(BROKEN)
            result.write(chunk)
    if result.tell() != info.file_size:
        raise DocumentError(BROKEN)
    return result.getvalue()


def _docx(data: bytes) -> str:
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            info = z.getinfo("word/document.xml")
            if info.file_size > XML_MAX:
                raise DocumentError(BROKEN)
            root = ElementTree.fromstring(zip_read_limited(z, info, XML_MAX))
    except (zipfile.BadZipFile, KeyError, ElementTree.ParseError, OSError, ValueError, EOFError) as e:
        if isinstance(e, DocumentError):
            raise
        raise DocumentError(BROKEN) from None
    paragraphs = ("".join(t.text or "" for t in p.iter(f"{W}t")) for p in root.iter(f"{W}p"))
    return "\n".join(paragraphs)


def _utf16(data: bytes) -> "str | None":
    """UTF-16 «Юникода» Блокнота: со знаком порядка байтов — по нему; без знака — если старших байтов пар
    латиницы и кириллицы (00 и 04) в чётных или нечётных позициях больше доли UTF16_ZEROS (в UTF-8 и cp1251 их
    нет). Не похоже — None; похоже, но не декодируется или с нулями внутри — отказ UNREADABLE_TEXT."""
    if data[:2] in (codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE):
        codec = "utf-16"
    else:
        pairs = len(data) // 2 or 1
        high, low = (sum(data[start::2].count(b) for b in (0, 4)) / pairs for start in (1, 0))
        if max(high, low) < UTF16_ZEROS:
            return None
        codec = "utf-16-le" if high >= low else "utf-16-be"
    try:
        text = data.decode(codec)
    except UnicodeDecodeError:
        raise DocumentError(UNREADABLE_TEXT) from None
    if "\x00" in text:
        raise DocumentError(UNREADABLE_TEXT)
    return text


def _plain(data: bytes) -> str:
    """UTF-16 (`_utf16`), иначе UTF-8 (BOM снимается), иначе cp1251."""
    text = _utf16(data)
    if text is not None:
        return text
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError:
        return data.decode("cp1251", errors="replace")


def extract(name: str, data: bytes) -> str:
    """Текст документа по расширению имени, в NFC; отказ — DocumentError."""
    suffix = PurePosixPath(name.lower()).suffix
    if suffix not in SUFFIXES:
        raise DocumentError(UNSUPPORTED)
    if suffix in (".pdf", ".docx", ".xlsx", ".pptx", ".epub", ".fb2", ".eml", ".msg"):
        import document_worker
        if document_worker.enabled():
            return document_worker.run("text", [(name, data)])
    if suffix in (".xlsx", ".pptx", ".epub", ".fb2", ".eml", ".msg"):
        import office_tools
        try:
            text = nfc(office_tools.extract(suffix, data))
        except DocumentError:
            raise
        except Exception:
            raise DocumentError(BROKEN) from None
    else:
        text = _pdf(data) if suffix == ".pdf" else nfc(_docx(data) if suffix == ".docx" else _plain(data))
    if len(text) > TEXT_MAX_CHARS:
        raise DocumentError(TOO_LONG)
    return text
