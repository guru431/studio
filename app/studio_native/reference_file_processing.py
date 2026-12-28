"""Встроенные операции над присланными файлами. Вызываются и внутри изолированного обработчика."""
from .reference_document_input import joined_files, pdf_content
from .reference_document_readers import document_text, pdf_page_layers
from .reference_document_worker import office_reader, table_output
from .reference_editions import reading_text
from .reference_excel import sheet_text
from .reference_file_outputs import file_subtitles
from .reference_file_packages import file_comparison, file_template, office_tab_names
from .reference_office_xml import csv_sample
from .reference_pdf import layer_text
from .reference_pdf_batches import pdf_png_result, pdf_split_result
from .reference_pdf_operations import pdf_describe, pdf_edit
from .reference_project_commands import file_table_preview
from .reference_templates import sheet_reports


def document_pages(data, reader, probe, limit, threshold, scans):
    from io import BytesIO

    pages = reader(BytesIO(data)).pages
    if probe is None:
        return pdf_page_layers(pages, limit, threshold, scans)
    return pdf_content(pages, probe, limit)


def document_parse(reader, data, suffix, handlers, limit, error, messages):
    office, pdf, docx, plain = handlers
    broken, scan, too_long = messages
    if reader == "office":
        try:
            value = office(suffix, data)
        except error:
            raise
        except Exception:
            raise error(broken) from None
    else:
        value = pdf(data) if reader == "pdf" else docx(data) if reader == "docx" else plain(data)
    return document_text(reader, value, limit, error, scan, too_long)


def office_reading(name, data, opts, documents, office, handlers):
    word, slides, metadata = handlers
    suffix, limit = office_reader(name, opts, documents.DocumentError)
    if suffix == ".docx":
        text = word(data, bool(opts.get("annotations")))
    elif suffix == ".pptx":
        text = "\n\n".join(slides(data))
    elif limit is not None:
        if suffix == ".xlsx":
            text = sheet_text(office.sheet_rows(data, all_sheets=True), limit)
        else:
            text = csv_sample(office.text_rows(documents._plain(data)), limit)
    else:
        text = documents.extract(name, data)
    meta = metadata(suffix, data) if suffix in (".epub", ".fb2") else ""
    limit = int(opts.get("max_chars") or documents.TEXT_MAX_CHARS)
    try:
        return reading_text(text, meta, bool(opts.get("djvu")), limit, documents.TEXT_MAX_CHARS)
    except (ValueError, OverflowError):
        raise documents.DocumentError("проверьте предел символов") from None


def office_report(data, suffix, opts, inspect, office, documents, callbacks):
    number, collection = callbacks
    sheet = str(opts.get("sheet", ""))
    workbook = suffix not in (".csv", ".tsv")
    try:
        if inspect and opts.get("all_sheets") and workbook:
            rows = office.sheet_rows(data, all_sheets=True, check_formulas=True)
            return sheet_reports(rows, office.MAX_CELLS, number)
        values = (office.sheet_rows(data, sheet, check_formulas=True) if workbook
                  else office.text_rows(documents._plain(data), opts.get("delimiter")))
        summary, output = table_output(values, workbook, opts, inspect, office.MAX_CELLS, number)
    except documents.DocumentError:
        raise
    except ValueError as exc:
        raise documents.DocumentError(str(exc)) from None
    if output is None:
        return summary
    body = office.spreadsheet(**output)
    if opts.get("summary"):
        return {**collection([("report.xlsx", body)]), **summary}
    return body


def _result(name, value):
    return value if isinstance(value, dict) else (name, value)


def file_dispatch(workflow, files, opts, readers, writers, collection):
    action, suffix, sheet = workflow
    documents, office, book, tables = readers
    merge, fill, minutes, docx = writers
    (name, data), *other = files
    if action == "djvu_layer":
        return "document.pdf", book.djvu_pdf(data, other[0][1])
    if action == "pack":
        return "files.zip", office.packed(files)
    if action == "write":
        try:
            return "text.txt", joined_files(files, documents.UTF16_ZEROS, 16 << 20, documents.UNREADABLE_TEXT)
        except ValueError as exc:
            raise documents.DocumentError(str(exc)) from None
    if action == "unpack":
        return collection(office.unpack(name, data))
    if action == "mail":
        text, attachments = office.mail(name, data)
        return collection(attachments, text) if attachments else {"text": text}
    if action == "sheets":
        return office_tab_names(suffix, data, office.workbook_data)
    if action in ("report", "inspect"):
        return _result("report.xlsx", tables.analyze(data, suffix, opts, inspect=action == "inspect"))
    if action == "merge":
        return "documents.zip", merge(data, other[0], sheet, opts.get("pattern"))
    if action == "fill":
        text = documents.extract(*other[0]) if other else ""
        return _result("minutes.docx", file_template(data, text, opts, fill, documents.DocumentError))
    if action == "subtitles":
        result = file_subtitles(documents._plain(data), suffix, opts, collection, documents.DocumentError)
        return _result("subtitles.srt", result)
    if action == "converter":
        return None
    if action == "extract":
        return {"text": book.read(name, data, opts)}
    text = documents.extract(name, data)
    if action == "minutes":
        return collection(minutes(text, opts.get("minutes_kind", "meeting"), opts.get("mark", "none")))
    if action == "compare":
        result = file_comparison(text, documents.extract(*other[0]), opts, office.redline, collection)
        return _result("changes.docx", result)
    if action == "slides":
        return "presentation.pptx", office.slides(text, opts.get("title", ""), other)
    if action == "table":
        rows = tables.input_rows(text, opts.get("delimiter"))
        if opts.get("preview"):
            return file_table_preview(rows)
        return "table.xlsx", office.spreadsheet(rows, title=sheet)
    if action == "convert_docx":
        return "document.docx", docx(text, "", markdown=False)
    if action == "convert_txt":
        return "document.txt", text.encode()
    raise documents.DocumentError("эта пара форматов недоступна")


def pdf_execute(operation, batch, settings, encoders, layers, error):
    files, readers, total, stem, plan = batch
    angle, right_first, details, quality, max_chars, dpi, single = settings
    write, output, tables, spread = encoders
    layer_pages, render_page = layers
    picks, output_name = plan["picks"], plan["parts"][0][0]
    reader, data = readers[0], files[0][1]
    if operation == "info":
        return pdf_describe(reader, layer_pages(data), len(data), details)
    if operation == "tables":
        return tables(reader, picks), output_name
    if operation == "text":
        layer = layer_pages(data)
        try:
            return layer_text(layer, picks, max_chars), output_name
        except ValueError as exc:
            raise error(str(exc)) from None
    if operation == "split":
        return pdf_split_result(reader, plan["parts"], stem, write, output)
    if operation == "png":
        return pdf_png_result(data, stem, picks, output_name, (dpi, single), render_page, output)
    if operation == "spread":
        return spread(data if len(picks) < total else None, reader, right_first, picks), output_name
    return pdf_edit(operation, readers, plan, angle, quality, data, write), output_name
