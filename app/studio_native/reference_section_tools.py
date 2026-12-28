"""Карточки выбранных инструментов, правила MCP, модели звука и источники озвучки."""
import unicodedata

from .reference_arguments import section_spec
from .reference_mcp import mcp_instructions
from .reference_mcp_models import section_card
from .reference_media_gateway import diarizes
from .reference_narration import asr_tool_seconds


def section_offer(section, declaration, fields, has_upload, jobs, edits, maximum):
    name, tool, schema = declaration
    spec = section_spec(schema, fields, has_upload, name == "upscale_image",
                        section == "photo" and name in edits, section == "transcribe")
    if spec is not None:
        return section_card(tool, *spec, jobs, asr_tool_seconds(tool), maximum if section == "transcribe" else None)


def mcp_rule_block(servers, files, frame, cut, limit, total):
    rules = [(unicodedata.normalize("NFC", name), unicodedata.normalize("NFC", instructions or ""))
             for name, instructions in servers]
    return mcp_instructions(rules, [line for line in files if line], frame, cut, limit, total)


def diarize_models(conn, models, options):
    return [model for model in models if diarizes(conn.kind, conn.s06, model, options.get(model, {}))]


def dub_sources(mode, choices, trusted):
    sources = {}
    for kind, (conn, model) in choices:
        if not trusted(conn) or not conn.proxied:
            raise ValueError("Для озвучки по репликам нужны внутренние подключения")
        sources[kind] = (conn.id, model, conn.base_url)
    if mode == "samples" and conn.kind != "srvllm":
        raise ValueError("Для временных образцов нужен голосовой шлюз")
    return sources, conn, model
