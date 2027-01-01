"""Операции с загруженным PDF без распознавания и записи в историю."""

import asyncio
import io
from typing import Literal

from fastapi import APIRouter, HTTPException, Query, Request, Response
from pypdf import PdfReader, PdfWriter

import ocr_pdf

import auth
import documents
import media
import ocr_render
from async_file import file_io
from studio_native import core, execute

router = APIRouter(prefix="/api/ocr/pdf-tools")
Operation = Literal["info", "merge", "split", "rotate", "delete", "compress", "png", "spread", "text", "tables"]
Quality = Literal["lossless", "screen", "ebook", "printer", "prepress"]
PAGES_MAX = ocr_render.PAGES_MAX
OUTPUT_MAX = 3 * documents.DOC_MAX
WORK = asyncio.Lock()
BAD_PAGES = "Проверьте номера и диапазоны страниц PDF"
TOO_MANY = f"Не больше {PAGES_MAX} страниц PDF за раз"


class PdfToolError(ValueError):
    def __init__(self, message: str, status: int = 422):
        super().__init__(message)
        self.status = status


class _Output(io.BytesIO):
    @staticmethod
    def check_size(size):
        if size > OUTPUT_MAX:
            raise PdfToolError("Результат PDF превышает 60 МиБ. Обработайте меньше страниц.", 413)

    def write(self, data):
        self.check_size(self.tell() + len(data))
        return super().write(data)


_write = core.pdf_save_writer


def _merge_input(data):
    return core.pdf_merge_source(data, _Output, PdfToolError)


_tables = core.pdf_export_tables
_spread = core.pdf_spread_request


def apply(operation: Operation, files: list[tuple[str, bytes]], pages: str, angle: int,
          right_first: bool, preview=False, dpi=300, details=False, quality="lossless", max_chars=0, single_png=False) -> dict | tuple[bytes, str]:
    return core.pdf_dispatch(
        operation, files, pages, (PAGES_MAX, OUTPUT_MAX), (_merge_input, core.pdf_render_preview if preview else None),
        (angle, right_first, details, quality, max_chars, dpi, single_png), (_write, _Output, _tables, _spread),
        (ocr_render.pdf_layer_pages, ocr_render.render_page), PdfToolError,
        (ocr_render.PASSWORD, documents.BROKEN, BAD_PAGES, TOO_MANY))


async def _process(operation: Operation, files: list[tuple[str, bytes]], *args):
    return await execute(core.pdf_process_request(operation, files, args))


@router.post("/{operation}")
async def run(operation: Operation, request: Request, pages: str = Query("", max_length=400),
              angle: int = Query(90, ge=90, le=270, multiple_of=90), right_first: bool = False, preview: bool = False,
              dpi: int = Query(300, ge=36, le=600), details: bool = False, quality: Quality = "lossless",
              max_chars: int = Query(0, ge=0, le=2_000_000), single_png: bool = False):
    return await execute_pdf(operation, request, None, pages, angle, right_first, preview, dpi, details, quality,
                             max_chars, single_png)


async def execute_pdf(operation, request, files, pages, angle, right_first, preview, dpi, details, quality,
                      max_chars, single_png):
    args = pages, angle, right_first, preview, dpi, details, quality, max_chars, single_png
    return await execute(core.pdf_run_request(request, operation, files, args))
