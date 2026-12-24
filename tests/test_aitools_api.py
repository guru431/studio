"""MCP handshake and real in-process file round trips with dummy session data."""
import base64
from io import BytesIO
import json
import sys
from types import SimpleNamespace

from test_documents import pdf
from test_studio_tools import signin_as, TOOLS
from tools import aitools_cli


def test_file_catalogue_is_disabled_by_default_and_obeys_the_session(studio, monkeypatch):
    url = TOOLS+"/mcp"
    body = {"jsonrpc": "2.0", "id": 1, "method": "initialize"}
    monkeypatch.delenv("STUDIO_AITOOLS_MCP", raising=False)
    assert studio.c.post(url, json=body).status_code == 401
    signin_as(studio)
    assert studio.c.post(url, json=body).status_code == 404
    monkeypatch.setenv("STUDIO_AITOOLS_MCP", "1")
    assert studio.c.post(url, json=body, headers={"origin": "https://other.example.test"}).status_code == 403
    assert studio.c.post(url, json=body, headers={"x-studio-csrf": "invalid"}).status_code == 403
    assert studio.c.post(url, json=body).json()["result"]["protocolVersion"] == "2025-06-18"
    assert studio.c.post(url, json={"jsonrpc": "2.0", "method": "notifications/initialized"}).status_code == 202
    tools = studio.c.post(url, json=dict(body, method="tools/list")).json()["result"]["tools"]
    names = {tool["name"] for tool in tools}
    assert len(names) == 27 and {"create_docx", "pdf_info"} <= names
    assert not names.intersection({"youtube_cookies", "run_python", "list_files", "kb_file"})
    def call(name, filename, data):
        params = {"name": name, "arguments": {"files": [{"name": filename, "data": base64.b64encode(data).decode()}]}}
        return studio.c.post(url, json=dict(body, method="tools/call", params=params)).json()
    assert call("run_python", "main.py", b"pass")["error"]["code"] == -32602
    assert call("read_document", "../private.txt", b"body")["error"]["code"] == -32602
    result = call("pdf_info", "input.pdf", pdf("Example"))["result"]
    assert json.loads(result["content"][0]["text"])["pages"] == 1
    result = call("create_docx", "input.txt", b"Example")["result"]
    doc, = json.loads(result["content"][0]["text"])["files"]
    assert doc["name"] == "document.docx" and base64.b64decode(doc["data"]).startswith(b"PK")


def test_stdio_roundtrip_has_one_response_per_id_no_banner(studio, monkeypatch):
    signin_as(studio)
    for k, v in {"STUDIO_ORIGIN": "https://studio.example.test", "STUDIO_SESSION": "test-session",
                 "STUDIO_CSRF": "test-csrf", "STUDIO_AITOOLS_MCP": "1"}.items():
        monkeypatch.setenv(k, v)

    class Loopback:
        def __init__(self, host, port, timeout):
            assert host == "studio.example.test" and port == 443
        def request(self, method, url, body, headers):
            assert method == "POST" and url == TOOLS+"/mcp"
            assert headers["Cookie"] == "__Host-studio_sid=test-session" and headers["X-Studio-CSRF"] == "test-csrf"
            self.response = studio.c.post(url, json=json.loads(body))
            self.status = self.response.status_code
        def getresponse(self):
            return self
        def read(self, size):
            return self.response.content
        def close(self):
            pass

    monkeypatch.setattr(aitools_cli.http.client, "HTTPSConnection", Loopback)
    lines = [{"jsonrpc": "2.0", "id": 1, "method": "initialize"},
             {"jsonrpc": "2.0", "method": "notifications/initialized"},
             {"jsonrpc": "2.0", "id": 2, "method": "prompts/list"}]
    src = BytesIO(b"".join(json.dumps(msg).encode()+b"\n" for msg in lines))
    dst = BytesIO()
    monkeypatch.setattr(aitools_cli, "sys", SimpleNamespace(stdin=SimpleNamespace(buffer=src),
                        stdout=SimpleNamespace(buffer=dst)))
    monkeypatch.setattr(sys, "argv", ["aitools_cli.py", "stdio"])
    aitools_cli.main()
    init, prompts = [json.loads(line) for line in dst.getvalue().splitlines()]
    assert init["id"] == 1 and prompts["id"] == 2 and prompts["result"]["prompts"]
    assert b"test-session" not in dst.getvalue() and b"test-csrf" not in dst.getvalue()
