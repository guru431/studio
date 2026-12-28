"""Протокол изолированного обработчика документов, чтение PDF и таблиц."""
import json

from .reference_analysis import report_rows, table_report, report_settings
from .reference_document_input import djvu_pages


def document_job_input(header, read):
    kind, args, lengths = json.loads(header)
    files = [(name, read(size)) for name, size in lengths]
    if kind == "text":
        return kind, files[0]
    if kind in ("kb_pdf", "fb2", "pdf_scan_pages", "pdf_layer_pages"):
        return kind, (files[0][1],)
    if kind == "files":
        return kind, (args[0], files, args[1])
    if kind == "pdf":
        return kind, (args[0], files, *args[1:])
    raise ValueError()


def document_job_output(kind, result, response):
    data = b""
    mode = "json"
    if kind == "error":
        mode, result = "error", [str(result), result.status]
    elif kind == "fb2":
        mode, data, result = "bytes", result, None
    elif kind == "files" and isinstance(result, response):
        mode, data, result = "download", result.body, dict(result.headers)
    elif kind == "pdf" and isinstance(result, tuple):
        mode, (data, result) = "pdf", result
    return json.dumps([mode, result]).encode() + b"\n", data


def document_job_value(mode, value, data, response, error):
    if mode == "error":
        raise error(*value)
    if mode == "download":
        return response(data, headers=value)
    if mode == "pdf":
        return data, value
    if mode == "bytes":
        return data
    return value


def document_reader(suffix, supported):
    if suffix not in supported:
        return None
    if suffix in (".pdf", ".docx"):
        return suffix[1:]
    return "office" if suffix in (".xlsx", ".pptx", ".epub", ".fb2", ".eml", ".msg") else "plain"


def document_pdf_text(pages):
    return "\n\n".join(page for page in pages if page)


def document_zip_entry(archive, member, limit):
    info = archive.getinfo(member) if isinstance(member, str) else member
    if info.file_size <= limit and info.compress_type in (0, 8):
        return info


def office_djvu(text, count, page, flow):
    from .reference import pdf_flow
    return [page(index=i, lines=pdf_flow(part, *flow)) for i, part in enumerate(djvu_pages(text, count))]


def office_reader(name, opts, error):
    suffix = "." + name.lower().rsplit(".", 1)[-1]
    if suffix in (".xlsx", ".csv", ".tsv") and opts.get("first_rows"):
        limit = int(opts["first_rows"])
        if not 1 <= limit <= 10000:
            raise error("укажите от 1 до 10 000 строк")
        return suffix, limit
    return suffix, None


def table_objects(text, delimiter, maximum):
    from .reference import object_rows
    if not text.lstrip().startswith("[") or delimiter:
        return None
    try:
        items = json.loads(text)
    except ValueError:
        raise ValueError("проверьте массив JSON") from None
    return object_rows(items, maximum)


def table_output(values, workbook, opts, inspect, maximum, number):
    data = [row for _, _, row in values] if workbook else values
    columns, rows = report_rows(data, workbook, maximum)
    summary, rows, chart, first_value = table_report(columns, rows, opts, inspect, maximum, number)
    if rows is None:
        return summary, None
    return summary, {"rows": [summary["columns"], *rows], "chart": chart, "first_value": first_value,
                     "title": "Результат", "settings": report_settings(opts, summary)}
