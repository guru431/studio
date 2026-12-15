"""Операции с загруженным PDF без распознавания и записи в историю."""

import asyncio
import base64
import io
import re
from pathlib import PurePosixPath
from typing import Literal
from zipfile import ZipFile

from fastapi import APIRouter, HTTPException, Query, Request, Response
from pypdf import PdfReader, PdfWriter
from PIL import Image

import ocr_pdf

import auth
import documents
import media
import ocr_render

router = APIRouter(prefix="/api/ocr/pdf-tools")
Operation = Literal["info", "merge", "split", "rotate", "delete", "compress", "png", "spread"]
PAGES_MAX = ocr_render.PAGES_MAX
OUTPUT_MAX = 3 * documents.DOC_MAX
WORK = asyncio.Lock()
RANGE = re.compile(r"([0-9]{1,3})(?:\s*[-–]\s*([0-9]{1,3}))?")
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


def _page_indices(spec: str, count: int) -> list[int]:
    selected: dict[int, None] = {}
    for item in spec.split(","):
        match = RANGE.fullmatch(item.strip())
        if match is None:
            raise PdfToolError(BAD_PAGES)
        first, last = (int(value) for value in (match[1], match[2] or match[1]))
        if not 1 <= first <= last <= count:
            raise PdfToolError(BAD_PAGES)
        selected.update(dict.fromkeys(range(first - 1, last)))
    return list(selected)


def _read(data: bytes) -> PdfReader:
    if b"%PDF-" not in data[:1024]:
        raise PdfToolError("Выберите файл PDF", 415)
    reader = PdfReader(io.BytesIO(data))
    if reader.is_encrypted:
        raise PdfToolError(ocr_render.PASSWORD)
    if not len(reader.pages):
        raise PdfToolError(documents.BROKEN)
    return reader


def _write(writer: PdfWriter) -> bytes:
    with _Output() as out:
        writer.write(out)
        return out.getvalue()


def _copy(reader: PdfReader, pages: list[int] | None = None) -> PdfWriter:
    writer = PdfWriter()
    writer.append(reader, pages=pages)
    return writer


def _info(data: bytes) -> dict:
    pages = ocr_render.pdf_layer_pages(data)
    scan = sum(is_scan for _, is_scan in pages)
    text = sum(bool(text) and not is_scan for text, is_scan in pages)
    return {"pages": len(pages), "size": len(data), "text_pages": text,
            "scan_pages": scan, "other_pages": len(pages) - text - scan}


def _split(reader: PdfReader, spec: str, stem: str) -> tuple[bytes, str]:
    count = len(reader.pages)
    groups = ([_page_indices(group, count) for group in spec.split(";")] if spec.strip()
              else [[page] for page in range(count)])
    if sum(map(len, groups)) > PAGES_MAX:
        raise PdfToolError(TOO_MANY)
    if len(groups) == 1:
        return _write(_copy(reader, groups[0])), f"{stem}-pages.pdf"
    with _Output() as out:
        with ZipFile(out, "w") as archive:
            for i, pages in enumerate(groups, 1):
                archive.writestr(f"{stem}-{i:02d}.pdf", _write(_copy(reader, pages)))
        return out.getvalue(), f"{stem}-parts.zip"


def _halves(reader, right_first):
    # Crop the pixels and extract each half independently. A PDF crop box alone
    # retains the other half's text and embedded resources.
    for source in reader.pages:
        upright = PdfWriter()
        page = upright.add_page(source)
        if page.rotation:
            page.transfer_rotation_to_content()
        data = _write(upright)
        x0, y0, x1, y1 = map(float, page.cropbox)
        middle = (x0 + x1) / 2
        with ocr_render.PDFIUM:
            pdf = ocr_render._open(data)
            try:
                layer = pdf[0].get_textpage()
                texts = [layer.get_text_bounded(left, y0, right, y1)
                         for left, right in ((x0, middle), (middle, x1))]
            finally:
                pdf.close()
        with Image.open(io.BytesIO(ocr_render.render_page(data, 0))) as bitmap:
            split = bitmap.width // 2
            for index in ((1, 0) if right_first else (0, 1)):
                part = bitmap.crop((split if index else 0, 0, bitmap.width if index else split, bitmap.height))
                yield ocr_pdf.Page(image=ocr_render._png(part), size=(middle - x0, y1 - y0),
                                   lines=ocr_pdf.flow(texts[index]))


def _preview(operation, files, readers, pages, right_first, rotated, angle):
    counts = [len(reader.pages) for reader in readers]
    stem = PurePosixPath(files[0][0]).stem.rstrip(". ") or "document"
    selected = list(range(counts[0]))
    excluded = []
    if operation == "merge":
        parts = [("merged.pdf", [(i, n) for i, count in enumerate(counts) for n in range(count)])]
    elif operation == "split":
        groups = [_page_indices(s, counts[0]) for s in pages.split(";")] if pages.strip() else [[i] for i in selected]
        parts = [(f"{stem}-{i:02d}.pdf" if len(groups) > 1 else f"{stem}-pages.pdf",
                  [(0, n) for n in group]) for i, group in enumerate(groups, 1)]
    else:
        if operation == "delete":
            excluded = _page_indices(pages, counts[0])
            selected = [n for n in selected if n not in excluded]
            if not selected:
                raise PdfToolError("Оставьте хотя бы одну страницу PDF")
        suffix = {"delete": "edited.pdf", "spread": "single-pages.pdf", "rotate": "rotated.pdf",
                  "compress": "compressed.pdf", "png": "png.zip"}.get(operation, "info")
        parts = [(f"{stem}-{suffix}", [(0, n) for n in selected])]
    if sum(len(refs) for _, refs in parts) > PAGES_MAX:
        raise PdfToolError(TOO_MANY)
    def thumbnail(ref, side=None):
        i, n = ref
        with Image.open(io.BytesIO(ocr_render.render_page(files[i][1], n))) as image:
            if side is not None:
                mid = image.width // 2
                image = image.crop((mid if side else 0, 0, image.width if side else mid, image.height))
            image.thumbnail((180, 180))
            return base64.b64encode(ocr_render._png(image)).decode("ascii")

    return {"excluded": [n + 1 for n in excluded], "right_first": right_first,
            **({"rotated": [n + 1 for n in rotated], "angle": angle} if operation == "rotate" else {}), "parts": [
        {"name": name, "pages": [f"{i + 1} · {n + 1}" if operation == "merge" else str(n + 1) for i, n in refs],
         "images": [thumbnail(refs[0], side) for side in (right_first, not right_first)]
                   if operation == "spread" else [thumbnail(ref) for ref in dict.fromkeys((refs[0], refs[-1]))]} for name, refs in parts]}


def apply(operation: Operation, files: list[tuple[str, bytes]], pages: str, angle: int,
          right_first: bool, preview=False) -> dict | tuple[bytes, str]:
    if operation == "merge" and len(files) < 2:
        raise PdfToolError("Для объединения выберите два или больше PDF")
    if operation != "merge" and len(files) != 1:
        raise PdfToolError("Выберите один PDF")
    readers = [_read(data) for _, data in files]
    count = sum(len(reader.pages) for reader in readers)
    if count > PAGES_MAX:
        raise PdfToolError(TOO_MANY)
    rotated = ()
    if operation == "rotate":
        rotated = _page_indices(pages, count) if pages.strip() else range(count)
    if preview:
        return _preview(operation, files, readers, pages, right_first, rotated, angle)
    if operation == "merge":
        writer = PdfWriter()
        for index, reader in enumerate(readers, 1):
            if reader.get_fields():
                reader.add_form_topname(f"document{index}")
            writer.append(reader)
        return _write(writer), "merged.pdf"

    name, data = files[0]
    stem = PurePosixPath(name).stem.rstrip(". ") or "document"
    reader = readers[0]
    if operation == "info":
        return _info(data)
    if operation == "split":
        return _split(reader, pages, stem)
    if operation == "png":
        with _Output() as out:
            with ZipFile(out, "w") as archive:
                for index in range(count):
                    archive.writestr(f"{stem}-{index + 1:02d}.png", ocr_render.render_page(data, index))
            return out.getvalue(), f"{stem}-png.zip"
    if operation == "spread":
        with _Output() as output:
            data = ocr_pdf.build(None, _halves(reader, right_first), output=output)
        if len(data) > OUTPUT_MAX:
            raise PdfToolError("Результат PDF превышает 60 МиБ. Обработайте меньше страниц.", 413)
        return data, f"{stem}-single-pages.pdf"
    if operation == "delete":
        removed = set(_page_indices(pages, count))
        keep = [index for index in range(count) if index not in removed]
        if not keep:
            raise PdfToolError("Оставьте хотя бы одну страницу PDF")
        return _write(_copy(reader, keep)), f"{stem}-edited.pdf"
    if operation == "rotate":
        writer = PdfWriter(clone_from=reader)
        for index in rotated:
            writer.pages[index].rotate(angle)
        return _write(writer), f"{stem}-rotated.pdf"

    writer = PdfWriter(clone_from=reader)
    for page in writer.pages:
        page.compress_content_streams()
    writer.compress_identical_objects()
    packed = _write(writer)
    return min(data, packed, key=len), f"{stem}-compressed.pdf"


async def _process(operation: Operation, files: list[tuple[str, bytes]], pages: str, angle: int, right_first: bool, preview=False):
    import document_worker
    args = (pages, angle, right_first, preview)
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
              angle: int = Query(90, ge=90, le=270, multiple_of=90), right_first: bool = False, preview: bool = False):
    try:
        files = await documents.read_uploads(request, PAGES_MAX if operation == "merge" else 1)
    except documents.DocumentError as err:
        raise HTTPException(err.status, {"code": "upload", "message": str(err)}) from None
    if WORK.locked():
        raise HTTPException(409, {"code": "busy", "message": "Подождите, пока завершится обработка PDF"})
    async with WORK:
        try:
            result = await _process(operation, files, pages, angle, right_first, preview)
        except (PdfToolError, documents.DocumentError, ocr_render.ScanError) as err:
            raise HTTPException(err.status, {"code": "pdf", "message": str(err)}) from None
        except Exception:  # noqa: BLE001 — парсеры PDF могут выбрасывать разные исключения, включая текст файла
            raise HTTPException(422, {"code": "pdf", "message": documents.BROKEN}) from None
        auth.recheck(request)
    if isinstance(result, dict):
        return result
    data, name = result
    return Response(data, media_type="application/zip" if name.endswith(".zip") else "application/pdf",
                    headers={"Content-Disposition": media.disposition(name), "Cache-Control": "no-store"})
