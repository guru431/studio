"""Эталон отбора руководств и обработки пакетов файлового MCP."""
from .reference_agent_json import json_decode, json_encode
from .reference_binary import base64_text
from .reference_file_api import file_arguments, file_rpc
from .reference_prompt_rules import guide_name


def guide_resources(items, mime, limit):
    rows = []
    for item in items:
        annotations = item.get("annotations")
        audience = annotations.get("audience") if isinstance(annotations, dict) else None
        if item.get("mimeType") == mime and isinstance(audience, list) and "user" in audience:
            rows.append({"uri": item["uri"], "name": guide_name(item, limit)})
    return rows


def file_rpc_input(raw, protocol, prompts, catalog):
    try:
        rpc = json_decode(raw)
    except (ValueError, RecursionError):
        return {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "Invalid JSON"}}
    return file_rpc(rpc, protocol, prompts, catalog)


def file_rpc_invocation(name, args, operations, pdf, maximum, clean_name, pdf_options):
    files, options = file_arguments(name, args, operations, pdf, maximum, clean_name)
    if name in pdf:
        return True, pdf[name], files, pdf_options.model_validate(options).model_dump()
    return False, operations[name], files, options


def file_rpc_download(disposition, data, unquote):
    if "filename*=" in disposition:
        filename = unquote(disposition.split("filename*=UTF-8''", 1)[1])
    else:
        filename = disposition.split('filename="', 1)[1].split('"', 1)[0]
    return {"files": [{"name": filename, "data": base64_text(data)}]}


def file_rpc_result(ident, value, failed, invalid):
    if invalid:
        return {"jsonrpc": "2.0", "id": ident, "error": {"code": -32602, "message": "Invalid tool or file arguments"}}
    if failed:
        result = {"isError": True, "content": [{"type": "text", "text": "Studio could not process these files."}]}
    else:
        result = {"content": [{"type": "text", "text": json_encode(value, ensure_ascii=False)}]}
    return {"jsonrpc": "2.0", "id": ident, "result": result}
