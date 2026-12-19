"""Render model-authored Markdown into real, local reply attachments."""
import asyncio
import io
import re
import sqlite3

from docx import Document
from docx.opc.constants import RELATIONSHIP_TYPE
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Mm, Pt
from fastapi import HTTPException
from markdown_parser import parser
from markdown_it.tree import SyntaxTreeNode
from pydantic import BaseModel, ConfigDict, Field
from pypdf import PdfWriter
from typing import Literal
from urllib.parse import urlsplit

import chat_artifacts
import media
import state

MAX_MARKDOWN = 80_000
MAX_FILES = 4
MIMES = {"docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
         "pdf": "application/pdf"}
PARSER = parser(html=False).enable("table").enable("strikethrough")
INVALID_XML = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff\ufffe\uffff]")
INVALID_NAME = re.compile(r'[<>:"/\\|?*\x00-\x1f\x7f]')
PROTECTED = "В диалоге с защищённым источником создание файлов недоступно."
FORMAT_REQUIRED = "Word и PDF создаются, когда пользователь явно просит этот формат."
FORMAT_WORDS = {"docx": re.compile(r"(?<!\w)(?:docx?|word|ворд\w*)(?!\w)", re.I),
                "pdf": re.compile(r"(?<!\w)(?:pdf|пдф)(?!\w)", re.I)}
FORMAT_INTENT = re.compile(r"\b(?:сделай(?:те)?|создай(?:те)?|подготовь(?:те)?|сохрани(?:те)?|оформи(?:те)?|"
                           r"выгрузи(?:те)?|экспортируй(?:те)?|преобразуй(?:те)?|переведи(?:те)?|нужен|нужна|"
                           r"create|make|prepare|generate|save|export|convert|output)\b|\b(?:в формате|формат|format)\b", re.I)
FORMAT_DENIAL = re.compile(r"\b(?:без|without|не\s+(?:надо|нужен|нужна|делай|создавай|сохраняй))\b", re.I)


def _request_text(task):
    text = getattr(task, "user_text", "")
    if user_mid := getattr(task, "user_message_id", None):
        row = state.DB.execute("SELECT content FROM messages WHERE id = ? AND chat_id = ? AND role = 'user'",
                               (user_mid, task.chat_id)).fetchone()
        text = row[0] if row else ""
    return text


def requested_formats(task) -> set[str]:
    text = _request_text(task)
    found = set()
    for line in text.splitlines():
        candidate = line.strip(" `.!?")
        for kind, pattern in FORMAT_WORDS.items():
            match = pattern.search(candidate)
            if not match or FORMAT_DENIAL.search(candidate[:match.start()]):
                continue
            if (pattern.fullmatch(candidate) or FORMAT_INTENT.search(candidate)
                    or re.search(r"\b(?:в|as|to)\s+$", candidate[:match.start()], re.I)):
                found.add(kind)
    return found


_EXPLICIT_NAME = re.compile(
    r"\b(?:имя файла|назови файл|под именем|сохрани как|filename|save as|file named)\s*[:=]?\s*"
    r'(?:«([^«»\r\n]+)»|"([^"\r\n]+)"|`([^`\r\n]+)`|([\w-]+(?:\.[\w-]+)*\.(?:docx|pdf)))'
    r'(?=$|[\s,;!?)]|\.(?=\s|$))', re.I)


def _requested_names(text):
    names = {}
    for match in _EXPLICIT_NAME.finditer(text):
        if re.search(r"\b(?:не|not|never|don't)\s+$", text[:match.start()], re.I):
            continue
        name = next(v for v in match.groups() if v is not None)
        stem, sep, ext = name.rpartition(".")
        if (sep and ext.lower() in MIMES and stem.strip(" .") == stem and stem
                and len(stem) <= 120 and not INVALID_NAME.search(name) and not INVALID_XML.search(name)):
            names.setdefault(ext.lower(), set()).add(stem)
    return {ext: next(iter(stems)) for ext, stems in names.items() if len(stems) == 1}


class DocumentIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    filename: str = Field(min_length=1, max_length=120,
                          description="Точное имя файла, заданное пользователем, без расширения. Сохрани его при исправлении.")
    formats: list[Literal["docx", "pdf"]] = Field(min_length=1, max_length=2,
        description="Все форматы этого документа, запрошенные в текущем сообщении. Для Word и PDF вместе передай оба.")
    markdown: str = Field(min_length=1, max_length=MAX_MARKDOWN,
                          description="Полный текст документа с заголовками, списками, таблицами и ссылками.")


SPEC = {"type": "function", "function": {
    "name": "create_document",
    "description": ("Создать скачиваемое вложение ответа: настоящий DOCX (Word), PDF или оба файла. "
                    "Используй только для отчёта или документа, которому нужен Word или PDF. Для HTML, SVG, кода "
                    "и других файлов отдай полный файл в именованном блоке кода ответа. "
                    "Для актуальных фактов сначала используй веб-источники, если доступен Интернет. "
                    "Studio покажет вложения под ответом. Не кодируй файлы в base64."),
    "parameters": DocumentIn.model_json_schema(),
}}


def _link(paragraph, node, formatting):
    url = node.attrGet("href")
    try:
        target = urlsplit(url or "")
    except ValueError:
        target = None
    before = len(paragraph.runs)
    _inline(paragraph, node.children, formatting)
    if target is None or target.scheme not in ("http", "https") or not target.netloc or target.username is not None:
        return
    hyperlink = OxmlElement("w:hyperlink")
    hyperlink.set(qn("r:id"), paragraph.part.relate_to(url, RELATIONSHIP_TYPE.HYPERLINK, is_external=True))
    for run in paragraph.runs[before:]:
        run.underline = True
        hyperlink.append(run._r)
    paragraph._p.append(hyperlink)


INLINE_FORMAT = {"strong": "bold", "em": "italic", "s": "strike"}


def _inline(paragraph, children, formatting=()):
    for node in children:
        kind = node.type
        if kind in INLINE_FORMAT:
            _inline(paragraph, node.children, (*formatting, INLINE_FORMAT[kind]))
        elif kind == "link":
            _link(paragraph, node, formatting)
        else:
            value = ("\n" if kind == "hardbreak" else " " if kind == "softbreak" else node.content)
            run = paragraph.add_run(value)
            for name in formatting:
                setattr(run.font, name, True)
            if kind == "code_inline":
                run.font.name = "Courier New"


def _table(document, node):
    rows = [row for group in node.children for row in group.children]
    columns = len(rows[0].children)
    if columns > 20:
        raise ValueError("table width")
    table = document.add_table(rows=0, cols=columns)
    table.style = "Table Grid"
    for index, row in enumerate(rows):
        target = table.add_row()
        if index == 0:
            target._tr.get_or_add_trPr().append(OxmlElement("w:tblHeader"))
        for cell, source in zip(target.cells, row.children):
            _inline(cell.paragraphs[0], source.children[0].children, ("bold",) if index == 0 else ())


def _blocks(document, nodes, indent=0, quote=False):
    for node in nodes:
        kind = node.type
        if kind == "heading":
            _inline(document.add_heading(level=int(node.tag[1:])), node.children[0].children)
        elif kind == "paragraph":
            paragraph = document.add_paragraph(style="Quote" if quote else None)
            if indent:
                paragraph.paragraph_format.left_indent = Mm(indent)
            _inline(paragraph, node.children[0].children)
        elif kind in ("bullet_list", "ordered_list"):
            start = int(node.attrGet("start") or 1)
            for number, item in enumerate(node.children, start):
                if not item.children:
                    continue
                first, *rest = item.children
                if first.type == "paragraph":
                    label = f"{number}. " if kind == "ordered_list" else "• "
                    paragraph = document.add_paragraph(label)
                    paragraph.paragraph_format.left_indent = Mm(indent + 4)
                    _inline(paragraph, first.children[0].children)
                else:
                    rest = item.children
                _blocks(document, rest, indent + 8, quote)
        elif kind == "blockquote":
            _blocks(document, node.children, indent + 4, True)
        elif kind == "table":
            _table(document, node)
        elif kind in ("fence", "code_block"):
            run = document.add_paragraph().add_run(node.content.rstrip("\n"))
            run.font.name = "Courier New"
        elif kind == "hr":
            document.add_paragraph()


def _pdf_title(data: bytes, title: str) -> bytes:
    writer = PdfWriter(clone_from=io.BytesIO(data))
    writer.add_metadata({"/Title": title})
    target = io.BytesIO()
    writer.write(target)
    return target.getvalue()


def docx_bytes(markdown: str, title: str) -> bytes:
    document = Document()
    document.core_properties.title = title
    section = document.sections[0]
    section.page_width, section.page_height = Mm(210), Mm(297)
    section.left_margin = section.right_margin = Mm(20)
    section.top_margin = section.bottom_margin = Mm(20)
    normal = document.styles["Normal"]
    normal.font.name, normal.font.size = "Calibri", Pt(11)
    normal.paragraph_format.space_after = Pt(6)
    _blocks(document, SyntaxTreeNode(PARSER.parse(markdown)).children)
    target = io.BytesIO()
    document.save(target)
    return target.getvalue()


async def create(task, arguments: str) -> dict:
    from chat_exports import _safe_html, pdf_slot, render_pdf_async
    from chat_project_files import ready_attachment_count, store_attachments

    step = {"kind": "document"}
    try:
        body = DocumentIn.model_validate_json(arguments)
        markdown = INVALID_XML.sub("�", body.markdown).strip()
        if not markdown:
            raise ValueError("empty")
        if task.protected:
            return step | {"error": PROTECTED}
        if chat_artifacts.WEB_FILENAME.search(body.filename):
            return step | {"error": "Для HTML и SVG верни полный исходник в именованном блоке кода. Studio сохранит файл."}
        requested = requested_formats(task)
        formats = [kind for kind in dict.fromkeys(body.formats) if kind in requested]
        if not formats:
            return step | {"error": FORMAT_REQUIRED}
        name = INVALID_NAME.sub("_", INVALID_XML.sub("_", body.filename)).strip(" .")
        name = re.sub(r"\.(docx|pdf)$", "", name, flags=re.IGNORECASE).strip(" .") or "Документ"
        requested_names = _requested_names(_request_text(task))
        missing = requested.difference(formats)
        if missing:
            existing = state.DB.execute("SELECT name FROM attachments WHERE user_id=? AND message_id=? AND kind='document'",
                                        (task.user_id, task.message_id))
            missing.difference_update(r[0].rpartition(".")[2].lower() for r in existing)
        if ready_attachment_count(task.user_id, task.chat_id, task.message_id) + len(formats) > MAX_FILES:
            return step | {"error": "Достигнут предел файлов для одного ответа."}
        rendered = []
        for suffix in formats:
            stem = requested_names.get(suffix, name)
            if suffix == "pdf":
                async with pdf_slot(task.user_id):
                    pdf = await asyncio.to_thread(_safe_html, markdown)
                    data = await render_pdf_async(pdf)
                    data = await asyncio.to_thread(_pdf_title, data, stem)
            else:
                data = await asyncio.to_thread(docx_bytes, markdown, stem)
            rendered.append((f"{stem}.{suffix}", MIMES[suffix], data))
        names = await store_attachments(task.user_id, task.chat_id, task.message_id, rendered, limit=MAX_FILES)
    except HTTPException as error:
        message = error.detail.get("message") if isinstance(error.detail, dict) else None
        return step | {"error": message or "Studio не удалось подготовить документ."}
    except (ValueError, RecursionError):
        return step | {"error": "Нужны имя, формат docx и/или pdf и непустой текст Markdown. В таблице не более 20 столбцов."}
    except (OSError, sqlite3.Error, media.StorageError):
        return step | {"error": "Не удалось сохранить документ в хранилище Studio."}
    text = "Под ответом доступны вложения: " + ", ".join(names)
    if missing:
        text += ". Для завершения запроса подготовь ещё: " + ", ".join(sorted(missing))
    return step | {"documents": len(names), "text": text}
