"""Render model-authored Markdown into real, local reply attachments."""
import asyncio
import sqlite3

from fastapi import HTTPException
from markdown_parser import parser
from pydantic import BaseModel, ConfigDict, Field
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
    return core.dialog_request_text(state.DB, task)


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
    return core.reply_document_pdf(data, title)


def docx_bytes(markdown: str, title: str) -> bytes:
    return core.reply_document_word(markdown, title, PARSER)


async def create(task, arguments: str) -> dict:
    from chat_exports import _safe_html, pdf_slot, render_pdf_async
    from chat_project_files import ready_attachment_count, store_attachments

    try:
        body = DocumentIn.model_validate_json(arguments)
        checks = _request_text, chat_artifacts.WEB_FILENAME, ready_attachment_count
        plan = core.dialog_document_plan(state.DB, task, body, MAX_FILES, checks, (PROTECTED, FORMAT_REQUIRED))
        if isinstance(plan, str):
            return {"kind": "document", "error": plan}
        markdown, formats, missing = plan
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
    except (HTTPException, ValueError, RecursionError, OSError, sqlite3.Error, media.StorageError) as error:
        return core.reply_document_failure(error, HTTPException)
    return core.reply_documents_step(names, missing)
