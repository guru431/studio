"""Каталог и сообщения файлового MCP, результаты вспомогательных процессов."""
import base64
import json
import re


def file_catalog(files, pdf, schema):
    result = []
    for name in files | pdf:
        options = schema if name in pdf else {"type": "object"}
        result.append({"name": name, "description": "Studio " + name.replace("_", " ") +
               ". Send files as base64 in order and Studio form parameters as options. Never send local paths.",
               "inputSchema": {"type": "object", "properties": {
                   "files": {"type": "array", "minItems": 1, "maxItems": 50,
                             "items": {"type": "object", "properties": {
                                 "name": {"type": "string"}, "data": {"type": "string", "contentEncoding": "base64"}},
                                 "required": ["name", "data"]}},
                   "options": options}, "required": ["files"], "additionalProperties": False}})
    return result


def file_arguments(name, args, operations, pdf, maximum, clean_name):
    if name not in operations and name not in pdf or not isinstance(args, dict) or set(args) - {"files", "options"}:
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
        if not filename or len(filename) > 180 or filename != clean_name(filename) or "/" in filename or "\\" in filename:
            raise ValueError()
        data = base64.b64decode(item["data"], validate=True)
        size += len(data)
        if size > maximum:
            raise ValueError()
        files.append((filename, data))
    return files, options


def file_rpc(rpc, protocol, prompts, catalog):
    ident = None

    def error(code, message):
        return {"jsonrpc": "2.0", "id": ident, "error": {"code": code, "message": message}}

    if (not isinstance(rpc, dict) or rpc.get("jsonrpc") != "2.0" or not isinstance(rpc.get("method"), str)
            or "id" in rpc and type(rpc["id"]) not in (str, int)):
        return error(-32600, "Invalid request")
    if "id" not in rpc:
        return None
    method, ident, args = rpc["method"], rpc["id"], rpc.get("params", {})
    if not isinstance(args, dict):
        return error(-32602, "Invalid params")
    if method == "initialize":
        result = {"protocolVersion": protocol, "serverInfo": {"name": "studio-files", "version": "1.0"},
                  "capabilities": {"tools": {}, "prompts": {}}}
    elif method == "ping":
        result = {}
    elif method == "tools/list":
        result = {"tools": list(catalog())}
    elif method == "prompts/list":
        result = {"prompts": [{"name": k, "description": v} for k, v in prompts.items()]}
    elif method == "prompts/get" and isinstance(args.get("name"), str) and args["name"] in prompts:
        result = {"messages": [{"role": "user", "content": {"type": "text", "text": prompts[args["name"]]}}]}
    elif method == "tools/call":
        return ident, args
    else:
        return error(-32601, "Method not found")
    return {"jsonrpc": "2.0", "id": ident, "result": result}


def python_inputs(files, clean_name):
    name, code = files[-1]
    if name != "main.py" or not 1 <= len(code) <= 256 << 10:
        raise ValueError()
    inputs = []
    for name, raw in files[:-1]:
        if not name or name in (".", "..") or "/" in name or "\\" in name or name != clean_name(name):
            raise ValueError()
        inputs.append([name, base64.b64encode(raw).decode()])
    if len({n for n, _ in inputs}) != len(inputs):
        raise ValueError()
    return code, inputs


def python_result(data, clean_name):
    status, stdout, stderr, outputs = data
    if type(status) is not int or not isinstance(stdout, str) or not isinstance(stderr, str) or len(outputs) > 50:
        raise ValueError()
    result = []
    for name, value in outputs:
        if not name or name != clean_name(name) or "/" in name or "\\" in name:
            raise ValueError()
        result.append((name, base64.b64decode(value, validate=True)))
    return result, f"exit {status}\nstdout\n{stdout[:65536]}\nstderr\n{stderr[:65536]}"


def face_job(job):
    key = job["prompt_id"]
    if not re.fullmatch("[a-zA-Z0-9_-]{1,100}", key):
        raise ValueError()
    return key


def face_output(info, ident):
    if info.get("status", {}).get("status_str") == "error":
        raise ValueError()
    output, = info["outputs"]["4"]["images"]
    filename = output["filename"]
    if (output.get("type") != "output" or output.get("subfolder")
            or not re.fullmatch(ident + r"_[0-9]+_?\.png", filename)):
        raise ValueError()
    return filename


def file_collection(files, text, maximum):
    if sum(len(raw) for _, raw in files) > maximum:
        raise ValueError("распакованные файлы занимают больше 20 МиБ")
    return {"text": text, "files": [{"name": name, "data": base64.b64encode(raw).decode()} for name, raw in files]}
