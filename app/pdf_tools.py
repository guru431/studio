"""Операции с загруженным PDF без распознавания и записи в историю."""

import asyncio
import io
import re
from pathlib import PurePosixPath
from typing import Literal
from zipfile import ZipFile

from fastapi import APIRouter, HTTPException, Query, Request, Response
from pypdf import PdfReader, PdfWriter
from pypdf.generic import RectangleObject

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
    def write(self, data):
        if self.tell() + len(data) > OUTPUT_MAX:
            raise PdfToolError("Результат PDF превышает 60 МиБ. Обработайте меньше страниц.", 413)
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


def _spreads(reader: PdfReader, right_first: bool) -> PdfWriter:
    writer = PdfWriter()
    for source in reader.pages:
        if source.rotation:
            # Половины разделяют один поток рисования, поэтому поворачиваем его до копирования.
            upright = PdfWriter()
            source = upright.add_page(source)
            source.transfer_rotation_to_content()
        box = source.cropbox
        middle = (box.left + box.right) / 2
        areas = [(box.left, box.bottom, middle, box.top), (middle, box.bottom, box.right, box.top)]
        for area in reversed(areas) if right_first else areas:
            page = writer.add_page(source)
            for name in ("mediabox", "cropbox", "bleedbox", "trimbox", "artbox"):
                setattr(page, name, RectangleObject(area))
    return writer


def apply(operation: Operation, files: list[tuple[str, bytes]], pages: str, angle: int,
          right_first: bool) -> dict | tuple[bytes, str]:
    if operation == "merge" and len(files) < 2:
        raise PdfToolError("Для объединения выберите два или больше PDF")
    if operation != "merge" and len(files) != 1:
        raise PdfToolError("Выберите один PDF")
    readers = [_read(data) for _, data in files]
    count = sum(len(reader.pages) for reader in readers)
    if count > PAGES_MAX:
        raise PdfToolError(TOO_MANY)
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
        return _write(_spreads(reader, right_first)), f"{stem}-single-pages.pdf"
    if operation == "delete":
        removed = set(_page_indices(pages, count))
        keep = [index for index in range(count) if index not in removed]
        if not keep:
            raise PdfToolError("Оставьте хотя бы одну страницу PDF")
        return _write(_copy(reader, keep)), f"{stem}-edited.pdf"
    if operation == "rotate":
        writer = PdfWriter(clone_from=reader)
        selected = _page_indices(pages, count) if pages.strip() else range(count)
        for index in selected:
            writer.pages[index].rotate(angle)
        return _write(writer), f"{stem}-rotated.pdf"

    writer = PdfWriter(clone_from=reader)
    for page in writer.pages:
        page.compress_content_streams()
    writer.compress_identical_objects()
    packed = _write(writer)
    return min(data, packed, key=len), f"{stem}-compressed.pdf"


async def _process(operation: Operation, files: list[tuple[str, bytes]], pages: str, angle: int, right_first: bool):
    task = asyncio.create_task(asyncio.to_thread(apply, operation, files, pages, angle, right_first))
    try:
        return await asyncio.shield(task)
    except asyncio.CancelledError:
        # Вызов PDFium или pypdf продолжает работать в потоке после ухода клиента.
        await asyncio.gather(task, return_exceptions=True)
        raise


@router.post("/{operation}")
async def run(operation: Operation, request: Request, pages: str = Query("", max_length=400),
              angle: int = Query(90, ge=90, le=270, multiple_of=90), right_first: bool = False):
    try:
        files = await documents.read_uploads(request, PAGES_MAX if operation == "merge" else 1)
    except documents.DocumentError as err:
        raise HTTPException(err.status, {"code": "upload", "message": str(err)}) from None
    if WORK.locked():
        raise HTTPException(409, {"code": "busy", "message": "Подождите, пока завершится обработка PDF"})
    async with WORK:
        try:
            result = await _process(operation, files, pages, angle, right_first)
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
