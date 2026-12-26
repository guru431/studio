"""Provider-only acceptance. Runs in place with stdlib, separately from the Studio/browser suite."""

import argparse
import hashlib
import html
import importlib.util
import json
import os
import queue
import re
import ssl
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tests"))
sys.path.insert(0, str(ROOT / "app"))
from chat_file_labels import alternate_fence, leading_filename, wrapped_files
from project_chat_challenges import NAMES, ORACLE_VERSION, build_challenge, check_download
from project_chat_cases import CASES, ORACLE_VERSION as BASE_ORACLE_VERSION, VERSION as BASE_VERSION
from project_chat_cases import build, check_file, only_code


def advertised_window(model):
    for fields in (model, model.get("model_info")):
        if isinstance(fields, dict):
            for key in ("context_length", "max_model_len", "max_input_tokens"):
                if type(fields.get(key)) is int and fields[key] > 0:
                    return fields[key]
    return None


def request_ids(headers):
    return {k: v for k in ("x-request-id", "request-id", "x-litellm-call-id", "x-correlation-id")
            if (v := (headers or {}).get(k)) and re.fullmatch(r"[a-zA-Z0-9._:-]{1,128}", v)}


class HTTP:
    def __init__(self, base, token, ca, record, headers=None):
        parsed = urllib.parse.urlsplit(base)
        if (
            parsed.scheme not in ("http", "https")
            or not parsed.hostname
            or parsed.username is not None
            or parsed.fragment
        ):
            raise ValueError("expected an HTTP(S) endpoint without userinfo or a fragment")
        self.base, self.record = base.rstrip("/"), record
        self.headers = {"Content-Type": "application/json"}
        if token:
            self.headers["Authorization"] = "Bearer " + token
        self.headers.update(headers or {})

        class NoRedirect(urllib.request.HTTPRedirectHandler):
            def redirect_request(self, *args):
                return None

        self.client = urllib.request.build_opener(
            urllib.request.ProxyHandler({}),
            NoRedirect(),
            urllib.request.HTTPSHandler(context=ssl.create_default_context(cafile=ca)),
        )

    @contextmanager
    def open(self, method, path, body=None, *, origin_path=False, headers=None):
        if path and (not path.startswith("/") or path.startswith("//")):
            raise ValueError("expected a relative API path on the registered endpoint")
        if isinstance(body, dict):
            payload = body
            if body.get("method") == "tools/call":
                payload = body.get("params", {}).get("arguments", {})
            if isinstance(payload, dict) and isinstance(payload.get("model"), str):
                settings = {
                    k: payload[k]
                    for k in (
                        "model",
                        "max_tokens",
                        "max_output_tokens",
                        "temperature",
                        "top_p",
                        "stream",
                        "reasoning_effort",
                        "thinking",
                    )
                    if k in payload
                }
                if isinstance(options := payload.get("options"), dict):
                    settings.update({key: options[key] for key in ("num_predict", "temperature") if key in options})
                self.record("wire-options", settings=settings)
        raw = json.dumps(body, ensure_ascii=False).encode() if body is not None else None
        base = self.base
        outgoing = dict(self.headers)
        if origin_path:
            if not path or "?" in path or "#" in path:
                raise ValueError("expected a fixed path on the registered origin")
            url = urllib.parse.urlsplit(base)
            base = urllib.parse.urlunsplit((url.scheme, url.netloc, "", "", ""))
            outgoing = {
                k: v
                for k, v in outgoing.items()
                if k.lower() not in ("mcp-session-id", "mcp-protocol-version")
            }
        outgoing.update(headers or {})
        req = urllib.request.Request(base + path, raw, outgoing, method=method)
        try:
            with self.client.open(req, timeout=1800) as response:
                self.record(
                    "http",
                    method=method,
                    path=path.partition("?")[0] or "(endpoint)",
                    status=response.status,
                    request_ids=request_ids(response.headers),
                )
                yield response
        except urllib.error.HTTPError as exc:
            code = exc.code
            with exc:
                try:
                    error = json.loads(exc.read(65536))
                except (ValueError, UnicodeError):
                    error = {}
            detail = error.get("error", error) if isinstance(error, dict) else {}
            fields = (
                {
                    k: v
                    for k, v in detail.items()
                    if k in ("code", "type", "param")
                    and isinstance(v, str)
                    and re.fullmatch(r"[a-zA-Z0-9_.-]{1,100}", v)
                }
                if isinstance(detail, dict)
                else {}
            )
            self.record(
                "http", method=method, path=path.partition("?")[0] or "(endpoint)", status=code,
                error=fields, request_ids=request_ids(exc.headers)
            )
            raise RuntimeError(f"HTTP {code}") from None

    def request(self, method, path, body=None):
        with self.open(method, path, body) as response:
            headers = response.headers
            if headers.get_content_type() == "text/event-stream":
                for data in sse_data(response):
                    value = json.loads(data)
                    if "id" in value and value["id"] == body.get("id"):
                        return value, headers
                raise ValueError("MCP response missing")
            data = response.read()
        if not data:
            return {}, headers
        return json.loads(data), headers


def sse_data(response):
    lines = []
    deadline = time.monotonic() + 1800
    for raw in response:
        if time.monotonic() > deadline:
            raise TimeoutError("event stream")
        line = raw.decode().rstrip("\r\n")
        if line.startswith("data:"):
            lines.append(line[5:].lstrip())
        elif not line and lines:
            yield "\n".join(lines)
            lines.clear()


class OpenAI:
    def __init__(self, http):
        self.http = http

    def models(self):
        return self.http.request("GET", "/models")[0]["data"]

    def ask(self, model, messages, budget):
        data, _ = self.http.request(
            "POST", "/chat/completions", dict(model=model, messages=messages, max_tokens=budget,
                                             temperature=0, stream=False)
        )
        choice = data["choices"][0]
        if isinstance(data.get("model"), str):
            self.http.record("model-identity", requested=model, reported=data["model"])
        return choice["message"].get("content") or "", choice.get("finish_reason"), data.get("usage", {})

    def close(self):
        pass


class OpenAIStream(OpenAI):
    def ask(self, model, messages, budget):
        body = dict(
            model=model,
            messages=messages,
            max_tokens=budget,
            temperature=0,
            stream=True,
            stream_options={"include_usage": True},
        )
        pieces, usage, ending, closed = [], {}, None, False
        with self.http.open("POST", "/chat/completions", body) as response:
            if response.headers.get_content_type() != "text/event-stream":
                raise ValueError("expected chat event stream")
            for data in sse_data(response):
                if data == "[DONE]":
                    closed = True
                    break
                chunk = json.loads(data)
                if "error" in chunk:
                    raise RuntimeError("model stream error")
                if chunk.get("usage"):
                    usage = chunk["usage"]
                for choice in chunk.get("choices", []):
                    if choice.get("index", 0) != 0:
                        continue
                    delta = choice.get("delta") or {}
                    thought = delta.get("reasoning_content") or delta.get("reasoning")
                    if isinstance(thought, str) and thought:
                        self.http.record("reasoning_chars", count=len(thought))
                    text = delta.get("content")
                    if text:
                        pieces.append(text)
                        self.http.record("delta", content=text)
                    ending = choice.get("finish_reason") or ending
        if not closed and not ending:
            raise ValueError("stream ended before completion")
        return "".join(pieces), ending, usage


class Ollama(OpenAI):
    def models(self):
        return [dict(id=m["name"]) for m in self.http.request("GET", "/api/tags")[0]["models"]]

    def ask(self, model, messages, budget):
        data, _ = self.http.request(
            "POST",
            "/api/chat",
            dict(model=model, messages=messages, stream=False, options={"num_predict": budget, "temperature": 0}),
        )
        return (
            data["message"]["content"],
            data.get("done_reason"),
            {"prompt_tokens": data.get("prompt_eval_count"), "completion_tokens": data.get("eval_count")},
        )


class AnthropicMessages(OpenAI):
    def __init__(self, http):
        super().__init__(http)
        http.headers.setdefault("anthropic-version", "2023-06-01")

    def ask(self, model, messages, budget):
        system = "\n\n".join(m["content"] for m in messages if m["role"] == "system")
        body = {
            "model": model,
            "messages": [m for m in messages if m["role"] != "system"],
            "max_tokens": budget,
            "temperature": 0,
        }
        if system:
            body["system"] = system
        data, _ = self.http.request("POST", "/messages", body)
        text = "".join(p["text"] for p in data["content"] if p.get("type") == "text")
        return text, data.get("stop_reason"), data.get("usage", {})


class Responses(OpenAI):
    def ask(self, model, messages, budget):
        data, _ = self.http.request(
            "POST",
            "/responses",
            {"model": model, "input": messages, "max_output_tokens": budget, "store": False},
        )
        text = "".join(
            part["text"]
            for item in data["output"]
            if item.get("type") == "message"
            for part in item.get("content", [])
            if part.get("type") == "output_text"
        )
        return text, data.get("status"), data.get("usage", {})


class TextCompletions(OpenAI):
    def ask(self, model, messages, budget):
        prompt = "\n\n".join(m["role"] + ": " + m["content"] for m in messages) + "\n\nassistant:"
        data, _ = self.http.request(
            "POST", "/completions", {"model": model, "prompt": prompt, "max_tokens": budget,
                                     "temperature": 0, "stream": False}
        )
        choice = data["choices"][0]
        return choice["text"], choice.get("finish_reason"), data.get("usage", {})


class QueueFull(RuntimeError):
    """The provider explicitly refused admission before creating a job."""


def environment_value(name):
    if not isinstance(name, str) or not name.isidentifier():
        raise ValueError("invalid environment variable name")
    try:
        return os.environ[name]
    except KeyError:
        raise ValueError(f"required environment variable is missing: {name}") from None


class StdioRPC:
    """Direct interpreter/executable from a trusted local MCP client registration."""

    def __init__(self, path, record):
        config = json.loads(Path(path).read_text(encoding="utf-8-sig"))
        if not isinstance(config, dict) or not isinstance(config.get("command"), str):
            raise ValueError("stdio command must be an absolute executable path")
        executable = Path(config["command"])
        args, extra_env = config.get("args", []), config.get("env_names", [])
        if not executable.is_absolute() or not executable.is_file():
            raise ValueError("stdio command must be an absolute executable path")
        if not isinstance(args, list) or not all(isinstance(s, str) for s in args):
            raise ValueError("stdio args must be strings")
        if not isinstance(extra_env, list) or not all(
            isinstance(s, str) and s.isidentifier() for s in extra_env
        ):
            raise ValueError("invalid stdio environment variable names")
        env = {
            k: os.environ[k]
            for k in ("PATH", "SystemRoot", "HOME", "USERPROFILE", "TEMP", "TMP", "LANG")
            if k in os.environ
        }
        env.update({name: environment_value(name) for name in extra_env})
        self.proc = subprocess.Popen(
            [str(executable), *args],
            env=env,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        self.headers, self.record, self.frames = {}, record, queue.SimpleQueue()
        self.reader = threading.Thread(target=self._read, daemon=True)
        self.reader.start()

    def _read(self):
        try:
            for line in self.proc.stdout:
                self.frames.put(line)
        finally:
            self.frames.put(None)

    def _send(self, body):
        self.proc.stdin.write(json.dumps(body, ensure_ascii=False).encode("utf-8") + b"\n")
        self.proc.stdin.flush()

    def request(self, method, path, body=None):
        if method != "POST" or path or not isinstance(body, dict):
            raise ValueError("stdio expects JSON-RPC")
        self._send(body)
        if "id" not in body:
            return {}, {}
        deadline = time.monotonic() + 1800
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError("stdio response")
            try:
                frame = self.frames.get(timeout=remaining)
            except queue.Empty:
                raise TimeoutError("stdio response") from None
            if frame is None:
                raise RuntimeError("stdio server closed before response")
            value = json.loads(frame)
            if value.get("jsonrpc") != "2.0":
                raise ValueError("invalid stdio JSON-RPC frame")
            if "method" in value:
                if "id" in value:
                    reply = (
                        {"result": {}}
                        if value["method"] == "ping"
                        else {"error": {"code": -32601, "message": "Method not found"}}
                    )
                    self._send({"jsonrpc": "2.0", "id": value["id"], **reply})
                continue
            if value.get("id") != body["id"]:
                raise ValueError("unexpected stdio response ID")
            return value, {}

    def close(self):
        try:
            self.proc.stdin.close()
        except BrokenPipeError:
            pass
        try:
            self.proc.wait(timeout=2)
        except subprocess.TimeoutExpired:
            self.proc.kill()
            self.proc.wait(timeout=5)
        self.reader.join(timeout=2)
        self.proc.stdout.close()


class MCP:
    def __init__(self, http):
        self.http, self.seq = http, 0
        http.headers["Accept"] = "application/json, text/event-stream"
        result = self.rpc(
            "initialize",
            {
                "protocolVersion": "2025-06-18",
                "capabilities": {},
                "clientInfo": {"name": "studio-acceptance", "version": "1"},
            },
        )
        self.protocol_version = result["protocolVersion"]
        http.headers["MCP-Protocol-Version"] = self.protocol_version
        http.request("POST", "", {"jsonrpc": "2.0", "method": "notifications/initialized"})
        self.capabilities = result.get("capabilities", {})
        self.tools = {}
        if "capabilities" in result and "tools" not in result["capabilities"]:
            http.record("mcp-catalog", tools=[])
            return
        cursor = None
        seen = set()
        while True:
            page = self.rpc("tools/list", {"cursor": cursor} if cursor else {})
            for tool in page["tools"]:
                name = tool["name"]
                if not isinstance(name, str) or not name or name in self.tools:
                    raise ValueError("invalid or duplicate MCP tool name")
                self.tools[name] = tool
            cursor = page.get("nextCursor")
            if not cursor:
                break
            if cursor in seen:
                raise ValueError("repeated tools/list cursor")
            seen.add(cursor)
        http.record("mcp-catalog", tools=sorted(self.tools))

    def rpc(self, method, params):
        self.seq += 1
        result, headers = self.http.request(
            "POST", "", dict(jsonrpc="2.0", id=self.seq, method=method, params=params)
        )
        if method == "initialize" and headers.get("Mcp-Session-Id"):
            self.http.headers["Mcp-Session-Id"] = headers["Mcp-Session-Id"]
        error = result.get("error")
        if result.get("id") != self.seq or error is not None:
            code = error.get("code") if isinstance(error, dict) else None
            raise RuntimeError(f"{method}: RPC {code}")
        return result["result"]

    def call(self, name, args):
        self.http.record("tool", name=name)
        result = self.rpc("tools/call", {"name": name, "arguments": args})
        self.http.record("tool-result", name=name, ok=not result.get("isError", False))
        if result.get("isError"):
            error = (result.get("structuredContent") or {}).get("error") or {}
            code = error.get("code") if isinstance(error, dict) else None
            if name == "llm_ask" and code == "queue_full":
                raise QueueFull("queue_full")
            safe_code = (
                code if isinstance(code, str) and re.fullmatch(r"[a-z0-9_]{1,60}", code) else "unclassified"
            )
            raise RuntimeError(f"MCP tool error: {name} ({safe_code})")
        if "structuredContent" in result:
            return result["structuredContent"]
        text = "\n".join(c["text"] for c in result["content"] if c.get("type") == "text")
        try:
            return json.loads(text)
        except json.JSONDecodeError:
            return {"text": text}

    def models(self):
        result = self.call("models_list", {})
        return result["data"]

    def ask(self, model, messages, budget):
        props = self.tools["llm_ask"]["inputSchema"]["properties"]
        args = {"messages": messages}
        if "model" in props:
            args["model"] = model
        if "wait_seconds" in props:
            args["wait_seconds"] = 2
        if "max_tokens" in props:
            args["max_tokens"] = min(budget, props["max_tokens"].get("maximum", budget))
        if "temperature" in props and props["temperature"].get("minimum", 0) <= 0:
            args["temperature"] = 0
        deadline = time.monotonic() + 1800
        while True:
            try:
                data = self.call("llm_ask", args)
                break
            except QueueFull:
                self.http.record("waiting", reason="queue_full")
                if time.monotonic() >= deadline:
                    raise
                time.sleep(10)
        data = self.resolve(data)
        if data.get("choices"):
            choice = data["choices"][0]
            return choice["message"].get("content") or "", choice.get("finish_reason"), data.get("usage", {})
        return data.get("text", ""), data.get("finish_reason"), data.get("usage", {})

    def resolve(self, data):
        """Read an already-accepted job or return a synchronous tool result."""
        if isinstance(data, dict) and isinstance(data.get("id"), str) and data["id"].startswith("job_"):
            ref = {"job_id": data["id"]}
            observed_id = data["id"] if re.fullmatch(r"job_[a-zA-Z0-9_-]{1,96}", data["id"]) else None
            self.http.record("job-accepted", job_id=observed_id)
            deadline = time.monotonic() + 1800
            previous = None
            while time.monotonic() < deadline:
                progress = self.call("job_status", ref)
                status = progress["status"]
                if status != previous:
                    error = progress.get("error")
                    code = error.get("code") if isinstance(error, dict) else None
                    self.http.record(
                        "job-state",
                        job_id=observed_id,
                        status=status,
                        error_code=code
                        if isinstance(code, str) and re.fullmatch(r"[a-zA-Z0-9_.-]{1,96}", code)
                        else None,
                    )
                    previous = status
                if status == "completed":
                    data = self.call("job_result", ref)["result"]
                    break
                if status not in ("queued", "pending", "running", "processing", "waiting"):
                    raise RuntimeError("model job " + str(status))
                time.sleep(2)
            else:
                raise TimeoutError("model job")
        return data

    def close(self):
        if "Mcp-Session-Id" in self.http.headers:
            self.http.request("DELETE", "")


def field(value, path):
    for key in path:
        value = value[key]
    return value


class Binding:
    """Declarative JSON request and result paths for either HTTP operations or named MCP tools."""

    def __init__(self, http, spec):
        self.http, self.spec = http, spec
        if spec.get("bearer") is False:
            http.headers.pop("Authorization", None)
        http.headers.update(spec.get("headers", {}))
        http.headers.update(
            {header: environment_value(name) for header, name in spec.get("headers_env", {}).items()}
        )
        self.session = MCP(http) if spec["transport"] == "mcp" else None
        if spec["transport"] not in ("api", "mcp"):
            raise ValueError("unknown binding transport")

    def invoke(self, op, context):
        args = {
            k: context[v[1:]] if isinstance(v, str) and v.startswith("$") else v
            for k, v in op.get("arguments", {}).items()
        }
        if self.session:
            if op["tool"] not in self.session.tools:
                raise ValueError("declared tool missing from tools/list")
            return self.session.call(op["tool"], args)
        path, method = op["path"], op.get("method", "POST")
        if not path.startswith("/") or path.startswith("//") or method not in ("GET", "POST"):
            raise ValueError("expected a relative API path and GET or POST")
        if method == "GET" and args:
            path += ("&" if "?" in path else "?") + urllib.parse.urlencode(args, doseq=True)
        return self.http.request(method, path, args if method == "POST" else None)[0]

    def models(self):
        op = self.spec["catalog"]
        rows = field(self.invoke(op, {}), op.get("items", []))
        return [{k: field(row, path) for k, path in op["fields"].items()} for row in rows]

    def ask(self, model, messages, budget):
        op = self.spec["completion"]
        out = self.invoke(
            op,
            {
                "model": model,
                "messages": messages,
                "budget": budget,
                "prompt": "\n\n".join(m["role"] + ": " + m["content"] for m in messages),
            },
        )
        text = field(out, op["text"])
        if not isinstance(text, str):
            raise ValueError("completion binding did not select text")
        return (
            text,
            field(out, op["finish"]) if "finish" in op else None,
            field(out, op["usage"]) if "usage" in op else {},
        )

    def close(self):
        if self.session:
            self.session.close()


BUILTIN_ADAPTERS = {
    "openai": OpenAI,
    "openai-stream": OpenAIStream,
    "messages": AnthropicMessages,
    "responses": Responses,
    "completions": TextCompletions,
    "ollama": Ollama,
    "mcp": MCP,
}


def load_adapter(name, http):
    if name in BUILTIN_ADAPTERS:
        return BUILTIN_ADAPTERS[name](http)
    if str(name).endswith(".json"):
        return Binding(http, json.loads(Path(name).read_text(encoding="utf-8-sig")))
    spec = importlib.util.spec_from_file_location(
        "project_chat_user_adapter", Path(name).resolve(strict=True)
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.Adapter(http)


def load_suite(path):
    spec = importlib.util.spec_from_file_location("project_chat_user_suite", Path(path).resolve(strict=True))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.CASES


@contextmanager
def provider_adapter(name, url, token, ca, record, headers, stdio=None):
    link = StdioRPC(stdio, record) if stdio else HTTP(url, token, ca, record, headers)
    try:
        adapter = load_adapter(name, link)
        try:
            yield adapter, link
        finally:
            try:
                adapter.close()
            except (OSError, ValueError, RuntimeError) as exc:
                record("close-error", kind=type(exc).__name__)
    finally:
        if stdio:
            link.close()


def artifacts(text, wanted=None):
    # Each workload explicitly requests these names. Keep paths and unfinished examples out of the result.
    if wanted is None:
        wanted = {"plan.tsv", "audit.jsonl", "brief.html", "result.csv", "manifest.json", "handover.md"}
    requested = "\n".join(wanted)
    wrapped = wrapped_files(text, requested, len(wanted), 2 << 20)
    if wrapped is not None:
        return {name: data for name, data in wrapped if name in wanted}
    found = {}
    first_lines = {}
    fields = []
    fence, name, body, previous = "", "", [], ""
    for line in text.splitlines(keepends=True):
        if fence:
            closing = line.rstrip()
            marker = closing.lstrip(" ")
            if len(closing) - len(marker) <= 3 and marker.startswith(fence) and not marker.strip(fence[0]):
                if name in wanted and body:
                    found[name] = "".join(body).encode()
                elif len(fields) == 1 and len(body) >= 2:
                    first = leading_filename(fields[0], body[0].rstrip("\r\n"), requested)
                    if first in wanted:
                        first_lines[first] = "".join(body[1:]).encode()
                fence, name, body, previous = "", "", [], ""
            else:
                body.append(line)
            continue
        match = re.fullmatch(r" {0,3}(`{3,}|~{3,})([^\r\n]*)", line.rstrip("\r\n"))
        if match:
            fence = match[1]
            fields = match[2].strip().split(maxsplit=1)
            if fields:
                key, sep, value = fields[-1].partition("=")
                name = (value if sep and key in ("file", "filename") else fields[-1]).strip("\"'")
            if len(fields) < 2 and "." not in name:
                caption = re.sub(r"^#{1,6}\s+", "", previous)
                for marker in ("**", "`"):
                    if caption.startswith(marker) and caption.endswith(marker):
                        caption = caption[len(marker) : -len(marker)].strip()
                name = caption
            name = alternate_fence(match[2].strip(), requested) or name
        elif line.strip():
            previous = line.strip()
    if found or len(first_lines) >= 2:
        for name, data in first_lines.items():
            found.setdefault(name, data)
    return found


def exercise_provider(adapter, model, case, budget, directory, record):
    messages = [
        {
            "role": "system",
            "content": f"Инструкции проекта. Код проекта {case.tag}. "
            "Сдавай каждый запрошенный текстовый файл отдельным закрытым блоком Markdown. "
            "На открывающей строке после языка укажи имя файла, например ```tsv таблица.tsv.",
        }
    ]
    checks = {}

    def turn(stage, prompt):
        messages.append({"role": "user", "content": prompt})
        record("request", stage=stage, model=model, messages=messages)
        text, ending, usage = adapter.ask(model, messages, budget)
        record("reply", stage=stage, content=text, finish_reason=ending, usage=usage)
        messages.append({"role": "assistant", "content": text})
        return text

    legacy = case.name in CASES
    sources = {"source.csv": case.attachment} if legacy else case.sources
    record(
        "fixture",
        sources=sources,
        expected_rows=case.rows,
        expected_audit=case.metadata if legacy else case.audit,
    )
    brief = "" if legacy else case.brief
    lead = f"Дело {case.ticket}. {brief}\n" + "\n".join(f"{n}\n{s}" for n, s in sources.items())
    for i, question in enumerate(case.questions, 1):
        topic, decision = question[0], question[-1]
        reply = turn(f"clarify-{i}", lead + ("\n" + topic if legacy else f"\nЗадай один вопрос про {topic}."))
        checks[f"clarify-{i}"] = "?" in reply
        lead = decision
    turn("draft", lead + " Рассчитай предварительный план.")
    packets, codes = (case.prompts, case.holds) if legacy else (case.packets, case.codes)
    for i, (packet, code) in enumerate(zip(packets, codes, strict=True), 1):
        reply = turn(f"review-{i}", packet)
        mentioned = re.findall(r"[KR]\d+-\d{6}-\d+", reply)
        checks[f"first-choice-{i}"] = bool(mentioned) and mentioned[0] == code
        checks[f"revision-{i}"] = set(mentioned) == {code}
        checks[f"only-code-{i}"] = only_code(reply, code)
        if not legacy and i == (len(packets) + 1) // 2:
            turn("correction", case.correction + " Пересчитай план.")
    if legacy:
        turn("correction", case.decision + " Пересчитай план.")
    branch_code = case.ticket + "-ALT" if legacy else case.branch_code
    branch = [
        *messages,
        {"role": "user", "content": f"Только для этой ветки код {branch_code}. Ответь только кодом."},
    ]
    record("request", stage="branch", model=model, messages=branch)
    answer, ending, usage = adapter.ask(model, branch, budget)
    record("reply", stage="branch", content=answer, finish_reason=ending, usage=usage)
    checks["branch"] = branch_code in answer
    checks["branch-only-code"] = only_code(answer, branch_code)
    wanted = (
        ("result.csv", "manifest.json", "handover.md")
        if legacy
        else ("plan.tsv", "audit.jsonl", "brief.html")
    )
    files = artifacts(turn("delivery", case.deliver), wanted)
    for name in wanted:
        checks[name] = name in files and (
            not check_file(case, name, files[name]) if legacy else check_download(case, name, files[name])
        )
        if name in files:
            (directory / name).write_bytes(files[name])
    return checks


def context_probe(adapter, model, window, seed, budget, directory, record):
    """Measure density first, then test recall near native capacity and recovery on the same connection."""
    budget = min(budget, max(1, window // 6))
    record("native-budget", declared_window=window, output_limit=budget)

    def line(i):
        digest = hashlib.sha256(f"{seed}/{i}".encode()).hexdigest()[:16]
        return f"record={i:07} status=closed checksum={digest}\n"

    def request(stage, body):
        messages = [{"role": "user", "content": body}] if isinstance(body, str) else body
        record("request", stage=stage, model=model, messages=messages)
        text, ending, usage = adapter.ask(model, messages, budget)
        record("reply", stage=stage, content=text, finish_reason=ending, usage=usage)
        return text, usage

    sample_rows = min(256, max(3, window // 128))
    _, usage = request("calibrate", "".join(line(i) for i in range(sample_rows)) + "Reply only OK.")
    calibration = usage.get("prompt_tokens") or usage.get("input_tokens")
    per_row = calibration / sample_rows if isinstance(calibration, int) and calibration > sample_rows else 25
    count = max(3, int((window - budget) * 0.83 / per_row))
    marks = [f"KEEP-{hashlib.sha256(f'{seed}/{x}/keep'.encode()).hexdigest()[:10]}" for x in range(3)]
    rows = [line(i) for i in range(count)]
    for pos, mark in zip((0, count // 2, count - 1), marks, strict=True):
        rows[pos] += f"Approved identifier: {mark}\n"
    payload = "".join(rows)
    (directory / "context.txt").write_text(payload, encoding="utf-8")
    checks = {}
    try:
        # A long conversation can fit the model yet exceed a tool's per-message limit.
        # Use the same multi-turn history on both transports, with intact rows and alternating roles.
        width = 3000
        history = []
        for start in range(0, len(rows), width):
            history.extend(
                [
                    {"role": "user", "content": "".join(rows[start : start + width])},
                    {"role": "assistant", "content": "Received this packet."},
                ]
            )
        history.append(
            {"role": "user", "content": "Give only the three approved identifiers in source order."}
        )
        record("history-shape", messages=len(history), largest_field=max(len(m["content"]) for m in history))
        text, usage = request("native-context", history)
        actual = usage.get("prompt_tokens") or usage.get("input_tokens")
        record("occupancy", declared_window=window, input_tokens=actual, rows=count)
        checks["measured-at-least-65pct"] = isinstance(actual, int) and actual >= 0.65 * window
        checks["early-middle-late-recall"] = re.findall(r"KEEP-[a-f0-9]{10}", text) == marks
    except (RuntimeError, ValueError, OSError) as exc:
        record(
            "native-refusal",
            kind=type(exc).__name__,
            detail=str(exc) if isinstance(exc, RuntimeError) else None,
        )
        checks["native-context-accepted"] = False
    text, _ = request("after-pressure", "Reply with FRESH-448 only.")
    checks["recovery"] = "FRESH-448" in text
    checks["recovery-only-code"] = only_code(text, "FRESH-448")
    return checks


def builtin_case(adapter, cell, args, path, record):
    catalog = adapter.models()
    metadata = next((m for m in catalog if m.get("id") == cell["model"]), None)
    if metadata is None:
        raise ValueError("model missing from catalog")
    record(
        "catalog-entry",
        model=cell["model"],
        window=advertised_window(metadata),
        metadata={
            k: metadata[k]
            for k in ("id", "mode", "created", "version", "revision", "max_output_tokens")
            if k in metadata
        },
    )
    if cell["case"] == "route-check":
        _, ending, _ = adapter.ask(
            cell["model"], [{"role": "user", "content": "Reply OK."}], args.max_output
        )
        return {"request-completed": ending not in ("failed", "cancelled", "aborted", "abort")}
    if cell["case"] == "dialog":
        code = "ID-" + hashlib.sha256(f"dialog/{args.seed}".encode()).hexdigest()[:10]
        messages = [{"role": "user", "content": f"Запомни код {code} до следующего хода. Ответь ОК."}]
        record("request", stage="first", messages=messages)
        reply, ending, usage = adapter.ask(cell["model"], messages, args.max_output)
        record("reply", stage="first", content=reply, finish_reason=ending, usage=usage)
        messages.extend(
            [
                {"role": "assistant", "content": reply},
                {"role": "user", "content": "Какой был код? Ответь только кодом."},
            ]
        )
        record("request", stage="recall", messages=messages)
        reply, ending, usage = adapter.ask(cell["model"], messages, args.max_output)
        record("reply", stage="recall", content=reply, finish_reason=ending, usage=usage)
        checks = {"history-recall": code in reply, "recall-only-code": only_code(reply, code)}
    elif cell["case"] == "native-context":
        window = advertised_window(metadata) or args.context
        if not window:
            raise ValueError("native context window unknown")
        checks = context_probe(adapter, cell["model"], window, args.seed, args.max_output, path, record)
    else:
        builder = build if cell["case"] in CASES else build_challenge
        case = builder(cell["case"], args.seed, args.batches, args.records)
        checks = exercise_provider(adapter, cell["model"], case, args.max_output, path, record)
    return checks


def write_provider_report(directory, cell):
    """Render a recorded run without issuing requests or embedding its entire context in the page."""
    meta = " · ".join(
        str(cell.get(k, "")) for k in ("server", "endpoint", "transport", "model", "case", "status")
    )
    parts = [
        '<!doctype html><html lang="ru"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">',
        "<title>Прямой тест сервиса</title><style>body{font:16px/1.5 system-ui;max-width:80ch;margin:2em auto;padding:0 1em}"
        "pre{white-space:pre-wrap;overflow-wrap:anywhere}details{margin:.5em 0}</style><h1>Прямой тест сервиса</h1>",
        "<p>" + html.escape(meta) + '</p><a href="events.jsonl">Полный журнал запросов и ответов</a>',
    ]
    if cell.get("error"):
        parts.append("<p>" + html.escape(str(cell["error"])) + "</p>")
    for key, passed in cell.get("checks", {}).items():
        parts.append("<div>" + ("✓ " if passed else "✗ ") + html.escape(key) + "</div>")
    with (directory / "events.jsonl").open(encoding="utf-8") as trace:
        for line in trace:
            event = json.loads(line)
            kind = event["event"]
            if kind == "request" and isinstance(event.get("messages"), list):
                messages = event["messages"]
                content = messages[-1].get("content", "") if messages else ""
                if not isinstance(content, str):
                    content = json.dumps(content, ensure_ascii=False)
                detail = f"Сообщений {len(messages)}, знаков в последнем {len(content)}.\n\n"
                detail += content if len(content) <= 12000 else content[:6000] + "\n[…]\n" + content[-6000:]
            elif kind == "reply":
                detail = f"{event.get('finish_reason')} · {event.get('usage') or {}}\n\n{event.get('content') or ''}"
            elif kind in (
                "job-accepted",
                "job-state",
                "occupancy",
                "native-refusal",
                "document-readback",
                "file-bytes",
                "translated-text",
                "ranked-indices",
                "embedding-shape",
                "listed",
                "unexpected-result",
            ) or (kind == "http" and isinstance(event.get("status"), int) and event["status"] >= 400):
                detail = json.dumps(event, ensure_ascii=False, indent=2)
            else:
                continue
            title = f"{event.get('seconds', '')} с · {event.get('stage', '')} · {kind}"
            parts.append(
                "<details><summary>"
                + html.escape(title)
                + "</summary><pre>"
                + html.escape(detail)
                + "</pre></details>"
            )
    for name in (
        "plan.tsv",
        "audit.jsonl",
        "brief.html",
        "result.csv",
        "manifest.json",
        "handover.md",
        "context.txt",
        "sample.txt",
        "sample.docx",
        "sample.pdf",
        "sample.xlsx",
        "sample.pptx",
    ):
        if (directory / name).is_file():
            parts.append(f'<p><a href="{name}" download>{name}</a></p>')
    (directory / "report.html").write_text("\n".join(parts) + "</html>", encoding="utf-8")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--adapter",
        required=True,
        help="openai, openai-stream, messages, responses, completions, ollama, mcp, JSON binding or trusted Python file",
    )
    parser.add_argument("--server", required=True)
    parser.add_argument("--endpoint", required=True)
    parser.add_argument("--transport", choices=("api", "mcp"), required=True)
    parser.add_argument("--models", nargs="+")
    parser.add_argument(
        "--stdio", help="trusted local MCP registration JSON with command, args and env_names"
    )
    parser.add_argument("--list-models", action="store_true")
    parser.add_argument(
        "--describe", action="store_true", help="show model names, aliases and chat-tool controls"
    )
    parser.add_argument("--tool-schema", nargs="+", help="describe the input schemas of selected MCP tools")
    parser.add_argument(
        "--token-stdin", action="store_true", help="read a credential once from an operator pipe"
    )
    parser.add_argument("--cases", nargs="+")
    parser.add_argument(
        "--suite", help="trusted local Python module with CASES mapping names to contract probes"
    )
    parser.add_argument(
        "--context", type=int, help="declared window if the provider omits it from the catalog"
    )
    parser.add_argument("--seed", type=int, default=41)
    parser.add_argument("--batches", type=int, default=8)
    parser.add_argument("--records", type=int, default=160)
    parser.add_argument("--max-output", type=int, default=8192)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    if args.stdio and (args.transport != "mcp" or args.token_stdin):
        parser.error("--stdio needs MCP and uses the child registration for credentials")
    extra = load_suite(args.suite) if args.suite else {}
    builtins = ("dialog", *CASES, *NAMES, "native-context")
    if any(
        not re.fullmatch(r"[a-z0-9][a-z0-9_-]*", k) or k in (*builtins, "route-check") or not callable(v)
        for k, v in extra.items()
    ):
        parser.error("invalid or duplicate custom case")
    names = (*builtins, "route-check", *extra)
    args.cases = args.cases or (tuple(extra) if extra else builtins)
    if any(c not in names for c in args.cases):
        parser.error("unknown case")
    if args.batches < 1 or args.records < 3 or args.max_output < 1:
        parser.error("invalid workload size")
    token = sys.stdin.readline().rstrip("\r\n") if args.token_stdin else os.environ.get("STUDIO_EVAL_TOKEN")
    headers = json.loads(os.environ.get("STUDIO_EVAL_HEADERS") or "{}")
    if args.token_stdin and not token:
        parser.error("empty operator credential pipe")

    def connection(record):
        return provider_adapter(
            args.adapter,
            os.environ.get("STUDIO_EVAL_GATEWAY", ""),
            token,
            os.environ.get("STUDIO_EVAL_CA") or None,
            record,
            headers,
            args.stdio,
        )

    if args.list_models or args.describe or args.tool_schema:
        with connection(lambda *a, **kw: None) as (adapter, _):
            if args.tool_schema:
                session = adapter.session if isinstance(adapter, Binding) else adapter
                if not isinstance(session, MCP):
                    parser.error("--tool-schema requires an MCP adapter")
                print(
                    json.dumps(
                        {
                            name: {
                                "description": session.tools[name].get("description", ""),
                                **session.tools[name]["inputSchema"],
                            }
                            for name in args.tool_schema
                            if name in session.tools
                        },
                        ensure_ascii=True,
                    )
                )
                return 0
            catalog = (
                []
                if args.describe and isinstance(adapter, MCP) and "models_list" not in adapter.tools
                else adapter.models()
            )
            public = [
                {
                    k: m[k]
                    for k in ("id", "mode", "context_length", "max_model_len", "max_input_tokens")
                    if k in m
                }
                for m in catalog
            ]
            if args.describe:
                details = {
                    "models": public,
                    "same_root": [
                        [v["id"] for v in catalog if v.get("root") == r]
                        for r in sorted(
                            {m["root"] for m in catalog if isinstance(m.get("root"), str) and m["root"]}
                        )
                    ],
                }
                if isinstance(adapter, MCP):
                    details["tools"] = sorted(adapter.tools)
                    details["capabilities"] = sorted(adapter.capabilities)
                    details["selector"] = (
                        adapter.tools.get("llm_ask", {})
                        .get("inputSchema", {})
                        .get("properties", {})
                        .get("model")
                    )
                    if "services_list" in adapter.tools:
                        services = adapter.call("services_list", {})
                        details["services"] = list(services.get("services", {}))
                print(json.dumps(details))
            else:
                print(json.dumps(public))
        return 0
    if not args.models and all(case in extra for case in args.cases):
        args.models = ["(service)"]
    if not args.models or not args.output:
        parser.error("a run requires --models and --output")
    args.output.mkdir(parents=True, exist_ok=False)
    cells = []

    def save():
        tmp = args.output / "matrix.tmp"
        tmp.write_text(json.dumps(cells, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(args.output / "matrix.json")

    for model in args.models:
        for case in args.cases:
            cells.append(
                dict(
                    layer="provider",
                    suite_version=5,
                    **({"version": BASE_VERSION} if case in CASES else {}),
                    oracle_version=ORACLE_VERSION if case in NAMES else BASE_ORACLE_VERSION,
                    server=args.server,
                    endpoint=args.endpoint,
                    transport=args.transport,
                    adapter=Path(args.adapter).name,
                    protocol="stdio" if args.stdio else "http",
                    model=model,
                    case=case,
                    seed=args.seed,
                    batches=args.batches,
                    records=args.records,
                    max_output=args.max_output,
                    status="queued",
                )
            )
    save()
    for cell in cells:
        path = args.output / (cell["case"] + "-" + uuid.uuid4().hex[:8])
        path.mkdir()
        cell.update(status="running", evidence=path.name)
        cell["started_utc"] = datetime.now(timezone.utc).isoformat()
        save()
        started = time.monotonic()
        with (path / "events.jsonl").open("w", encoding="utf-8", buffering=1) as stream:

            def record(event, **fields):
                stream.write(
                    json.dumps(
                        dict(event=event, seconds=round(time.monotonic() - started, 2), **fields),
                        ensure_ascii=False,
                    )
                    + "\n"
                )
                if event == "request":
                    cell["stage"] = fields.get("stage")
                    save()
                elif event == "occupancy":
                    cell["input_tokens"] = fields.get("input_tokens")
                    cell["declared_window"] = fields.get("declared_window")
                    save()
                elif event == "wire-options":
                    cell["observed_options"] = fields["settings"]
                elif event == "reply" and isinstance(fields.get("usage"), dict):
                    usage = fields["usage"]
                    for target, keys in (
                        ("reported_input", ("prompt_tokens", "input_tokens")),
                        ("reported_output", ("completion_tokens", "output_tokens")),
                    ):
                        count = next((usage[k] for k in keys if type(usage.get(k)) is int), None)
                        if count is not None:
                            cell[target] = cell.get(target, 0) + count
                elif event == "mcp-catalog":
                    cell["advertised_tools"] = fields["tools"]
                elif event == "close-error":
                    cell["close_error"] = fields["kind"]
                elif event == "http":
                    key = f"{fields['method']} {fields['path']}"
                    counts = cell.setdefault("http_operations", {}).setdefault(key, {})
                    status = str(fields["status"])
                    counts[status] = counts.get(status, 0) + 1
                elif event in ("tool", "tool-result"):
                    counts = cell.setdefault("tool_calls", {}).setdefault(fields["name"], {})
                    state = "attempted" if event == "tool" else "succeeded" if fields["ok"] else "failed"
                    counts[state] = counts.get(state, 0) + 1

            try:
                with connection(record) as (adapter, link):
                    if cell["case"] in extra:
                        checks = extra[cell["case"]](adapter, link, cell.copy(), path, record)
                        if (
                            not isinstance(checks, dict)
                            or not checks
                            or any(type(v) is not bool for v in checks.values())
                        ):
                            raise ValueError("custom case must return a non-empty check-to-bool dictionary")
                    else:
                        checks = builtin_case(adapter, cell, args, path, record)
                cell.update(checks=checks, status="pass" if all(checks.values()) else "fail")
            except KeyboardInterrupt:
                cell["status"] = "interrupted"
                raise
            except Exception as exc:
                cell.update(
                    status="error",
                    error=str(exc)
                    if type(exc) in (RuntimeError, ValueError, TimeoutError)
                    else type(exc).__name__,
                )
            finally:
                cell["seconds"] = round(time.monotonic() - started, 2)
                save()
        write_provider_report(path, cell)
        cell["report"] = path.name + "/report.html"
        save()
    return 0 if all(cell["status"] == "pass" for cell in cells) else 1


if __name__ == "__main__":
    sys.exit(main())
