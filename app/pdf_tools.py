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
from PIL import Image, ImageOps

import ocr_pdf

import auth
import documents
import media
import ocr_render

router = APIRouter(prefix="/api/ocr/pdf-tools")
Operation = Literal["info", "merge", "split", "rotate", "delete", "compress", "png", "spread", "text", "tables"]
Quality = Literal["lossless", "screen", "ebook", "printer", "prepress"]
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


def _halves(reader, right_first, cuts):
    # Crop the pixels and extract each half independently. A PDF crop box alone
    # retains the other half's text and embedded resources.
    for i, source in enumerate(reader.pages):
        if i not in cuts:
            yield ocr_pdf.Page(index=i)
            continue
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


def _merge_input(data):
    if not data.startswith((b"\x89PNG", b"\xff\xd8")):
        return data
    with Image.open(io.BytesIO(data), formats=("PNG", "JPEG")) as img:
        if img.width * img.height > 20_000_000:
            raise PdfToolError("Уменьшите картинку до 20 мегапикселей")
        image = ImageOps.exif_transpose(img).convert("RGBA")
        canvas = Image.new("RGB", image.size, "white")
        canvas.paste(image, mask=image.getchannel("A"))
        out = _Output()
        canvas.save(out, "PDF", resolution=150)
        return out.getvalue()


def _tables(reader, picks):
    import office_tools
    from table_analysis import number

    rows = []
    width = 0
    for i in picks:
        text = reader.pages[i].extract_text(extraction_mode="layout", layout_mode_space_vertically=False)
        for line in text.splitlines():
            parts = re.split(r"(?:\s{2,}|\t|\s*\|\s*)", line.strip().strip("|").strip())
            if len(parts) < 2:
                continue
            width = max(width, len(parts))
            if (width+1)*(len(rows)+2) > office_tools.MAX_CELLS:
                raise PdfToolError("Слишком большая таблица, выберите меньше страниц")
            row = [i+1]
            for part in parts:
                n = number(part) if re.fullmatch(r"[+-]?(?:0|[1-9]\d{0,13})(?:[,.]\d+)?", part) else None
                row.append(n if n is not None else part)
            rows.append(row)
    if not rows:
        raise PdfToolError("В текстовом слое нет строк с разделёнными столбцами")
    return office_tools.spreadsheet([["Страница", *range(1, width+1)], *rows])


def _preview(operation, files, readers, pages, right_first, rotated, angle, picks):
    counts = [len(reader.pages) for reader in readers]
    stem = PurePosixPath(files[0][0]).stem.rstrip(". ") or "document"
    selected = list(range(counts[0]))
    excluded = []
    kept = []
    if operation in ("spread", "png", "text", "tables"):
        if operation == "spread":
            kept = [i + 1 for i in selected if i not in picks]
        selected = picks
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
                  "compress": "compressed.pdf", "png": "png.zip", "text": "text.txt", "tables": "tables.xlsx"}.get(operation, "info")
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

    return {"excluded": [n + 1 for n in excluded], "right_first": right_first, "kept": kept,
            **({"rotated": [n + 1 for n in rotated], "angle": angle} if operation == "rotate" else {}), "parts": [
        {"name": name, "pages": [f"{i + 1} · {n + 1}" if operation == "merge" else str(n + 1) for i, n in refs],
         "images": [thumbnail(refs[0], side) for side in (right_first, not right_first)]
                   if operation == "spread" else [thumbnail(ref) for ref in dict.fromkeys((refs[0], refs[-1]))]} for name, refs in parts]}


def apply(operation: Operation, files: list[tuple[str, bytes]], pages: str, angle: int,
          right_first: bool, preview=False, dpi=300, details=False, quality="lossless", max_chars=0, single_png=False) -> dict | tuple[bytes, str]:
    if operation == "merge" and len(files) < 2:
        raise PdfToolError("Для объединения выберите два или больше PDF")
    if operation != "merge" and len(files) != 1:
        raise PdfToolError("Выберите один PDF")
    if operation == "merge":
        files = [(name, _merge_input(data)) for name, data in files]
        if sum(len(data) for _, data in files) > OUTPUT_MAX:
            raise PdfToolError("Слишком много данных для объединения", 413)
    readers = [_read(data) for _, data in files]
    count = sum(len(reader.pages) for reader in readers)
    if count > PAGES_MAX:
        raise PdfToolError(TOO_MANY)
    rotated = ()
    if operation == "rotate":
        rotated = _page_indices(pages, count) if pages.strip() else range(count)
    picks = list(range(count))
    if operation in ("png", "text", "tables", "spread") and pages.strip():
        picks = _page_indices(pages, count)
    if operation == "spread":
        def wide(page):
            w, h = page.cropbox.width, page.cropbox.height
            return (h > 1.15 * w) if page.rotation % 180 else (w > 1.15 * h)
        picks = sorted(i for i in picks if wide(readers[0].pages[i]))
        if not picks:
            raise PdfToolError("Среди выбранных страниц нет широких разворотов")
    if preview:
        return _preview(operation, files, readers, pages, right_first, rotated, angle, picks)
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
        result = _info(data)
        if details:
            box = reader.pages[0].cropbox
            result.update(width_mm=round(float(box.width) * 25.4 / 72, 1),
                          height_mm=round(float(box.height) * 25.4 / 72, 1),
                          metadata={k: v[:500] for k, v in (reader.metadata or {}).items() if isinstance(v, str)})
        return result
    if operation == "tables":
        return _tables(reader, picks), f"{stem}-tables.xlsx"
    if operation == "text":
        layer = ocr_render.pdf_layer_pages(data)
        text = "\n\n".join(layer[i][0] for i in picks)
        if not text.strip():
            raise PdfToolError("Нет текстового слоя. Распознайте страницы в «Сканах».")
        return text[:max_chars or None].encode("utf-8"), f"{stem}-text.txt"
    if operation == "split":
        return _split(reader, pages, stem)
    if operation == "png":
        if single_png and len(picks) == 1:
            return ocr_render.render_page(data, picks[0], dpi), f"{stem}-{picks[0]+1:02d}.png"
        with _Output() as out:
            with ZipFile(out, "w") as archive:
                for index in picks:
                    archive.writestr(f"{stem}-{index + 1:02d}.png", ocr_render.render_page(data, index, dpi))
            return out.getvalue(), f"{stem}-png.zip"
    if operation == "spread":
        with _Output() as output:
            data = ocr_pdf.build(data if len(picks) < count else None, _halves(reader, right_first, picks), output=output)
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
    seen = set()
    for page in writer.pages:
        page.compress_content_streams()
        if quality != "lossless":
            side, jpeg = {"screen": (1024, 55), "ebook": (1600, 72), "printer": (2400, 85),
                          "prepress": (3600, 93)}[quality]
            for picture in page.images:
                ref = picture.indirect_reference
                if not ref or ref.idnum in seen or "/SMask" in ref.get_object() or "/Mask" in ref.get_object():
                    continue
                seen.add(ref.idnum)
                if picture.image and picture.image.mode in ("RGB", "L") and len(picture.data) > 32768:
                    image = picture.image.copy()
                    image.thumbnail((side, side), Image.Resampling.LANCZOS)
                    picture.replace(image, quality=jpeg)
    writer.compress_identical_objects()
    packed = _write(writer)
    return min(data, packed, key=len), f"{stem}-compressed.pdf"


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
    types = {".zip": "application/zip", ".pdf": "application/pdf", ".txt": "text/plain", ".png": "image/png",
             ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"}
    return Response(data, media_type=types[PurePosixPath(name).suffix],
                    headers={"Content-Disposition": media.disposition(name), "Cache-Control": "no-store"})
