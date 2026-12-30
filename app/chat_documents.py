"""Render model-authored Markdown into real, local reply attachments."""
from markdown_parser import parser
from pydantic import BaseModel, ConfigDict, Field
from typing import Literal

import state
from studio_native import core, execute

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


_pdf_title = core.reply_document_pdf


def docx_bytes(markdown: str, title: str) -> bytes:
    return core.reply_document_word(markdown, title, PARSER)


async def create(task, arguments: str) -> dict:
    return await execute(core.chat_create_document(task, arguments))
