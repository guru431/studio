"""Render model-authored Markdown into real, local reply attachments."""
import asyncio
import io
import sqlite3

from docx import Document
from docx.shared import Mm, Pt
from fastapi import HTTPException
from markdown_parser import parser
from markdown_it.tree import SyntaxTreeNode
from pydantic import BaseModel, ConfigDict, Field
from pypdf import PdfWriter
from typing import Literal

import chat_artifacts
import media
import state
from studio_native import core

MAX_MARKDOWN = 80_000
MAX_FILES = 4
MIMES = {"docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
         "pdf": "application/pdf"}
PARSER = parser(html=False).enable("table").enable("strikethrough")
PROTECTED = "В диалоге с защищённым источником создание файлов недоступно."
FORMAT_REQUIRED = "Word и PDF создаются, когда пользователь явно просит этот формат."


def _request_text(task):
    text = getattr(task, "user_text", "")
    if user_mid := getattr(task, "user_message_id", None):
        row = state.DB.execute("SELECT content FROM messages WHERE id = ? AND chat_id = ? AND role = 'user'",
                               (user_mid, task.chat_id)).fetchone()
        text = row[0] if row else ""
    return text


def requested_formats(task) -> set[str]:
    return core.document_formats(_request_text(task))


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
    core.reply_word_body(document, SyntaxTreeNode(PARSER.parse(markdown)).children)
    target = io.BytesIO()
    document.save(target)
    return target.getvalue()


async def create(task, arguments: str) -> dict:
    from chat_exports import _safe_html, pdf_slot, render_pdf_async
    from chat_project_files import ready_attachment_count, store_attachments

    step = {"kind": "document"}
    try:
        body = DocumentIn.model_validate_json(arguments)
        markdown = core.reply_markdown(body.markdown)
        if not markdown:
            raise ValueError("empty")
        if task.protected:
            return step | {"error": PROTECTED}
        if chat_artifacts.WEB_FILENAME.search(body.filename):
            return step | {"error": "Для HTML и SVG верни полный исходник в именованном блоке кода. Studio сохранит файл."}
        formats, missing = core.reply_documents(_request_text(task), body.filename, body.formats)
        if not formats:
            return step | {"error": FORMAT_REQUIRED}
        if missing:
            existing = state.DB.execute("SELECT name FROM attachments WHERE user_id=? AND message_id=? AND kind='document'",
                                        (task.user_id, task.message_id))
            missing = core.reply_remaining_formats(missing, existing)
        if ready_attachment_count(task.user_id, task.chat_id, task.message_id) + len(formats) > MAX_FILES:
            return step | {"error": "Достигнут предел файлов для одного ответа."}
        rendered = []
        for suffix, stem in formats:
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
    return core.reply_documents_step(names, missing)
