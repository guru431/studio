"""Входные данные и выбор страниц инструментов PDF."""
from io import BytesIO
from pathlib import PurePosixPath
from zipfile import ZipFile

from pypdf import PdfReader, PdfWriter

from .reference_document_steps import pdf_inputs, pdf_png_names
from .reference_pages import pdf_tables
from .reference_pdf import pdf_plan
from .reference_pdf_layers import pdf_archive, pdf_combine, pdf_overlay
from .reference_pdf_operations import _pdf_readers, _pdf_selection


def pdf_batch(operation, files, pages, limits, convert, error, messages):
    if issue := pdf_inputs(operation, len(files)):
        raise error(issue)
    if operation == "merge":
        files = pdf_combine(files, convert, limits[1])
        if files is None:
            raise error("Слишком много данных для объединения", 413)
    password, broken, invalid, many = messages
    readers, counts, stem = _pdf_readers(files, error, password, broken)

    def dimensions(index):
        page = readers[0].pages[index]
        return page.cropbox.width, page.cropbox.height, page.rotation

    try:
        plan = pdf_plan(operation, counts, pages, stem, limits[0], dimensions)
    except ValueError as exc:
        raise error({"pages": invalid, "many": many}.get(str(exc), str(exc))) from None
    return files, readers, counts[0], stem, plan


def pdf_split_result(reader, parts, stem, write, output):
    def render(indices):
        return write(_pdf_selection(reader, indices))

    if len(parts) == 1:
        return render([n for _, n in parts[0][1]]), parts[0][0]
    with output() as out:
        with ZipFile(out, "w") as archive:
            pdf_archive(archive, parts, render, False)
        return out.getvalue(), f"{stem}-parts.zip"


def pdf_png_result(data, stem, picks, name, settings, render, output):
    dpi, single = settings
    names = pdf_png_names(stem, picks)
    if single and len(names) == 1:
        index, filename = names[0]
        return render(data, index, dpi), filename
    with output() as out:
        with ZipFile(out, "w") as archive:
            pdf_archive(archive, names, lambda i: render(data, i, dpi), True)
        return out.getvalue(), name


def pdf_document(source, pages, output, raster, settings):
    writer = PdfWriter()
    reader = PdfReader(BytesIO(source)) if source is not None else None
    pdf_overlay(writer, reader, pages, output, raster, settings)
    result = BytesIO() if output is None else output
    writer.write(result)
    return result.getvalue()


def pdf_table_rows(reader, picks, limit, number, error):
    pages = ((i + 1, reader.pages[i].extract_text(extraction_mode="layout", layout_mode_space_vertically=False))
             for i in picks)
    try:
        rows = pdf_tables(pages, limit, number)
    except ValueError as exc:
        if str(exc) != "cells":
            raise
        raise error("Слишком большая таблица, выберите меньше страниц") from None
    if not rows:
        raise error("В текстовом слое нет строк с разделёнными столбцами")
    return rows


def pdf_result_type(name):
    types = {".zip": "application/zip", ".pdf": "application/pdf", ".txt": "text/plain", ".png": "image/png",
             ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"}
    return types[PurePosixPath(name).suffix]
