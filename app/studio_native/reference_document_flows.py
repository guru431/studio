"""Воспроизведение макетов, ответ на страницу OCR и параметры повтора перевода."""
import html
import unicodedata

from .reference_layout_editor import LayoutEditor, translation_sources
from .reference_mcp_pipeline import mcp_clean_text
from .reference_translation_io import scan_response
from .reference_translation_jobs import translation_rows
from .reference_translation_pieces import translation_blocks
from .reference_workbook import table_catalog


def document_layout(suffix, data, translations, bilingual, rich, handlers, error):
    plain, pdf, office = handlers
    editor = LayoutEditor(suffix, translations)
    try:
        if suffix == ".srt":
            result = editor.subtitles(plain(data), bilingual, html.unescape)
        elif suffix == ".pdf":
            result = pdf(data, translations is not None, editor)
        elif suffix in {".docx", ".xlsx", ".xlsm", ".pptx"}:
            result = office(data, suffix, editor, rich=rich)
        else:
            raise ValueError()
        return editor.finish(result)
    except (ValueError, StopIteration) as exc:
        if rich and translations is not None and suffix == ".docx":
            return document_layout(suffix, data, translations, False, False, handlers, error)
        if isinstance(exc, ValueError) and str(exc) and not isinstance(exc, error):
            raise error(str(exc)) from None
        raise


def scan_gateway_mode(prompt, compact, prompts, timeouts, error):
    markdown = prompt in prompts
    if compact and not markdown:
        raise error("этот шлюз распознаёт сканы без координат; для перевода снимка выберите другую модель")
    return markdown, timeouts[1] if compact else timeouts[0]


def scan_gateway_answer(data, compact, markdown, empty, repeat, error):
    content, failure = scan_response(data, compact, markdown, empty, repeat)
    if failure:
        raise error(failure, partial=unicodedata.normalize("NFC", content) if content else "")
    return unicodedata.normalize("NFC", content)


def scan_detail(card, pages):
    return card | {"pages": pages, "tables": len(table_catalog(pages))}


def scan_retry_engine(body, error):
    selected = body.connection_id is not None or body.model or body.mcp
    if selected and body.page is not None:
        raise error(422, {"code": "input", "message": "страницу повторяют тем же движком"})
    return bool(selected)


def document_mcp_model(source):
    return mcp_clean_text(source["arguments"].get("model"), 200) or source["tool"]


def translation_photo_parts(tid, content, dimensions, maximum):
    blocks = translation_blocks(content, *dimensions)
    if not blocks:
        return None, []
    source = translation_sources(blocks)
    return source, translation_rows(tid, source, blocks, maximum)


def translation_repeat_params(row, body, mcp, source, blocks):
    data = dict(kind=row["kind"], name=row["name"], source=source, source_media_id=row["source_media_id"],
                scan_id=row["scan_id"], mcp_source=mcp, source_lang=body.source_lang, target_lang=body.target_lang)
    if blocks:
        data["blocks"] = blocks
    return data
