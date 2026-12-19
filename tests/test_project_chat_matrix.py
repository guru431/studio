import json
import sys
from pathlib import Path

import pytest

from project_chat_challenges import NAMES, build_challenge, check_download
from tools import project_chat_matrix as matrix
from tools.project_chat_provider import Binding, artifacts, load_adapter, sse_data, write_provider_report
from tools.project_chat_provider import main as provider_main
from tools.project_chat_service_cases import document_roundtrip


def test_stdio_missing_command_reports_configuration_error(tmp_path):
    from tools.project_chat_provider import StdioRPC

    registration = tmp_path / "registration.json"
    registration.write_text("{}", encoding="utf-8")
    with pytest.raises(ValueError, match="stdio command"):
        StdioRPC(registration, None)


def test_stdio_missing_a_registered_environment_variable_reports_its_name(tmp_path, monkeypatch):
    from tools.project_chat_provider import StdioRPC

    registration = tmp_path / "registration.json"
    registration.write_text(json.dumps({"command": sys.executable, "env_names": ["STUDIO_TEST_PROVIDER_TOKEN"]}),
                            encoding="utf-8")
    monkeypatch.delenv("STUDIO_TEST_PROVIDER_TOKEN", raising=False)
    with pytest.raises(ValueError, match="required environment variable is missing: STUDIO_TEST_PROVIDER_TOKEN"):
        StdioRPC(registration, None)


@pytest.mark.integration
def test_stdio_mcp_uses_real_pipes_and_only_registered_environment(tmp_path, monkeypatch):
    server = tmp_path / "stdio_server.py"
    server.write_text(
        """import json, os, sys
def send(obj):
    print(json.dumps(dict(jsonrpc="2.0", **obj)), flush=True)
for line in sys.stdin:
    request = json.loads(line)
    if "id" not in request:
        continue
    rpc = request["method"]
    if rpc == "initialize":
        result = {"protocolVersion": request["params"]["protocolVersion"]}
    elif rpc == "tools/list":
        send({"method":"notifications/message", "params":{"data":"ready"}})
        send({"method":"ping","id":"server-ping"})
        assert json.loads(sys.stdin.readline()) == {"jsonrpc":"2.0","id":"server-ping","result":{}}
        result = {"tools":[{"name":"models_list"},{"name":"inspect_revision"}]}
    elif request["params"]["name"] == "models_list":
        result = {"structuredContent":{"data":[{"id":"local","mode":"chat","context_length":8192}]}}
    else:
        assert request["params"]["name"] == "inspect_revision"
        result = {"structuredContent":{"rev":os.environ["EVAL_REV"],"scoped":"EVAL_UNRELATED" not in os.environ}}
    send({"id":request["id"], "result":result})
""",
        encoding="utf-8",
    )
    registration = tmp_path / "registration.json"
    registration.write_text(
        json.dumps({"command": sys.executable, "args": [str(server)], "env_names": ["EVAL_REV"]})
    )
    suite = tmp_path / "probe.py"
    suite.write_text(
        "def check(adapter, link, cell, directory, record):\n"
        "    return {'scoped-revision': adapter.call('inspect_revision', {}) == "
        "{'rev': 'v2', 'scoped': True}}\nCASES = {'revision': check}\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("EVAL_STDIO", str(registration))
    monkeypatch.setenv("EVAL_REV", "v2")
    monkeypatch.setenv("EVAL_UNRELATED", "must-not-reach-child")
    entries = matrix.inventory(
        [
            dict(
                server="local",
                id="pipes",
                layer="provider",
                transport="mcp",
                stdio_env="EVAL_STDIO",
                models=["local"],
                suite=str(suite),
                cases=["revision"],
            )
        ]
    )
    assert matrix.run_matrix(entries, ["revision"], tmp_path, {"local": False}, ["boundary"])
    (cell,) = json.loads((tmp_path / "matrix.json").read_text())["cells"]
    assert cell["status"] == "pass" and cell["checks"] == {"scoped-revision": True}
    assert cell["protocol"] == "stdio" and set(cell["advertised_tools"]) == {
        "models_list",
        "inspect_revision",
    }
    assert cell["tool_calls"] == {"inspect_revision": {"attempted": 1, "succeeded": 1}}
    entries[0]["models"] = ["(service)"]
    cells, _ = matrix.plan_matrix(
        entries, ["revision"], tmp_path, {"local": False}, ["boundary", "stress", "native"]
    )
    assert [(c["profile"], c["load"], c["status"]) for c in cells] == [("service", {}, "queued")]


@pytest.mark.parametrize("name", NAMES)
def test_extended_oracles_reject_stale_rows_and_unapproved_codes(name):
    case = build_challenge(name, 41, 3, 7)
    table = "\n".join("\t".join(row) for row in [case.columns, *case.rows]).encode()
    assert check_download(case, "plan.tsv", table)
    assert not check_download(case, "plan.tsv", table + b"\nwrong\t0")
    audit = "\n".join(json.dumps(row) for row in case.audit).encode()
    assert check_download(case, "audit.jsonl", audit)
    assert not check_download(case, "audit.jsonl", audit.replace(case.codes[0].encode(), b"draft"))
    assert all(f"{code};2;approved;" in packet for code, packet in zip(case.codes, case.packets, strict=True))


def test_any_server_may_register_multiple_independent_endpoints(tmp_path, monkeypatch):
    monkeypatch.delenv("EVAL_TEST_KEY", raising=False)
    base = dict(
        server="fourth",
        kind="openai",
        transport="api",
        url_env="EVAL_TEST_URL",
        token_env="EVAL_TEST_KEY",
        models=["same-model"],
    )
    entries = matrix.inventory([dict(base, id="one"), dict(base, id="two")])
    assert not matrix.run_matrix(entries, ["catalog"], tmp_path, {"fourth": True}, ["boundary"])
    cells = json.loads((tmp_path / "matrix.json").read_text())["cells"]
    assert [c["status"] for c in cells] == ["blocked"] * 3
    assert {c["endpoint"] for c in cells} == {"one", "two", ""}
    assert all("EVAL_TEST_KEY" in c["detail"] for c in cells if c["transport"] == "api")
    with pytest.raises(ValueError):
        matrix.inventory([dict(base, id="one", token="literal-secret")])
    huge = matrix.workload("native", 1_048_576)
    assert huge["max_tokens"] == 8192 and huge["records"] <= 1600 and huge["batches"] > 20


def test_html_brief_allows_a_supporting_table_but_rejects_conflicting_project_rows():
    case = build_challenge("budget", 41, 8, 160)

    def table(rows):
        return (
            "<table>"
            + "".join("<tr>" + "".join(f"<td>{v}</td>" for v in row) + "</tr>" for row in rows)
            + "</table>"
        )

    main = table([case.columns, *case.rows])
    support = table([["packet", "code"], ["1", case.codes[0]]])
    title = f"<h1>Дело {case.ticket}</h1>"
    assert check_download(case, "brief.html", (title + main + support).encode())
    conflict = table([case.columns, ["stale", "1", "99"]])
    assert not check_download(case, "brief.html", (title + main + conflict).encode())
    assert not check_download(case, "brief.html", (title + support).encode())


class FixtureHTTP:
    def __init__(self):
        self.headers, self.calls = {}, []

    def record(self, *args, **kw):
        pass

    def request(self, method, path, body=None):
        self.calls.append((method, path, body))
        if path:
            return (
                {"catalog": [{"name": "unusual"}]} if method == "GET" else {"answer": [{"value": "done"}]}
            ), {}
        rpc, params = body["method"], body.get("params", {})
        if rpc == "notifications/initialized":
            return {}, {}
        if rpc == "initialize":
            data = {"protocolVersion": "2025-06-18"}
        elif rpc == "tools/list":
            data = {"tools": [{"name": "my_models"}, {"name": "my_generate"}]}
        else:
            value = (
                {"catalog": [{"name": "unusual"}]}
                if params["name"] == "my_models"
                else {"answer": [{"value": "done"}]}
            )
            data = {"structuredContent": value}
        return {"jsonrpc": "2.0", "id": body["id"], "result": data}, {}


def test_resource_only_mcp_discovery_reads_all_advertised_pages_without_a_model():
    from tools.project_chat_mcp_contracts import discovery

    link = FixtureHTTP()
    methods = []

    def request(method, path, body):
        rpc, params = body["method"], body.get("params", {})
        methods.append(rpc)
        if rpc == "notifications/initialized":
            return {}, {}
        if rpc == "initialize":
            value = {"protocolVersion": "2025-06-18", "capabilities": {"resources": {}, "prompts": {}}}
        elif rpc == "resources/list":
            value = (
                {"resources": [{"uri": "example://first"}], "nextCursor": "next"}
                if not params
                else {"resources": [{"uri": "example://last"}]}
            )
        else:
            assert rpc == "prompts/list"
            value = {"prompts": []}
        return {"jsonrpc": "2.0", "id": body["id"], "result": value}, {}

    link.request = request
    adapter = load_adapter("mcp", link)
    assert all(discovery(adapter, link, {}, None, link.record).values())
    assert methods == [
        "initialize",
        "notifications/initialized",
        "resources/list",
        "resources/list",
        "prompts/list",
    ]


@pytest.mark.parametrize("transport", ["api", "mcp"])
def test_declarative_adapters_use_actual_custom_operations_and_nested_fields(transport):
    http = FixtureHTTP()
    binding = Binding(
        http,
        dict(
            transport=transport,
            catalog={
                "path": "/engines",
                "method": "GET",
                "tool": "my_models",
                "items": ["catalog"],
                "fields": {"id": ["name"]},
            },
            completion={
                "tool": "my_generate",
                "path": "/generate",
                "text": ["answer", 0, "value"],
                "arguments": {"engine": "$model", "history": "$messages", "limit": "$budget"},
            },
        ),
    )
    assert binding.models() == [{"id": "unusual"}]
    messages = [{"role": "user", "content": "test"}]
    assert binding.ask("unusual", messages, 8192) == ("done", None, {})
    last = http.calls[-1][2]
    args = last if transport == "api" else last["params"]["arguments"]
    assert args == {"engine": "unusual", "history": messages, "limit": 8192}
    binding.close()


def test_incomplete_or_unrequested_provider_artifacts_never_become_files():
    from chat_artifacts import collect
    requested = {"plan.tsv", "audit.jsonl"}
    formats = ['<studio-block file="plan.tsv">\na\tb\n</studio-block>\n<file name="audit.jsonl">\n{}\n</file>',
               '```tsv:plan.tsv\na\tb\n```\n```studio:file name="audit.jsonl" mode="create"\n{}\n```']
    for answer in formats:
        expected = {"plan.tsv": b"a\tb\n", "audit.jsonl": b"{}\n"}
        assert artifacts(answer, requested) == expected
        assert {name: data for name, _, data in collect(answer, "plan.tsv и audit.jsonl")} == expected
    inner = "```tsv\nplan.tsv\nsku\tprice\n```"
    assert artifacts(inner) == {}
    assert artifacts(inner + "\n```jsonl\naudit.jsonl\n{}\n```") == {
        "plan.tsv": b"sku\tprice\n",
        "audit.jsonl": b"{}\n",
    }
    assert artifacts("```csv result.csv\nsite,qty\n```\n```markdown\nhandover.md\n\n# Final\n```") == {
        "result.csv": b"site,qty\n",
        "handover.md": b"\n# Final\n",
    }
    assert artifacts('~~~studio file="audit.jsonl"\n{}\n~~~\n```plan.tsv\na\tb\n```') == {
        "audit.jsonl": b"{}\n",
        "plan.tsv": b"a\tb\n",
    }
    assert artifacts("### **plan.tsv**\n\n```tsv\na\tb\n```") == {"plan.tsv": b"a\tb\n"}
    assert artifacts("```tsv plan.tsv\na\tb\n") == {}
    assert artifacts("```txt ../outside.txt\nsample\n```\n```jsonl audit.jsonl\n{}\n```") == {
        "audit.jsonl": b"{}\n"
    }


def test_matrix_lock_survives_reopen_and_excludes_a_second_writer(tmp_path):
    with matrix.writer_lock(tmp_path):
        with pytest.raises(RuntimeError, match="owns this run"):
            with matrix.writer_lock(tmp_path):
                pytest.fail("another writer acquired the lock")
    with matrix.writer_lock(tmp_path):
        assert (tmp_path / ".writer.lock").is_file()


def test_matrix_retries_a_locked_report_without_removing_the_previous_page(tmp_path, monkeypatch):
    report = tmp_path / "index.html"
    report.write_text("previous", encoding="utf-8")
    replace = Path.replace
    waits = []

    def locked_once(source, target):
        if target == report and not waits:
            error = PermissionError("locked")
            error.winerror = 5
            raise error
        return replace(source, target)

    monkeypatch.setattr(Path, "replace", locked_once)
    monkeypatch.setattr(matrix, "sleep", lambda _: waits.append(report.read_text(encoding="utf-8")))
    matrix.persist(tmp_path, [{"status": "pass"}])
    assert waits == ["previous"]
    assert "<td>pass</td>" in report.read_text(encoding="utf-8")
    assert not (tmp_path / "index.html.tmp").exists()


@pytest.mark.parametrize("winerror", [32, 112])
def test_matrix_surfaces_persistent_locks_and_unrelated_io_errors(tmp_path, monkeypatch, winerror):
    error = OSError("replace failed")
    error.winerror = winerror
    waits = []

    def fail(source, target):
        raise error

    monkeypatch.setattr(Path, "replace", fail)
    monkeypatch.setattr(matrix, "sleep", waits.append)
    with pytest.raises(OSError) as exc:
        matrix.persist(tmp_path, [])
    assert exc.value is error
    if winerror == 32:
        assert 0 < sum(waits) < 1
    else:
        assert not waits


def test_provider_preflight_and_repeated_http_refusal_preserve_pending_cells(tmp_path, monkeypatch):
    source = {
        "server": "local", "transport": "api", "endpoint": "gateway", "layer": "provider",
        "model": "qwen", "status": "queued",
        "load": {"window": 16384, "batches": 6, "records": 80, "max_tokens": 2048},
    }
    cells = [{**source, "case": case} for case in ("dialog", "stock", "rooms")]
    cells.append({**source, "model": "version-alias", "case": "dialog"})
    monkeypatch.setattr(
        matrix, "plan_matrix", lambda *args, **kwargs: (cells, {"local": [
            (cell, "http://127.0.0.1:8000/v1", "fixture", None, {"adapter": "openai-stream"})
            for cell in cells
        ]}),
    )
    calls = []

    def run(directory, cell, url, token, ca, entry, progress, stop):
        calls.append((cell["model"], cell["case"], cell["load"]["max_tokens"], entry["adapter"], token))
        status = "pass" if cell["case"] == "route-check" and cell["model"] == "qwen" else "error"
        return {"status": status, "report": cell["evidence"] + ".log",
                "detail": "" if status == "pass" else "HTTP 429"}

    monkeypatch.setattr(matrix, "execute_cell", run)
    assert not matrix.run_matrix([], [], tmp_path, {}, ["boundary"], operator="operator")
    assert calls == [
        ("qwen", "route-check", 64, "openai-stream", "fixture"),
        ("qwen", "dialog", 2048, "openai-stream", "fixture"),
        ("qwen", "stock", 2048, "openai-stream", "fixture"),
        ("version-alias", "route-check", 64, "openai-stream", "fixture"),
    ]
    report = json.loads((tmp_path / "matrix.json").read_text())
    assert report["run"] == {"operator": "operator", "max_seconds": 3600}
    assert [cell["status"] for cell in report["cells"]] == ["error", "error", "blocked", "blocked"]
    assert report["cells"][2]["detail"] == "repeated route refusal: HTTP 429"
    assert report["cells"][3]["report"].endswith("-route-check.log")


def test_run_time_limit_keeps_the_interrupted_cell_and_remaining_queue(tmp_path, monkeypatch):
    source = {"server": "local", "transport": "api", "layer": "studio",
              "endpoint": "gateway", "model": "qwen", "status": "queued"}
    cells = [{**source, "case": case} for case in ("dialog", "stock")]
    monkeypatch.setattr(
        matrix, "plan_matrix", lambda *args, **kwargs: (cells, {"local": [
            (cell, "https://gateway.example", "", None, {}) for cell in cells
        ]}),
    )
    expire = None

    class Timer:
        def __init__(self, seconds, callback):
            assert seconds == 60
            self.callback = callback

        def start(self):
            nonlocal expire
            expire = self.callback

        def cancel(self):
            pass

    def run(directory, cell, url, token, ca, entry, progress, stop):
        expire()
        assert stop.is_set()
        return {"status": "interrupted"}

    monkeypatch.setattr(matrix.threading, "Timer", Timer)
    monkeypatch.setattr(matrix, "execute_cell", run)
    assert not matrix.run_matrix([], [], tmp_path, {}, ["boundary"], max_seconds=60)
    report = json.loads((tmp_path / "matrix.json").read_text())
    assert report["run"]["stop_reason"] == "run time limit reached"
    assert [cell["status"] for cell in report["cells"]] == ["interrupted", "queued"]


def test_minimum_context_has_three_distinct_marked_records(tmp_path):
    from tools.project_chat_provider import context_probe

    class Probe:
        def ask(self, model, messages, budget):
            return "FRESH-448", "stop", {"prompt_tokens": 64}

    context_probe(Probe(), "sample", 64, 1, 8, tmp_path, lambda *args, **kwargs: None)
    records = (tmp_path / "context.txt").read_text(encoding="utf-8").split("record=")[1:]
    assert [row.count("Approved identifier:") for row in records] == [1, 1, 1]


def test_context_refusals_do_not_block_smaller_workloads(tmp_path, monkeypatch):
    source = {"server": "local", "transport": "api", "endpoint": "gateway", "layer": "studio",
              "model": "qwen", "status": "queued", "profile": "native"}
    cells = [{**source, "case": case} for case in ("dispatch", "rooms", "catalog")]
    cells.append({**source, "case": "dispatch", "profile": "boundary"})
    items = [(cell, "https://gateway.example", "", None, {}) for cell in cells]
    monkeypatch.setattr(matrix, "plan_matrix", lambda *args, **kwargs: (cells, {"local": items}))
    monkeypatch.setattr(
        matrix, "execute_cell",
        lambda directory, cell, *args: {"status": "pass"} if cell["profile"] == "boundary" else
        {"status": "error", "detail": "context-refused"},
    )
    assert not matrix.run_matrix([], [], tmp_path, {}, ["native", "boundary"])
    assert [cell["status"] for cell in cells] == ["error", "error", "blocked", "pass"]


def test_resume_preserves_completed_cells_and_retries_only_requested_failures(tmp_path, monkeypatch):
    entry = {
        "server": "fourth",
        "id": "one",
        "transport": "api",
        "url_env": "TEST_MATRIX_URL",
        "token_env": "TEST_MATRIX_TOKEN",
        "models": ["local"],
    }
    monkeypatch.setenv("TEST_MATRIX_URL", "http://127.0.0.1:8000/v1")
    monkeypatch.setenv("TEST_MATRIX_TOKEN", "fixture")
    monkeypatch.setattr(matrix, "discover", lambda *args: {"local": 16384})

    def run(directory, cell, *_):
        path = directory / (cell["case"] + ".log")
        path.write_text("test", encoding="utf-8")
        return {"status": "pass" if cell["case"] == "stock" else "fail", "report": path.name}

    monkeypatch.setattr(matrix, "execute_cell", run)
    args = ([entry], ["stock", "rooms"], tmp_path, {"fourth": False}, ["boundary"])
    assert not matrix.run_matrix(*args)
    before = json.loads((tmp_path / "matrix.json").read_text())["cells"]
    _, jobs = matrix.plan_matrix(*args, previous=before, retry=False)
    assert not jobs
    _, jobs = matrix.plan_matrix(*args, previous=before, retry=True)
    assert [item[0]["case"] for item in jobs["fourth"]] == ["rooms"]
    monkeypatch.setenv("TEST_MATRIX_URL", "http://127.0.0.1:8001/v1")
    _, jobs = matrix.plan_matrix(*args, previous=before, retry=False)
    assert len(jobs["fourth"]) == 2


def test_targeted_resume_keeps_provider_evidence_when_only_studio_changes(tmp_path, monkeypatch):
    endpoint = dict(
        server="lab",
        transport="api",
        url_env="QA_ENDPOINT",
        auth="bearer",
        token_env="QA_TOKEN",
        models=["local"],
    )
    entries = matrix.inventory(
        [
            dict(endpoint, id="ui"),
            dict(endpoint, id="wire", layer="provider"),
            dict(endpoint, id="other", cases=["rooms"]),
        ]
    )
    monkeypatch.setenv("QA_ENDPOINT", "http://localhost:9000")
    monkeypatch.setenv("QA_TOKEN", "test-token")
    seen = []

    def discover(entry, *args):
        seen.append(entry["id"])
        return {"local": 16384}

    monkeypatch.setattr(matrix, "discover", discover)
    args = (entries, ["stock"], tmp_path, {"lab": False}, ["boundary"])
    first, _ = matrix.plan_matrix(*args)
    assert seen == ["ui", "wire"]
    for cell in first:
        cell.update(report=cell["endpoint"] + ".html", status="pass")
        (tmp_path / cell["report"]).write_text("completed")
    changed = {matrix.ROOT / "app/chat.py"}
    original = Path.read_bytes
    monkeypatch.setattr(Path, "read_bytes", lambda p: original(p) + (b"# changed" if p in changed else b""))
    _, jobs = matrix.plan_matrix(*args, previous=first)
    assert [job[0]["endpoint"] for job in jobs["lab"]] == ["ui"]
    changed.add(matrix.ROOT / "tools/project_chat_provider.py")
    _, jobs = matrix.plan_matrix(*args, previous=first)
    assert {job[0]["endpoint"] for job in jobs["lab"]} == {"ui", "wire"}


@pytest.mark.parametrize(("reply", "passed"), [
    ({"text": "REV-B2-74291\nAtlas 23"}, True),
    ({"text": "REV-B2-74291\nAtlas 230", "request_id": "23"}, False),
    ({"text": "other revision\nAtlas 23", "metadata": "REV-B2-74291"}, False),
])
def test_service_oracle_grades_document_body(reply, passed):
    class Adapter:
        def call(self, name, args):
            return reply if name == "read_document" else {"path": "out/" + args["filename"]}

        def resolve(self, result):
            return result

    checks = document_roundtrip(Adapter(), None, {"case": "doc-txt"}, None, lambda *args, **kwargs: None)
    assert all(checks.values()) is passed


def test_offline_file_grade_requires_matching_corpus_and_checks_download_evidence(tmp_path):
    import hashlib
    from project_chat_cases import VERSION, build, corpus_digest
    from tools.project_chat_regrade import regrade

    case = build("stock", 41, 6, 80)
    data = json.dumps(case.metadata).encode()
    (tmp_path / "manifest.json").write_bytes(data)
    original = dict(
        case="stock",
        version=VERSION,
        seed=41,
        batches=6,
        records=80,
        finished=True,
        completed=True,
        outcome="fail",
        corpus_digest=corpus_digest(case),
        checks={
            "download/manifest.json": True,
            "content/manifest.json": True,
            "download/result.csv": True,
            "download/handover.md": False,
        },
    )
    record = tmp_path / "result.json"
    original["download_hashes"] = {"manifest.json": hashlib.sha256(data).hexdigest()}
    row = regrade(record, original)
    assert row["original_outcome"] == "fail" and row["files"]["manifest.json"]["passed"]
    assert row["files"]["result.csv"]["unverified"] == "downloaded bytes unavailable"
    assert row["files"]["handover.md"]["unverified"] == "not downloaded"
    assert regrade(record, dict(original, checks=[]))["unverified"] == "checks missing or invalid"
    (tmp_path / "manifest.json").write_bytes(b"{}")
    assert regrade(record, original)["files"]["manifest.json"]["unverified"] == "download hash changed"
    assert "unverified" in regrade(record, dict(original, seed=97))


def test_custom_service_suite_can_test_a_non_chat_operation_without_catalog(tmp_path, monkeypatch):
    import sys

    adapter = tmp_path / "service_adapter.py"
    adapter.write_text(
        "class Adapter:\n    def __init__(self,http): pass\n    def close(self): pass\n"
        "    def probe(self): return [0.25, 0.75]\n",
        encoding="utf-8",
    )
    suite = tmp_path / "contracts.py"
    suite.write_text(
        "def check(adapter,http,cell,directory,record):\n"
        "    v=adapter.probe(); record('embedding',dimensions=len(v))\n"
        "    return {'dimension':len(v)==2}\nCASES={'vector':check}\n",
        encoding="utf-8",
    )
    out = tmp_path / "out"
    monkeypatch.setenv("STUDIO_EVAL_GATEWAY", "http://127.0.0.1:8000")
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "eval",
            "--adapter",
            str(adapter),
            "--suite",
            str(suite),
            "--cases",
            "vector",
            "--server",
            "other",
            "--endpoint",
            "vectors",
            "--transport",
            "api",
            "--output",
            str(out),
        ],
    )
    assert provider_main() == 0
    row = json.loads((out / "matrix.json").read_text())[0]
    assert row["model"] == "(service)" and row["checks"] == {"dimension": True}


@pytest.mark.parametrize(
    ("adapter_name", "path", "response"),
    [
        (
            "messages",
            "/messages",
            {
                "content": [{"type": "thinking", "thinking": "private"}, {"type": "text", "text": "ok"}],
                "stop_reason": "end_turn",
                "usage": {"input_tokens": 11},
            },
        ),
        (
            "responses",
            "/responses",
            {
                "output": [{"type": "message", "content": [{"type": "output_text", "text": "ok"}]}],
                "status": "completed",
                "usage": {"input_tokens": 11},
            },
        ),
        (
            "completions",
            "/completions",
            {"choices": [{"text": "ok", "finish_reason": "stop"}], "usage": {"prompt_tokens": 11}},
        ),
        (
            "ollama",
            "/api/chat",
            {"message": {"content": "ok"}, "done_reason": "stop", "prompt_eval_count": 11, "eval_count": 1},
        ),
    ],
)
def test_native_wires_preserve_history_system_and_output_budget(adapter_name, path, response):
    http = FixtureHTTP()

    def request(method, p, body=None):
        http.calls.append((method, p, body))
        return response, {}

    http.request = request
    adapter = load_adapter(adapter_name, http)
    history = [{"role": "system", "content": "project"}, {"role": "user", "content": "question"}]
    text, ending, usage = adapter.ask("model", history, 8192)
    method, actual_path, body = http.calls[-1]
    assert (method, actual_path, text) == ("POST", path, "ok") and ending and 11 in usage.values()
    assert "project" in json.dumps(body) and "question" in json.dumps(body) and "8192" in json.dumps(body)
    if adapter_name == "messages":
        assert body["system"] == "project" and body["messages"] == history[1:]
    if adapter_name == "responses":
        assert body["store"] is False


def test_single_code_contract_preserves_prefix_and_rejects_explanations_and_duplicates():
    from project_chat_cases import only_code
    code = "ID-8402"
    assert only_code("  **ID-8402**\n", code) and only_code("`ID-8402`", code)
    assert only_code("```text\nID-8402\n```", code)
    assert not any(only_code(text, code) for text in
                   ["8402", "ID-84020", "ID-8402 ID-8402", "ID-8402\nOther rows were drafts."])


def test_provider_failure_records_request_id_and_only_structured_error_fields(monkeypatch):
    import io
    from urllib.error import HTTPError
    from tools.project_chat_provider import HTTP
    events = []
    client = HTTP("http://localhost:9000", None, None, lambda kind, **data: events.append((kind, data)))

    def reject(*args, **kwargs):
        body = io.BytesIO(b'{"error":{"code":"all_deployments_in_cooldown","message":"private"}}')
        raise HTTPError("http://localhost:9000/models", 429, "busy",
                        {"x-request-id": "req-42", "Authorization": "private"}, body)

    monkeypatch.setattr(client.client, "open", reject)
    with pytest.raises(RuntimeError, match="HTTP 429"):
        client.request("GET", "/models")
    assert events == [("http", {"method": "GET", "path": "/models", "status": 429,
                                "error": {"code": "all_deployments_in_cooldown"},
                                "request_ids": {"x-request-id": "req-42"}})]


def test_provider_report_preserves_the_full_trace_and_displays_model_markup_as_text(tmp_path):
    source = "start " + "x" * 25000 + " end"
    events = [
        {"event": "request", "stage": "load", "messages": [{"role": "user", "content": source}]},
        {"event": "reply", "stage": "load", "content": "<b>source</b>"},
    ]
    trace = "\n".join(json.dumps(e) for e in events)
    (tmp_path / "events.jsonl").write_text(trace, encoding="utf-8")
    write_provider_report(tmp_path, {"case": "context", "status": "pass"})
    report = (tmp_path / "report.html").read_text(encoding="utf-8")
    assert "&lt;b&gt;source&lt;/b&gt;" in report and "<b>source</b>" not in report
    assert "start " in report and " end" in report and source not in report
    assert (tmp_path / "events.jsonl").read_text(encoding="utf-8") == trace


def test_event_decoder_handles_multiline_data_notifications_and_keepalive():
    raw = [
        b": ping\r\n",
        b"\r\n",
        b"event: message\r\n",
        b'data: {"id": 2,\r\n',
        b'data: "result": {}}\r\n',
        b"\r\n",
        b"data: [DONE]\n",
        b"\n",
    ]
    first, done = sse_data(raw)
    assert json.loads(first) == {"id": 2, "result": {}} and done == "[DONE]"


def test_stock_handover_requires_the_actual_decision_and_total():
    from project_chat_cases import build, check_file
    case = build("stock")
    wrong = f"{case.ticket}. Резерв оставлен в W, отменён для S. Итог 101; 44 отклонено."
    assert {"reserve_site", "total"} <= set(check_file(case, "handover.md", wrong.encode()))
    correct = f"ticket={case.ticket}\ntotal={case.total}\nreserve_site=S\n"
    assert check_file(case, "handover.md", correct.encode()) == []


def test_overview_watch_waits_for_a_safe_report_path(tmp_path, monkeypatch):
    from tools import project_chat_overview as overview

    run = tmp_path / "run"
    run.mkdir()
    manifest = run / "matrix.json"
    manifest.write_text('[{"report":"../outside.html"}]', encoding="utf-8")
    with pytest.raises(ValueError, match="outside run"):
        list(overview.collect(run))

    def update(seconds):
        assert seconds == 1
        manifest.write_text('[{"status":"pass","model":"test-model"}]', encoding="utf-8")

    monkeypatch.setattr(overview.time, "sleep", update)
    monkeypatch.setattr(sys, "argv", ["overview", str(run), "--output", str(tmp_path / "report"), "--watch", "1"])
    overview.main()
    page = (tmp_path / "report" / "index.html").read_text(encoding="utf-8")
    assert "test-model" in page and "outside.html" not in page


def test_overview_marks_unverified_corpora_and_displays_actual_window(tmp_path):
    import json
    from tools import project_chat_overview

    runs = []
    for i in range(2):
        run = tmp_path / f"case-{i}"
        run.mkdir()
        record = {"completed": True, "passed": True, "case": "sample", "model": "demo", "seed": 1 + i,
                  "observed_window": 12345, "oracle_version": 2}
        if i:
            record["corpus_digest"] = "a" * 64
        (run / "result.json").write_text(json.dumps(record), encoding="utf-8")
        runs.append(run)
    project_chat_overview.render(runs, tmp_path)
    html = (tmp_path / "index.html").read_text(encoding="utf-8")
    assert "Несопоставимые" in html and "corpus digest missing" in html and "12345" in html


def test_overview_renders_a_matrix_cell_with_missing_status_and_null_checks(tmp_path):
    from tools.project_chat_overview import render

    record = {"server": "test", "transport": "mcp", "model": "demo", "checks": None}
    (tmp_path / "matrix.json").write_text(json.dumps({"cells": [record]}), encoding="utf-8")
    cell, = render([tmp_path], tmp_path)
    assert cell["status"] == "unknown"
