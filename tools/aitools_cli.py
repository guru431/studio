"""Studio file tools over authenticated HTTPS. Run directly as a CLI or a stdio MCP adapter."""
import argparse
import http.client
import json
import os
import sys
from urllib.parse import urlsplit


def invoke(payload):
    base = urlsplit(os.environ["STUDIO_ORIGIN"])
    if (base.scheme != "https" or not base.hostname or base.username is not None or base.path not in ("", "/")
            or base.query or base.fragment):
        raise ValueError()
    client = http.client.HTTPSConnection(base.hostname, base.port or 443, timeout=180)
    try:
        client.request("POST", "/api/my-files/tools/mcp", body=json.dumps(payload, ensure_ascii=False).encode(), headers={
            "Content-Type": "application/json", "Accept": "application/json, text/event-stream",
            "Cookie": "__Host-studio_sid=" + os.environ["STUDIO_SESSION"],
            "X-Studio-CSRF": os.environ["STUDIO_CSRF"]})
        response = client.getresponse()
        if response.status == 202:
            return None
        if response.status != 200:
            raise ValueError()
        return json.loads(response.read(90 << 20))
    finally:
        client.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("list", "call", "prompts", "stdio"))
    parser.add_argument("name", nargs="?")
    args = parser.parse_args()
    output = sys.stdout.buffer

    def emit(value):
        output.write(json.dumps(value, ensure_ascii=False).encode() + b"\n")
        output.flush()

    if args.action == "stdio":
        for line in sys.stdin.buffer:
            request = {}
            try:
                request = json.loads(line)
                response = invoke(request)
                if response is not None:
                    emit(response)
            except (OSError, KeyError, ValueError, RecursionError, http.client.HTTPException):
                if isinstance(request, dict) and "id" in request:
                    emit({"jsonrpc": "2.0", "id": request["id"],
                          "error": {"code": -32000, "message": "Studio request failed. Check session and server."}})
        return
    params = {}
    if args.action == "call":
        if not args.name:
            parser.error("specify tool name and supply JSON arguments on stdin")
        method = "tools/call"
        params = {"name": args.name, "arguments": json.load(sys.stdin.buffer)}
    elif args.action == "prompts":
        method = "prompts/list"
        if args.name:
            method, params = "prompts/get", {"name": args.name}
    else:
        method = "tools/list"
    result = invoke({"jsonrpc": "2.0", "id": 1, "method": method, "params": params})
    emit(result)
    if "error" in result or result["result"].get("isError"):
        raise SystemExit(1)


if __name__ == "__main__":
    try:
        main()
    except (OSError, KeyError, ValueError, RecursionError, http.client.HTTPException):
        raise SystemExit("Studio request failed. Check HTTPS origin, session and CSRF token.") from None
