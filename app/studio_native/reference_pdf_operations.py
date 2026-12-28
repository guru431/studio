"""Проверка и обработка PDF в памяти."""
from io import BytesIO
from pathlib import PurePosixPath

from PIL import Image, ImageOps
from pypdf import PdfReader, PdfWriter

from .reference_binary import base64_text
from .reference_document_steps import pdf_merge
from .reference_pdf import pdf_info
from .reference_pdf_layers import pdf_rotation
from .reference_pdf_render import pdf_compress, pdf_details, spread_boxes, spread_crop
from .reference_scan_images import scan_png


def _pdf_readers(files, error, password, broken):
    readers = []
    for _, data in files:
        if b"%PDF-" not in data[:1024]:
            raise error("Выберите файл PDF", 415)
        reader = PdfReader(BytesIO(data))
        if reader.is_encrypted:
            raise error(password)
        if not len(reader.pages):
            raise error(broken)
        readers.append(reader)
    return readers, [len(r.pages) for r in readers], PurePosixPath(files[0][0]).stem.rstrip(". ") or "document"


def pdf_describe(reader, layer, size, details):
    result = pdf_info(layer, size)
    if details:
        box = reader.pages[0].cropbox
        result.update(pdf_details(float(box.width), float(box.height), reader.metadata))
    return result


def _pdf_selection(reader, indices):
    writer = PdfWriter()
    writer.append(reader, pages=indices)
    return writer


def pdf_edit(operation, readers, plan, angle, quality, original, write):
    if operation == "merge":
        writer = PdfWriter()
        pdf_merge(writer, readers)
        return write(writer)
    if operation == "delete":
        return write(_pdf_selection(readers[0], plan["picks"]))
    writer = PdfWriter(clone_from=readers[0])
    if operation == "rotate":
        pdf_rotation(writer, plan["rotated"], angle)
        return write(writer)
    pdf_compress(writer.pages, quality, Image.Resampling.LANCZOS)
    writer.compress_identical_objects()
    return min(original, write(writer), key=len)


def pdf_upright(source, write):
    writer = PdfWriter()
    page = writer.add_page(source)
    if page.rotation:
        page.transfer_rotation_to_content()
    data = write(writer)
    return data, *spread_boxes(tuple(map(float, page.cropbox)))


def pdf_thumbnail(image, right):
    if right is not None:
        image = image.crop(spread_crop(image.size, right))
    image.thumbnail((180, 180))
    return base64_text(scan_png(image))


def pdf_halves(image, texts, right_first):
    return [(scan_png(image.crop(spread_crop(image.size, right))), texts[int(right)])
            for right in (right_first, not right_first)]


def pdf_photo(img, out, error):
    if img.width * img.height > 20_000_000:
        raise error("Уменьшите картинку до 20 мегапикселей")
    image = ImageOps.exif_transpose(img).convert("RGBA")
    canvas = Image.new("RGB", image.size, "white")
    canvas.paste(image, mask=image.getchannel("A"))
    canvas.save(out, "PDF", resolution=150)
    return out.getvalue()
