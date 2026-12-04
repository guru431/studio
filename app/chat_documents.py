"""Render model-authored Markdown into real, local reply attachments."""
import asyncio
import io
import re
import sqlite3
import uuid

from docx import Document
from docx.opc.constants import RELATIONSHIP_TYPE
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Mm, Pt
from fastapi import HTTPException
from markdown_it import MarkdownIt
from markdown_it.tree import SyntaxTreeNode
from pydantic import BaseModel, ConfigDict, Field
from typing import Literal
from urllib.parse import urlsplit

import clock
import media
import operations
import state

MAX_MARKDOWN = 80_000
MAX_FILES = 4
MIMES = {"docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
         "pdf": "application/pdf"}
PARSER = MarkdownIt("commonmark", {"html": False}).enable("table").enable("strikethrough")
INVALID_XML = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff\ufffe\uffff]")
INVALID_NAME = re.compile(r'[<>:"/\\|?*\x00-\x1f\x7f]')
PROTECTED = "В диалоге с защищённым источником создание файлов недоступно."


class DocumentIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    filename: str = Field(min_length=1, max_length=120, description="Имя документа без расширения.")
    formats: list[Literal["docx", "pdf"]] = Field(min_length=1, max_length=2)
    markdown: str = Field(min_length=1, max_length=MAX_MARKDOWN,
                          description="Полный текст документа с заголовками, списками, таблицами и ссылками.")


SPEC = {"type": "function", "function": {
    "name": "create_document",
    "description": ("Создать скачиваемое вложение ответа: настоящий DOCX (Word), PDF или оба файла. "
                    "Если пользователь просит отчёт или документ файлом, передай сюда готовый текст Markdown. "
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


def _ready(task) -> int:
    operations.check(task.user_id)
    row = state.DB.execute(
        "SELECT c.protected_used, (SELECT count(*) FROM attachments WHERE message_id = m.id AND kind = 'document')"
        " FROM chats c JOIN messages m ON m.chat_id = c.id"
        " WHERE c.id = ? AND c.user_id = ? AND c.deleted IS NULL AND m.id = ? AND m.status = 'streaming'"
        " AND m.role = 'assistant'", (task.chat_id, task.user_id, task.message_id)).fetchone()
    if row is None:
        raise ValueError("turn ended")
    if row[0] or task.protected:
        raise HTTPException(409, {"message": PROTECTED})
    return row[1]


async def _store(task, rendered) -> list[str]:
    from chat_project_files import save_chat_results

    saved = []
    try:
        for name, mime, data in rendered:
            saved.append((name, await media.save_async(task.user_id, data, mime, name)))
        if _ready(task) + len(saved) > MAX_FILES:
            raise HTTPException(409, {"message": "Достигнут предел файлов для одного ответа."})
        state.DB.execute("BEGIN")
        try:
            save_chat_results(task.user_id, task.chat_id, saved)
            state.DB.executemany("INSERT INTO attachments(id,user_id,message_id,kind,name,media_id,chars,created)"
                                 " VALUES (?,?,?,'document',?,?,0,?)",
                                 [(uuid.uuid4().hex, task.user_id, task.message_id, name, media_id, clock.NOW())
                                  for name, media_id in saved])
            state.DB.execute("COMMIT")
        except BaseException:
            state.DB.execute("ROLLBACK")
            raise
    except BaseException:
        for _, media_id in saved:
            await media.delete_async(task.user_id, media_id)
        raise
    return [name for name, _ in saved]


async def create(task, arguments: str) -> dict:
    from chat_exports import _safe_html, pdf_slot, render_pdf_async

    step = {"kind": "document"}
    try:
        body = DocumentIn.model_validate_json(arguments)
        markdown = INVALID_XML.sub("�", body.markdown).strip()
        if not markdown:
            raise ValueError("empty")
        formats = list(dict.fromkeys(body.formats))
        name = INVALID_NAME.sub("_", INVALID_XML.sub("_", body.filename)).strip(" .")
        name = re.sub(r"\.(docx|pdf)$", "", name, flags=re.IGNORECASE).strip(" .") or "Документ"
        if _ready(task) + len(formats) > MAX_FILES:
            return step | {"error": "Достигнут предел файлов для одного ответа."}
        rendered = []
        for suffix in formats:
            if suffix == "pdf":
                async with pdf_slot(task.user_id):
                    pdf = await asyncio.to_thread(_safe_html, markdown)
                    data = await render_pdf_async(pdf)
            else:
                data = await asyncio.to_thread(docx_bytes, markdown, name)
            rendered.append((f"{name}.{suffix}", MIMES[suffix], data))
        names = await _store(task, rendered)
    except HTTPException as error:
        message = error.detail.get("message") if isinstance(error.detail, dict) else None
        return step | {"error": message or "Studio не удалось подготовить документ."}
    except (ValueError, RecursionError):
        return step | {"error": "Нужны имя, формат docx и/или pdf и непустой текст Markdown. В таблице не более 20 столбцов."}
    except (OSError, sqlite3.Error, media.StorageError):
        return step | {"error": "Не удалось сохранить документ в хранилище Studio."}
    return step | {"documents": len(names), "text": "Под ответом доступны вложения: " + ", ".join(names)}
