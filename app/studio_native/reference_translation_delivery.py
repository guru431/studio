"""Временный текст перевода и подготовка параметров для модели."""
from pathlib import PurePosixPath
import unicodedata

from .reference_mcp import mcp_first_text, mcp_result_text, blocks
from .reference_mcp_pipeline import mcp_clean_text
from .reference_scan_jobs import scan_mcp_text
from .reference_scan_pipeline import scan_mcp_result
from .reference_sources import prompt_additions
from .reference_translation_jobs import translation_target, translation_terms
from .reference_translation_pieces import translation_prompt


class TranslationBuffer:
    def __init__(self):
        self.text = self.head = ""
        self.blocks = False

    def set(self, value):
        self.text = self.head = value

    def begin(self, blocks):
        self.head = self.text
        self.blocks = blocks

    def restart(self):
        self.text = self.head

    def append(self, value):
        if not self.blocks:
            self.text += value

    def replace(self, value):
        if not self.blocks:
            self.text = self.head + value


def translation_subtitle_hint(target, render):
    return "\n".join(filter(None, (render("subs_translate"), render("subs_ru_hint") if target == "ru" else None)))


def translation_instructions(text, glossary, context, tone, blocks, rules):
    if context is None:
        return ""
    numbered, tones, pairs, previous, stem = rules
    return prompt_additions(numbered if blocks else "", context, translation_terms(glossary, text, stem),
                            tones.get(tone, ""), pairs, previous)


def translation_system(text, languages, glossary, context, style, prompts, render):
    tone, blocks, subtitle, system = style
    source, target = languages
    if not system:
        names, default, rules = prompts
        extra = translation_instructions(text, glossary, context, tone, blocks, rules)
        system = translation_prompt(source, target, names, default, render, extra)
    if subtitle and (hint := translation_subtitle_hint(target, render)):
        system += "\n" + hint
    return system


def translation_destination(row, origin, auto):
    if row["result_lang"] is not None:
        return row["result_lang"]
    return row["target_lang"] if origin == auto else translation_target(origin, row["target_lang"])


def translation_mcp_answer(result):
    data = result.get("structuredContent")
    return mcp_result_text(data) if isinstance(data, dict) else mcp_first_text(result)


def scan_tool_page(result, maximum, empty):
    data = result.get("structuredContent")
    text = mcp_result_text(data, maximum + 1).strip() if isinstance(data, dict) else ""
    if not text:
        text = scan_mcp_text(blocks(result))
    text = scan_mcp_result(text, maximum, empty)
    return unicodedata.normalize("NFC", mcp_clean_text(text, maximum))


def translation_mcp_error(detail, scan):
    if scan:
        return detail.get("message", "сбой MCP") if isinstance(detail, dict) else "сбой MCP"
    return (detail.get("message") if isinstance(detail, dict) else None) or "сбой MCP"


def translation_free_recent(job, elapsed, maximum):
    return (job.conn is not None and job.ocr_conn.kind == "srvllm" and job.ocr_conn.base_url == job.conn.base_url
            and elapsed < maximum)


def translation_upload_name(name, ext, photo):
    target = ".png" if photo else {".doc": ".docx", ".odt": ".docx", ".rtf": ".docx", ".vtt": ".srt"}.get(ext)
    return (name.rsplit(".", 1)[0] + target if target else name), target


def translation_body_kind(name, accepted):
    suffix = PurePosixPath(name.lower()).suffix
    if suffix == ".xlsm":
        return suffix, name.rsplit(".", 1)[0] + ".xlsx"
    if suffix in accepted:
        return suffix, name


def translation_routes(source, reader, kind):
    result = {"mcp_source": source}
    if kind == "photo":
        result.update(ocr_conn=reader[0], ocr_model=reader[1])
    return result
