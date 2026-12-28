"""Вход и выход пакетов документов, шаблоны, сравнение и команда воркера."""
from io import BytesIO
from zipfile import ZipFile, ZIP_DEFLATED

from .reference_analysis import table_entries
from .reference_file_api import file_collection
from .reference_file_outputs import _file_sheets
from .reference_office_packages import OfficeCommands, office_archive, office_copy, office_pack
from .reference_office_pipeline import office_commands
from .reference_templates import template_values


def office_checked_collection(files, text, limits, error):
    count, expanded, maximum = limits
    office_zip(files, count, expanded, error)
    try:
        return file_collection(files, text, maximum)
    except ValueError as exc:
        raise error(str(exc)) from None


def office_zip(files, limit, maximum, error):
    stream = BytesIO()
    with ZipFile(stream, "w", ZIP_DEFLATED) as archive:
        office_pack(archive, files, limit, maximum, error)
    return stream.getvalue()


def office_zip_copy(source):
    stream = BytesIO()
    with ZipFile(stream, "w", ZIP_DEFLATED) as archive:
        office_copy(source, archive)
    return stream.getvalue()


def office_zip_edit(source, suffix, rich, edit, namespace):
    stream = BytesIO()
    with ZipFile(stream, "w", ZIP_DEFLATED) as archive:
        office_archive(source, archive, suffix, rich, edit, namespace)
    return stream.getvalue()


def office_tab_names(suffix, data, prepare):
    if suffix in (".csv", ".tsv"):
        return {"sheets": [suffix[1:].upper()]}
    from openpyxl import load_workbook
    book = load_workbook(BytesIO(prepare(data)), read_only=True, keep_links=False)
    try:
        return _file_sheets(book)
    finally:
        book.close()


def office_table_entries(source, maximum, error):
    rows = [r for _, _, r in source]
    try:
        return table_entries(rows, maximum)
    except ValueError as exc:
        raise error(str(exc)) from None


def file_template(template, text, options, fill, error):
    required = fill(template, {}, preview=True)
    preview = bool(options.get("preview"))
    try:
        fields = template_values(text, required, preview)
    except ValueError as exc:
        raise error(str(exc)) from None
    if preview:
        return fields
    return fill(template, fields)


def file_comparison(before, after, options, redline, report):
    body, count, pairs = redline(before, after)
    if options.get("summary"):
        return {**report([("changes.docx", body)]), "changes": count, "pairs": pairs}
    return body


def file_searchable(suffix, data, page_count, maximum, error):
    if suffix != ".pdf":
        raise error("выберите PDF")
    if not 1 <= page_count(data) <= maximum:
        raise error("выберите до 50 страниц PDF")


def office_execution(suffix, target, books, ocr, paths, sandbox):
    python, wrapper, limit, restart = sandbox
    prefix = (python, wrapper, paths[3], "--document", "/usr/bin/prlimit", f"--fsize={limit}", "--")
    dest = "source" + target
    rename, output, commands = office_commands(suffix, target, books, ocr, paths)
    return rename, output, dest, OfficeCommands(commands, prefix, restart)
