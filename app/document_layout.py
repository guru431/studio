"""Stable translation units for Office, text PDFs and subtitles."""

import documents
from studio_native import core


millis = core.millis


def cues(text, *, vtt=False):
    yield from core.document_cues(text, vtt)


def srt(items):
    return core.render_srt(list(items))


from_vtt = core.document_vtt
readability = core.document_readability
subtitles = core.document_subtitles


def office(data, suffix, edit, *, rich=False):
    """Edit only text nodes. Preserve the rest of the package, including charts, styles and formulas."""
    return core.office_edit_layout(data, suffix, edit, rich=rich)


fill = core.office_fill_template


pdf = core.pdf_layout_input


def layout(suffix, data, translations=None, *, bilingual=False, rich=True):
    """Read or replay identical units. Fail closed on missing, reordered or incomplete translations."""
    return core.document_layout(suffix, data, translations, bilingual, rich,
                                (documents._plain, pdf, office), documents.DocumentError)
