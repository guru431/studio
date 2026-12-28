"""Операции с загруженным PDF без распознавания и записи в историю."""

import asyncio
import io
from typing import Literal

from fastapi import APIRouter, HTTPException, Query, Request, Response
from pypdf import PdfReader, PdfWriter
from PIL import Image

import ocr_pdf

import auth
import documents
import media
import ocr_render
from studio_native import core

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


def _write(writer: PdfWriter) -> bytes:
    with _Output() as out:
        writer.write(out)
        return out.getvalue()


def _halves(reader, right_first, cuts):
    for i, source in enumerate(reader.pages):
        if i not in cuts:
            yield ocr_pdf.Page(index=i)
            continue
        data, size, boxes = core.pdf_upright(source, _write)
        with ocr_render.PDFIUM:
            pdf = ocr_render._open(data)
            try:
                layer = pdf[0].get_textpage()
                texts = core.pdf_crops(layer, boxes)
            finally:
                pdf.close()
        with Image.open(io.BytesIO(ocr_render.render_page(data, 0))) as bitmap:
            for image, text in core.pdf_halves(bitmap, texts, right_first):
                yield ocr_pdf.Page(image=image, size=size, lines=ocr_pdf.flow(text))


def _merge_input(data):
    if not data.startswith((b"\x89PNG", b"\xff\xd8")):
        return data
    with Image.open(io.BytesIO(data), formats=("PNG", "JPEG")) as img:
        return core.pdf_photo(img, _Output(), PdfToolError)


def _tables(reader, picks):
    import office_tools
    from table_analysis import number

    rows = core.pdf_table_rows(reader, picks, office_tools.MAX_CELLS, number, PdfToolError)
    return office_tools.spreadsheet(rows)


def _preview(operation, files, plan, right_first, angle):
    def thumbnail(ref, side=None):
        i, n = ref
        with Image.open(io.BytesIO(ocr_render.render_page(files[i][1], n))) as image:
            return core.pdf_thumbnail(image, side)

    return core.pdf_preview(operation, plan, right_first, angle, thumbnail)


def apply(operation: Operation, files: list[tuple[str, bytes]], pages: str, angle: int,
          right_first: bool, preview=False, dpi=300, details=False, quality="lossless", max_chars=0, single_png=False) -> dict | tuple[bytes, str]:
    files, readers, total, stem, plan = core.pdf_batch(
        operation, files, pages, (PAGES_MAX, OUTPUT_MAX), _merge_input, PdfToolError,
        (ocr_render.PASSWORD, documents.BROKEN, BAD_PAGES, TOO_MANY))
    if preview:
        return _preview(operation, files, plan, right_first, angle)
    picks = plan["picks"]
    output_name = plan["parts"][0][0]
    _, data = files[0]
    reader = readers[0]
    if operation == "info":
        return core.pdf_describe(reader, ocr_render.pdf_layer_pages(data), len(data), details)
    if operation == "tables":
        return _tables(reader, picks), output_name
    if operation == "text":
        layer = ocr_render.pdf_layer_pages(data)
        try:
            return core.layer_text(layer, picks, max_chars), output_name
        except ValueError as exc:
            raise PdfToolError(str(exc)) from None
    if operation == "split":
        return core.pdf_split_result(reader, plan["parts"], stem, _write, _Output)
    if operation == "png":
        return core.pdf_png_result(data, stem, picks, output_name, (dpi, single_png), ocr_render.render_page, _Output)
    if operation == "spread":
        with _Output() as output:
            data = ocr_pdf.build(data if len(picks) < total else None, _halves(reader, right_first, picks), output=output)
        if len(data) > OUTPUT_MAX:
            raise PdfToolError("Результат PDF превышает 60 МиБ. Обработайте меньше страниц.", 413)
        return data, output_name
    return core.pdf_edit(operation, readers, plan, angle, quality, data, _write), output_name


async def _process(operation: Operation, files: list[tuple[str, bytes]], *args):
    import document_worker
    call = (document_worker.run, "pdf", files, operation) if document_worker.enabled() else (apply, operation, files)
    task = asyncio.create_task(asyncio.to_thread(*call, *args))
    try:
        return await asyncio.shield(task)
    except asyncio.CancelledError:
        # Вызов PDFium или pypdf продолжает работать в потоке после ухода клиента.
        await asyncio.gather(task, return_exceptions=True)
        raise


@router.post("/{operation}")
async def run(operation: Operation, request: Request, pages: str = Query("", max_length=400),
              angle: int = Query(90, ge=90, le=270, multiple_of=90), right_first: bool = False, preview: bool = False,
              dpi: int = Query(300, ge=36, le=600), details: bool = False, quality: Quality = "lossless",
              max_chars: int = Query(0, ge=0, le=2_000_000), single_png: bool = False):
    try:
        files = await documents.read_uploads(request, PAGES_MAX if operation == "merge" else 1)
    except documents.DocumentError as err:
        raise HTTPException(err.status, {"code": "upload", "message": str(err)}) from None
    return await execute_pdf(operation, request, files, pages, angle, right_first, preview, dpi, details, quality,
                             max_chars, single_png)


async def execute_pdf(operation, request, files, pages, angle, right_first, preview, dpi, details, quality,
                      max_chars, single_png):
    if WORK.locked():
        raise HTTPException(409, {"code": "busy", "message": "Подождите, пока завершится обработка PDF"})
    async with WORK:
        try:
            result = await _process(operation, files, pages, angle, right_first, preview, dpi, details, quality, max_chars, single_png)
        except (PdfToolError, documents.DocumentError, ocr_render.ScanError) as err:
            raise HTTPException(err.status, {"code": "pdf", "message": str(err)}) from None
        except Exception:  # noqa: BLE001 — парсеры PDF могут выбрасывать разные исключения, включая текст файла
            raise HTTPException(422, {"code": "pdf", "message": documents.BROKEN}) from None
        auth.recheck(request)
    if isinstance(result, dict):
        return result
    data, name = result
    return Response(data, media_type=core.pdf_result_type(name),
                    headers={"Content-Disposition": media.disposition(name), "Cache-Control": "no-store"})
