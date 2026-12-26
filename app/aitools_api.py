"""Stateless MCP endpoint for user-provided files. No system paths, history, credentials or model calls."""
import base64
import json
import os
from typing import Literal
from urllib.parse import unquote

from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, Field

import auth
import documents
import file_tools
import forms
import pdf_tools
import state

router = APIRouter(prefix="/api/my-files/tools")
PROTOCOL = "2025-06-18"
FILES = {
    "write_text_file": "write", "pack_archive": "pack", "unpack_archive": "unpack",
    "read_document": "extract", "compare_documents": "compare", "create_docx": "document",
    "create_pptx": "slides", "fill_template": "fill", "convert_document": "convert", "convert_book": "convert",
    "read_email": "mail", "create_xlsx": "table", "excel_overview": "inspect", "excel_analyze": "report",
    "subtitles_tidy": "subtitles", "summarize_transcript": "minutes", "pdf_searchable": "searchable",
}
PDF = {"pdf_info": "info", "pdf_extract_text": "text", "pdf_tables": "tables", "pdf_to_images": "png",
       "pdf_merge": "merge", "pdf_split": "split", "pdf_split_spreads": "spread", "pdf_rotate": "rotate",
       "pdf_delete_pages": "delete", "pdf_compress": "compress"}
PROMPTS = {
    "compare": "Compare the two supplied files with compare_documents and report the changed passages.",
    "table": "Inspect the supplied workbook with excel_overview. Ask which dimensions to include in excel_analyze.",
    "slides": "Propose a slide outline for approval before calling create_pptx with the agreed Markdown.",
}


class PdfOptions(BaseModel):
    model_config = ConfigDict(extra="forbid")
    pages: str = Field("", max_length=400)
    angle: Literal[90, 180, 270] = 90
    right_first: bool = False
    preview: bool = False
    dpi: int = Field(300, ge=36, le=600)
    details: bool = True
    quality: pdf_tools.Quality = "lossless"
    max_chars: int = Field(0, ge=0, le=2000000)
    single_png: bool = True


def catalog():
    for name in FILES | PDF:
        options = PdfOptions.model_json_schema() if name in PDF else {"type": "object"}
        yield {"name": name, "description": "Studio " + name.replace("_", " ") +
               ". Send files as base64 in order and Studio form parameters as options. Never send local paths.",
               "inputSchema": {"type": "object", "properties": {
                   "files": {"type": "array", "minItems": 1, "maxItems": 50,
                             "items": {"type": "object", "properties": {
                                 "name": {"type": "string"}, "data": {"type": "string", "contentEncoding": "base64"}},
                                 "required": ["name", "data"]}},
                   "options": options}, "required": ["files"], "additionalProperties": False}}


async def call(request, name, args):
    if name not in FILES and name not in PDF or not isinstance(args, dict) or set(args) - {"files", "options"}:
        raise ValueError()
    inputs, options = args["files"], args.get("options", {})
    if not isinstance(inputs, list) or not 1 <= len(inputs) <= 50 or not isinstance(options, dict):
        raise ValueError()
    if name not in ("pack_archive", "create_pptx", "pdf_merge") and len(inputs) > 2:
        raise ValueError()
    files = []
    size = len(json.dumps(options).encode())
    for item in inputs:
        filename = item["name"]
        if not filename or len(filename) > 180 or filename != documents.clean_name(filename) or "/" in filename or "\\" in filename:
            raise ValueError()
        data = base64.b64decode(item["data"], validate=True)
        size += len(data)
        if size > documents.DOC_MAX:
            raise ValueError()
        files.append((filename, data))
    if name in PDF:
        result = await pdf_tools.execute_pdf(PDF[name], request, files, **PdfOptions.model_validate(options).model_dump())
    else:
        result = await file_tools.execute_files(FILES[name], request, files, options)
    if isinstance(result, Response):
        disposition = result.headers["content-disposition"]
        filename = (unquote(disposition.split("filename*=UTF-8''", 1)[1]) if "filename*=" in disposition
                    else disposition.split('filename="', 1)[1].split('"', 1)[0])
        return {"files": [{"name": filename, "data": base64.b64encode(result.body).decode("ascii")}]}
    return result


@router.post("/mcp")
async def mcp(request: Request):
    if os.getenv("STUDIO_AITOOLS_MCP") != "1":
        raise HTTPException(404)
    if request.headers.get("origin", "").rstrip("/") not in ("", state.CFG.origin.rstrip("/")):
        raise HTTPException(403)
    raw = await forms.read_body(request, 30 << 20)
    auth.recheck(request)
    ident = None

    def error(code, message):
        return {"jsonrpc": "2.0", "id": ident, "error": {"code": code, "message": message}}

    try:
        rpc = json.loads(raw)
    except (ValueError, RecursionError):
        return error(-32700, "Invalid JSON")
    if (not isinstance(rpc, dict) or rpc.get("jsonrpc") != "2.0" or not isinstance(rpc.get("method"), str)
            or "id" in rpc and type(rpc["id"]) not in (str, int)):
        return error(-32600, "Invalid request")
    if "id" not in rpc:
        return Response(status_code=202)
    method, ident, args = rpc["method"], rpc["id"], rpc.get("params", {})
    if not isinstance(args, dict):
        return error(-32602, "Invalid params")
    if method == "initialize":
        result = {"protocolVersion": PROTOCOL, "serverInfo": {"name": "studio-files", "version": "1.0"},
                  "capabilities": {"tools": {}, "prompts": {}}}
    elif method == "ping":
        result = {}
    elif method == "tools/list":
        result = {"tools": list(catalog())}
    elif method == "prompts/list":
        result = {"prompts": [{"name": k, "description": v} for k, v in PROMPTS.items()]}
    elif method == "prompts/get" and isinstance(args.get("name"), str) and args["name"] in PROMPTS:
        result = {"messages": [{"role": "user", "content": {"type": "text", "text": PROMPTS[args["name"]]}}]}
    elif method == "tools/call":
        try:
            value = await call(request, args["name"], args.get("arguments"))
        except (ValueError, KeyError, TypeError, RecursionError):
            return error(-32602, "Invalid tool or file arguments")
        except HTTPException as exc:
            if exc.status_code in (401, 403, 423, 428):
                raise
            result = {"isError": True, "content": [{"type": "text", "text": "Studio could not process these files."}]}
        else:
            result = {"content": [{"type": "text", "text": json.dumps(value, ensure_ascii=False)}]}
    else:
        return error(-32601, "Method not found")
    auth.recheck(request)
    return {"jsonrpc": "2.0", "id": ident, "result": result}
