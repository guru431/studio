"""Выгрузки документов и выбор операции по входным файлам."""
import html
from io import BytesIO
import json
from pathlib import PurePosixPath
import textwrap

from .reference_document_input import vtt_to_srt
from .reference_file_api import python_inputs
from .reference_layout_editor import fill_nodes, filled_document
from .reference_office import revision_xml, sheet_plan, slide_plan
from .reference_office_packages import office_sheet, office_slides
from .reference_speech import readability, reflow_subtitles
from .reference_templates import merge_name


def _save(document):
    out = BytesIO()
    document.save(out)
    return out.getvalue()


def office_workbook(rows, chart, first_value, title, settings, maximum, error):
    from openpyxl import Workbook

    book = Workbook()
    try:
        rows, widths = sheet_plan(rows, title, maximum)
    except ValueError as exc:
        raise error(str(exc)) from None
    office_sheet(book, rows, widths, chart, first_value, title, settings)
    return _save(book)


def office_presentation(text, heading, images, picture, maximum, error):
    from pptx import Presentation

    deck = Presentation()
    available = dict(images)
    if len(available) != len(images):
        raise error("укажите разные имена иллюстраций")
    try:
        plan = slide_plan(text, heading, available, textwrap.wrap)
    except ValueError as exc:
        raise error(str(exc)) from None
    office_slides(deck, plan, available, picture, maximum, error)
    return _save(deck)


def office_revisions(before, after, error):
    from docx import Document
    from docx.oxml import parse_xml

    try:
        body, count, pairs = revision_xml(before, after)
    except ValueError as exc:
        if str(exc) == "недопустимый знак XML":
            raise
        raise error(str(exc)) from None
    doc = Document()
    doc._element.body[:0] = list(parse_xml(body))
    return _save(doc), count, pairs


class TemplateWriter:
    def __init__(self, fields, preview):
        self.fields, self.preview, self.found = fields, preview, set()

    def __call__(self, nodes, text):
        fill_nodes(nodes, text, self.fields, self.found, self.preview)

    def finish(self, body):
        return filled_document(self.found, self.fields, self.preview, body)


class TemplateMerge:
    def __init__(self, template, rows, pattern, fill, maximum, error):
        if len(rows) > 1000 or len(rows) * len(template) > maximum:
            raise error("разделите таблицу на части")
        self.items = ((merge_name(i, row, pattern), fill(template, row)) for i, row in enumerate(rows, 1))

    def __iter__(self):
        return self

    def __next__(self):
        return next(self.items)


def file_subtitles(text, suffix, opts, report, error):
    if suffix == ".vtt" or text.lstrip().startswith("WEBVTT"):
        try:
            text = vtt_to_srt(text, html.unescape)
        except ValueError as exc:
            raise error(str(exc)) from None
    width = int(opts.get("width", 42))
    try:
        result = reflow_subtitles(text, width, False, True, html.unescape, textwrap.wrap)
    except ValueError as exc:
        raise error(str(exc)) from None
    if not opts.get("summary"):
        return result.encode()
    out = report([("subtitles.srt", result.encode())])
    try:
        out["before"], out["after"] = readability(text, html.unescape), readability(result, html.unescape)
    except ValueError as exc:
        raise error(str(exc)) from None
    return out


def file_workflow(action, name, opts, pairs):
    sheet = str(opts.get("sheet", ""))
    suffix = PurePosixPath(name.lower()).suffix
    if action == "convert":
        target = opts.get("target")
        if (suffix, "." + target) in pairs:
            action = "converter"
        else:
            action = {"pptx": "slides", "xlsx": "table", "docx": "convert_docx", "txt": "convert_txt"}.get(target, "unsupported")
    elif action in ("converter", "convert_docx", "convert_txt"):
        action = "unsupported"
    return action, suffix, sheet


def file_upload_count(action):
    return 52 if action == "python" else 51 if action in ("pack", "slides") else 3


def file_action_valid(action, files, options):
    return bool(files) and isinstance(options, dict) and action != "djvu_layer"


def file_markdown(text, options, maximum, error):
    if not text.strip() or len(text) > maximum:
        raise error("введите текст до 80 000 знаков")
    return options.get("format") == "pdf"


def _file_sheets(book):
    return {"sheets": [tab.title for tab in book.worksheets]}


def isolated_python_packet(files, opts, clean):
    if opts.get("confirmed") is not True or not files:
        raise ValueError()
    code, inputs = python_inputs(files, clean)
    return opts.get("timeout", 60), json.dumps({"code": code.decode("utf-8-sig"), "files": inputs}).encode()
