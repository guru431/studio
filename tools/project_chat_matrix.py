"""Run every registered chat API/MCP independently, serially per model server."""

import argparse
import concurrent.futures
import hashlib
import html
import json
import math
import os
import re
import secrets
import ssl
import subprocess
import sys
import tempfile
import threading
import uuid
from contextlib import contextmanager
from pathlib import Path
from time import sleep

import httpx

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "tests")]
from project_chat_cases import CASES
from project_chat_challenges import NAMES

TRANSPORTS = ("api", "mcp")
WORKLOAD = (
    ("dialog", "isolation", "reconnect", "office", "archive", "stop") + CASES + NAMES + ("native-context",)
)


def inventory(entries):
    expanded = []
    for raw in entries:
        entry = dict(raw)
        try:
            re.compile(entry.get("model_pattern", ".*"))
        except (TypeError, re.error, OverflowError) as exc:
            raise ValueError(f"invalid model_pattern for {entry.get('id')}") from exc
        adapters = entry.pop("adapters", [])
        if not isinstance(adapters, list) or (
            adapters and (entry.get("layer", "studio") != "studio" or entry.get("adapter"))
        ):
            raise ValueError("adapters must be a list on a Studio endpoint")
        expanded.append(entry)
        for adapter in adapters:
            if not isinstance(adapter, str) or not re.fullmatch(r"[a-z0-9][a-z0-9_-]*", adapter):
                raise ValueError("use a separate provider entry for a file-based adapter")
            expanded.append(dict(entry, id=entry["id"] + "." + adapter, layer="provider", adapter=adapter))
    seen = set()
    for entry in expanded:
        fields = {
            "server",
            "id",
            "transport",
            "layer",
            "kind",
            "url_env",
            "stdio_env",
            "token_env",
            "ca_env",
            "models",
            "windows",
            "model_pattern",
            "adapter",
            "auth",
            "suite",
            "cases",
            "shared",
            "headers_env",
        }
        if unknown := entry.keys() - fields:
            raise ValueError(f"unknown endpoint fields: {sorted(unknown)}")
        if "stdio_env" in entry:
            if (
                entry.get("layer") != "provider"
                or entry.get("transport") != "mcp"
                or any(
                    k in entry for k in ("url_env", "ca_env", "headers_env", "token_env", "shared", "kind")
                )
                or entry.get("auth", "none") != "none"
            ):
                raise ValueError("stdio_env is a direct local MCP registration")
            entry["auth"] = "none"
        if entry.get("auth", "bearer") not in ("bearer", "none"):
            raise ValueError("unknown authentication mode")
        for key_name in (
            "stdio_env" if "stdio_env" in entry else "url_env",
            *(["token_env"] if entry.get("auth") != "none" else []),
            *(["ca_env"] if "ca_env" in entry else []),
        ):
            if not re.fullmatch(r"[a-zA-Z_][a-zA-Z0-9_]*", entry[key_name]):
                raise ValueError(f"{key_name} must name an environment variable")
        key = entry["server"], entry["transport"], entry["id"], entry.get("layer", "studio")
        if (
            not re.fullmatch(r"[a-z0-9][a-z0-9_.-]*", key[0])
            or key[1] not in TRANSPORTS
            or not re.fullmatch(r"[a-z0-9][a-z0-9_.-]*", key[2])
            or key[3] not in ("studio", "provider")
            or key in seen
            or ((entry.get("adapter") or entry.get("suite")) and key[3] != "provider")
        ):
            raise ValueError(f"invalid or duplicate endpoint: {key}")
        seen.add(key)
        if any(
            not isinstance(v, str) or not re.fullmatch(r"[a-zA-Z_][a-zA-Z0-9_]*", v)
            for v in entry.get("headers_env", {}).values()
        ):
            raise ValueError("header values must be environment variable names")
        if any(
            not isinstance(c, str) or not re.fullmatch(r"[a-z0-9][a-z0-9_-]*", c)
            for c in entry.get("cases", [])
        ):
            raise ValueError("invalid custom case name")
        if entry.get("suite") and entry.get("cases") and all(case not in WORKLOAD for case in entry["cases"]):
            entry.setdefault("models", ["(service)"])
        models = entry.get("models", "catalog")
        if models != "catalog" and (
            not isinstance(models, list)
            or not models
            or not all(isinstance(m, str) and m for m in models)
            or len(set(models)) != len(models)
        ):
            raise ValueError(f"invalid models: {key}")
    return expanded


def endpoint_headers(entry):
    headers = {k: os.environ[v] for k, v in entry.get("headers_env", {}).items()}
    if entry.get("shared") and entry.get("layer") == "provider":
        headers["X-Studio-User"] = secrets.token_hex(16)
    return headers


def mcp_catalog(url, token, ca, shared=False, extra_headers=None, requested="catalog", pattern=None):
    # Use Studio's own policy, tools/list, models_list, services_list and schema filtering.
    sys.path[:0] = [str(ROOT), str(ROOT / "app")]
    import mcp_client
    from live_app import start_live_app

    with tempfile.TemporaryDirectory() as temp:
        password = secrets.token_urlsafe(24)
        app = start_live_app(
            Path(temp),
            password=password,
            mcp_server=mcp_client.ServerIn(name="Matrix", url=url, token=token, headers=extra_headers),
            mcp_shared=shared,
            ca_file=ca,
            http_hooks={"request": []},
        )
        try:
            with httpx.Client(base_url=app.url, trust_env=False, timeout=90) as client:
                signed = client.post("/login", data={"login": "owner", "password": password})
                assert signed.status_code == 303
                # HTTP localhost test fixture. httpx requires HTTPS for the Secure browser cookie.
                headers = {"Cookie": "; ".join(f"{k}={v}" for k, v in signed.cookies.items())}
                me = client.get("/api/me", headers=headers).json()
                headers["x-studio-csrf"] = me["csrf"]
                settings = f"/api/mcp-tools/servers/{app.mcp_id}/models"
                scope = "?shared=true" if shared else ""
                if requested == "catalog" and not pattern:
                    response = client.get("/api/mcp-tools/chat", headers=headers)
                    response.raise_for_status()
                    source = next((s for s in response.json()["items"] if s["id"] == app.mcp_id), {})
                    models = source.get("models", [])
                else:
                    response = client.get(settings + scope, headers=headers)
                    response.raise_for_status()
                    offered = response.json()["sections"].get("chat", {}).get("available", [])
                    models = [
                        m
                        for m in offered
                        if (requested == "catalog" or m in requested)
                        and (not pattern or re.fullmatch(pattern, m))
                    ]
                    client.put(
                        settings + "/chat" + scope, headers=headers, json={"models": models}
                    ).raise_for_status()
                windows = {}
                for model in models:
                    opened = client.post(
                        "/api/chats", headers=headers, json={"mcp_model_sid": app.mcp_id, "model": model}
                    )
                    opened.raise_for_status()
                    result = client.post(
                        "/api/chats/" + opened.json()["id"] + "/estimate", headers=headers, json={}
                    )
                    result.raise_for_status()
                    windows[model] = result.json()["limit"]
                return windows
        finally:
            app.stop()


def discover(entry, url, token, ca):
    requested = entry.get("models", "catalog")
    extra_headers = endpoint_headers(entry)
    if entry.get("suite") and requested == ["(service)"]:
        return {"(service)": None}
    if entry.get("layer") == "provider":
        from tools.project_chat_provider import provider_adapter

        path = url.rstrip("/") + ("/v1" if entry.get("kind") in ("srvllm", "s06") else "")
        with provider_adapter(
            entry.get("adapter", "mcp" if entry["transport"] == "mcp" else "openai"),
            path,
            token,
            ca,
            lambda *a, **kw: None,
            extra_headers,
            url if "stdio_env" in entry else None,
        ) as (adapter, _):
            data = adapter.models()
        available = {
            m["id"]: next(
                (
                    m[k]
                    for k in ("context_length", "max_model_len", "max_input_tokens")
                    if type(m.get(k)) is int and m[k] > 0
                ),
                None,
            )
            for m in data
            if m.get("id")
            and m.get("mode") in (None, "chat")
            and (requested != "catalog" or m.get("mode") == "chat" or entry.get("model_pattern"))
        }
    elif entry["transport"] == "mcp":
        available = mcp_catalog(
            url, token, ca, entry.get("shared", False), extra_headers, requested, entry.get("model_pattern")
        )
    else:
        suffix = "/v1/models" if entry.get("kind") in ("srvllm", "s06") else "/models"
        with httpx.Client(
            timeout=30, trust_env=False, verify=ssl.create_default_context(cafile=ca)
        ) as client:
            result = client.get(url.rstrip("/") + suffix, headers={"Authorization": "Bearer " + token})
            result.raise_for_status()
        available = {}
        for item in result.json()["data"]:
            mode = item.get("mode") or (item.get("model_info") or {}).get("mode")
            model = item.get("id")
            if not isinstance(model, str) or mode not in (None, "chat"):
                continue
            # Mixed gateways also list cloud, media and embedding aliases. Only explicitly selected
            # names or a declared local-chat pattern authorizes an untyped model for a live run.
            if requested != "catalog" or mode == "chat" or entry.get("model_pattern"):
                fields = (item, item.get("model_info") or {})
                available[model] = next(
                    (
                        d[k]
                        for d in fields
                        for k in ("context_length", "max_model_len", "max_input_tokens")
                        if type(d.get(k)) is int and d[k] > 0
                    ),
                    None,
                )
    pattern = re.compile(entry.get("model_pattern", ".*"))
    return {m: window for m, window in available.items() if pattern.fullmatch(m)}


def persist(directory, cells, run=None):
    data = {
        "cells": cells,
        "complete": bool(cells)
        and all(c["status"] in ("pass", "fail", "limited", "not-applicable") for c in cells),
    }
    if run is not None:
        data["run"] = run
    for name, body in (
        ("matrix.json", json.dumps(data, ensure_ascii=False, indent=2)),
        ("index.html", page(cells)),
    ):
        tmp = directory / (name + ".tmp")
        tmp.write_text(body, encoding="utf-8")
        # A Windows reader can briefly deny replacement. Keep the previous report visible.
        for delay in (0.01, 0.02, 0.04, 0.08, 0.16):
            try:
                tmp.replace(directory / name)
                break
            except OSError as exc:
                if getattr(exc, "winerror", None) not in (5, 32, 33):
                    raise
                sleep(delay)
        else:
            tmp.replace(directory / name)


def page(cells):
    rows = []
    for c in cells:
        fields = [
            html.escape(str(c.get(k, "")))
            for k in (
                "server",
                "layer",
                "transport",
                "endpoint",
                "model",
                "profile",
                "case",
                "status",
                "detail",
            )
        ]
        link = c.get("report")
        fields.append(f'<a href="{html.escape(link, quote=True)}">Отчёт</a>' if link else "")
        rows.append("<tr>" + "".join(f"<td>{v}</td>" for v in fields) + "</tr>")
    return (
        '<!doctype html><html lang="ru"><meta charset="utf-8"><title>Приёмка моделей Studio</title>'
        "<style>body{font:16px system-ui;margin:2em}table{border-collapse:collapse}td,th{padding:.35em .6em;"
        "border:1px solid #999;text-align:left}</style><h1>Приёмка проектных чатов</h1><table><tr>"
        "<th>Сервер<th>Уровень<th>Транспорт<th>Подключение<th>Модель<th>Нагрузка<th>Задание<th>Статус<th>Причина<th>Ход"
        + "".join(rows)
        + "</table></html>"
    )


def workload(profile, window):
    if profile == "boundary":
        limit = min(window or 12288, 12288)
        total, minimum_batches, output = 480, 6, min(2048, max(1, limit // 4))
    elif profile == "stress":
        limit = min(window or 32768, 32768)
        total, minimum_batches, output = 1600, 8, min(8192, max(1, limit // 4))
    else:
        if not window:
            raise ValueError("native context window unknown")
        limit = window
        total, minimum_batches, output = math.ceil(window * 3.4 / 65), 8, min(8192, max(1, window // 4))
    # Keep the new packet below the space left for one message after an old-history summary.
    # Small models receive more packets rather than a shorter overall workload.
    per_packet = max(3, min(1600, (int((limit - max(output, 4096)) * 0.92) - 2048 - 900) // 48))
    batches = max(minimum_batches, math.ceil(total / per_packet))
    return {
        "window": limit,
        "batches": batches,
        "records": max(3, math.ceil(total / batches)),
        "max_tokens": output,
        "thinking": 1,
    }


def plan_matrix(entries, cases, directory, servers, profiles, *, previous=(), retry=False, stop=None):
    from tools.project_chat_provider import BUILTIN_ADAPTERS

    cells, jobs = [], {}
    source = hashlib.sha256()
    direct_source = hashlib.sha256()
    for relative in (
        "app/chat.py",
        "app/documents.py",
        "app/chat_projects.py",
        "app/chat_project_files.py",
        "app/media.py",
        "app/static/js/api.js",
        "app/static/js/save.js",
        "app/static/js/chat-project-files.js",
        "app/static/js/chat-drafts.js",
        "app/chat_artifacts.py",
        "app/chat_file_labels.py",
        "app/chat_fork.py",
        "app/chat_handoff.py",
        "app/studio_native/src/artifacts.rs",
        "app/studio_native/src/handoff.rs",
        "app/studio_native/src/context.rs",
        "app/chat_tables.py",
        "app/chat_tools.py",
        "app/upstream.py",
        "app/chat_documents.py",
        "app/chat_system.py",
        "app/chat_exports.py",
        "deploy/chromium-offline.sh",
        "app/chat_pending.py",
        "app/chat_continue.py",
        "app/static/js/chat.js",
        "app/static/js/chat-list.js",
        "app/static/js/menu.js",
        "app/static/js/status-bar.js",
        "app/mcp_sections.py",
        "tests/project_chat_cases.py",
        "tests/project_chat_challenges.py",
        "tests/project_chat_archive_eval.py",
        "tests/project_chat_run.py",
        "tests/project_chat_ui_cases.py",
        "tests/test_project_chat_eval.py",
        "tools/project_chat_provider.py",
    ):
        data = (ROOT / relative).read_bytes()
        source.update(relative.encode())
        source.update(data)
        if relative in (
            "app/chat_file_labels.py",
            "app/studio_native/src/artifacts.rs",
            "app/studio_native/src/handoff.rs",
            "tests/project_chat_cases.py",
            "tests/project_chat_challenges.py",
            "tools/project_chat_provider.py",
        ):
            direct_source.update(relative.encode())
            direct_source.update(data)

    def identity(cell):
        return tuple(
            cell.get(k) for k in ("server", "transport", "endpoint", "layer", "model", "case", "profile")
        )

    prior = {identity(c): c for c in previous}

    def add(server, kind, endpoint, model, case, profile, status, detail=""):
        cell = dict(
            server=server,
            transport=kind,
            endpoint=endpoint,
            model=model,
            case=case,
            profile=profile,
            status=status,
            detail=detail,
        )
        cells.append(cell)
        return cell

    # Discovery is sequential. Each live MCP catalog owns a separate temporary Studio in this process.
    for server in servers:
        for transport in TRANSPORTS:
            endpoints = [e for e in entries if (e["server"], e["transport"]) == (server, transport)]
            if not endpoints and servers[server]:
                for case in cases:
                    for profile in profiles:
                        add(
                            server,
                            transport,
                            "",
                            "",
                            case,
                            profile,
                            "blocked",
                            "endpoint missing from inventory",
                        )
            for entry in endpoints:
                selected = [
                    case
                    for case in cases
                    if (not entry.get("cases") or case in entry["cases"])
                    and (case in WORKLOAD or entry.get("suite"))
                ]
                if not selected:
                    continue
                location_env = entry.get("stdio_env") or entry["url_env"]
                url, token = os.environ.get(location_env), os.environ.get(entry.get("token_env", ""), "")
                if entry.get("auth") == "none":
                    token = ""
                ca = os.environ.get(entry.get("ca_env", ""))
                detail, available = "", {}
                missing = [
                    k
                    for k in (
                        location_env,
                        entry.get("token_env") if entry.get("auth") != "none" else None,
                        entry.get("ca_env"),
                        *entry.get("headers_env", {}).values(),
                    )
                    if k and not os.environ.get(k)
                ]
                if stop is not None and stop.is_set():
                    detail = "run time limit reached before discovery"
                elif missing:
                    detail = "missing " + ", ".join(dict.fromkeys(missing))
                elif (
                    entry.get("layer", "studio") == "studio"
                    and transport == "api"
                    and (entry.get("auth") == "none" or entry.get("headers_env"))
                ):
                    detail = "Studio's API connection requires a bearer token and has no custom headers"
                else:
                    try:
                        available = discover(entry, url, token, ca)
                        if not available:
                            detail = "no eligible chat models in catalog"
                    except httpx.HTTPStatusError as exc:
                        detail = f"catalog HTTP {exc.response.status_code}"
                    except (
                        httpx.HTTPError,
                        OSError,
                        ValueError,
                        RuntimeError,
                        AssertionError,
                        KeyError,
                    ) as exc:
                        detail = f"catalog: {type(exc).__name__}"
                requested = entry.get("models", "catalog")
                known = list(
                    dict.fromkeys(
                        c["model"]
                        for c in previous
                        if (c["server"], c["transport"], c["endpoint"], c.get("layer"))
                        == (server, transport, entry["id"], entry.get("layer", "studio"))
                    )
                )
                models = (list(available) or known or ["(catalog)"]) if requested == "catalog" else requested
                fingerprint = hashlib.sha256(url.encode()).hexdigest() if url else None
                if "stdio_env" in entry and url and Path(url).is_file():
                    fingerprint = hashlib.sha256(Path(url).read_bytes()).hexdigest()
                adapter = entry.get("adapter", "mcp" if transport == "mcp" else "openai")
                builtin_direct = (
                    entry.get("layer") == "provider"
                    and not entry.get("suite")
                    and adapter in BUILTIN_ADAPTERS
                )
                implementation = (direct_source if builtin_direct else source).copy()
                for dep in ("adapter", "suite"):
                    if entry.get(dep) and Path(entry[dep]).is_file():
                        implementation.update(Path(entry[dep]).read_bytes())
                for model in models:
                    reason = detail or ("model missing from catalog" if model not in available else "")
                    service = model == "(service)" and entry.get("suite")
                    for profile in ("service",) if service else profiles:
                        block = reason
                        try:
                            load = (
                                {}
                                if service
                                else workload(
                                    profile, available.get(model) or entry.get("windows", {}).get(model)
                                )
                            )
                        except ValueError as exc:
                            block = block or str(exc)
                        for case in selected:
                            browser_only = case in ("isolation", "reconnect", "office", "archive", "stop")
                            native_only = case == "native-context" and (
                                entry.get("layer") != "provider" or profile != "native"
                            )
                            if entry.get("layer") == "provider" and browser_only or native_only:
                                item = add(
                                    server,
                                    transport,
                                    entry["id"],
                                    model,
                                    case,
                                    profile,
                                    "not-applicable",
                                    "requires isolated Studio"
                                    if browser_only
                                    else "requires native provider profile",
                                )
                                item["layer"] = entry.get("layer", "studio")
                                continue
                            cell = add(
                                server,
                                transport,
                                entry["id"],
                                model,
                                case,
                                profile,
                                "blocked" if block else "queued",
                                block,
                            )
                            cell["layer"] = entry.get("layer", "studio")
                            cell["route_digest"] = fingerprint
                            cell["implementation_digest"] = implementation.hexdigest()
                            old = prior.get(identity(cell), {})
                            if old.get("report"):
                                cell["previous_reports"] = [*old.get("previous_reports", []), old["report"]]
                            if not block:
                                cell["load"] = load
                                if (
                                    (
                                        old.get("implementation_digest") == cell["implementation_digest"]
                                        or builtin_direct
                                        and old.get("implementation_digest") == source.hexdigest()
                                    )
                                    and old.get("route_digest") == fingerprint
                                    and old.get("load") == load
                                    and old.get("status")
                                    in (("pass",) if retry else ("pass", "fail", "limited"))
                                ):
                                    if old.get("report") and (directory / old["report"]).is_file():
                                        cell.update(old)
                                        cell["implementation_digest"] = implementation.hexdigest()
                                        continue
                                jobs.setdefault(server, []).append((cell, url, token, ca, entry))
    return cells, jobs


def execute_cell(directory, cell, url, token, ca, entry, progress, stop):
    kind = entry.get("kind", "openai")
    name = cell["evidence"]
    target = directory / name
    env = dict(
        os.environ,
        STUDIO_EVAL_SERVER=cell["server"],
        STUDIO_EVAL_ENDPOINT=cell["endpoint"],
        STUDIO_EVAL_TRANSPORT=cell["transport"],
        STUDIO_EVAL_MODEL=cell["model"],
        STUDIO_EVAL_GATEWAY=url,
        STUDIO_EVAL_TOKEN=token,
        STUDIO_EVAL_KIND=kind,
        STUDIO_EVAL_CA=ca or "",
        STUDIO_EVAL_RESULT_DIR=str(target),
        PYTHONIOENCODING="utf-8",
    )
    env["STUDIO_EVAL_AUTH"] = entry.get("auth", "bearer")
    env["STUDIO_EVAL_SHARED"] = "1" if entry.get("shared") else "0"
    env["STUDIO_EVAL_HEADERS"] = json.dumps(endpoint_headers(entry))
    env.update({"STUDIO_EVAL_" + k.upper(): str(v) for k, v in cell["load"].items() if k != "max_tokens"})
    env["STUDIO_EVAL_PROFILE"] = cell["profile"]
    if "max_tokens" in cell["load"]:
        env["STUDIO_EVAL_MAX_OUTPUT"] = str(cell["load"]["max_tokens"])
    node = f"tests/test_project_chat_eval.py::test_project_chat_workload[model-{cell['case']}]"
    command = [
        sys.executable,
        "-m",
        "pytest",
        "-q",
        "-s",
        "-n0",
        "-m",
        "manual",
        "-o",
        "faulthandler_timeout=0",
        "--tb=short",
        node,
    ]
    if cell["layer"] == "provider":
        if kind in ("srvllm", "s06"):
            env["STUDIO_EVAL_GATEWAY"] = url.rstrip("/") + "/v1"
        profile = cell["load"]
        command = [
            sys.executable,
            str(ROOT / "tools/project_chat_provider.py"),
            "--adapter",
            entry.get("adapter", "mcp" if cell["transport"] == "mcp" else "openai"),
            "--transport",
            cell["transport"],
            "--models",
            cell["model"],
            "--server",
            cell["server"],
            "--endpoint",
            cell["endpoint"],
            "--cases",
            cell["case"],
            "--output",
            str(target),
            "--seed",
            env.get("STUDIO_EVAL_SEED", "41"),
        ]
        if profile:
            command.extend(
                [
                    "--batches",
                    str(profile["batches"]),
                    "--records",
                    str(profile["records"]),
                    "--max-output",
                    str(profile["max_tokens"]),
                    "--context",
                    str(profile["window"]),
                ]
            )
        if entry.get("suite"):
            command.extend(["--suite", entry["suite"]])
        if "stdio_env" in entry:
            command.extend(["--stdio", url])
    snapshot = target / ("matrix.json" if cell["layer"] == "provider" else "result.json")
    interrupted = {"status": "interrupted", "report": name + ".log", "detail": "runner interrupted"}
    if stop.is_set():
        return {**interrupted, "report": cell.get("report", "")}
    with (
        (directory / (name + ".log")).open("wb") as log,
        subprocess.Popen(command, cwd=ROOT, env=env, stdout=log, stderr=subprocess.STDOUT) as proc,
    ):
        while proc.poll() is None:
            if stop.is_set():
                proc.terminate()
                try:
                    proc.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    proc.kill()
                return interrupted
            try:
                proc.wait(timeout=1)
            except subprocess.TimeoutExpired:
                try:
                    current = json.loads(snapshot.read_text(encoding="utf-8"))
                except (ValueError, OSError):
                    continue
                if isinstance(current, list):
                    current = next(iter(current), None)
                if isinstance(current, dict):
                    progress(cell, stage=current.get("stage", ""), report=name + "/" + snapshot.name)
    if cell["layer"] == "provider" and (target / "matrix.json").is_file():
        result = json.loads((target / "matrix.json").read_text(encoding="utf-8"))[0]
        report = (target / result.get("report", "matrix.json")).resolve()
        if not report.is_relative_to(target.resolve()) or not report.is_file():
            report = target / "matrix.json"
        return {
            "status": result["status"],
            "seconds": result.get("seconds"),
            "checks": result.get("checks", {}),
            **{
                k: result[k]
                for k in (
                    "advertised_tools",
                    "tool_calls",
                    "http_operations",
                    "observed_options",
                    "input_tokens",
                    "declared_window",
                    "protocol",
                    "reported_input",
                    "reported_output",
                    "close_error",
                )
                if k in result
            },
            "detail": result.get("error", "")
            or ", ".join(k for k, v in result.get("checks", {}).items() if not v),
            "report": report.relative_to(directory.resolve()).as_posix(),
        }
    path = target / "result.json"
    result = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
    output = {
        "checks": result.get("checks", {}),
        "seconds": result.get("seconds"),
        "coverage_gaps": result.get("coverage_gaps", {}),
        **{
            k: result[k]
            for k in (
                "archive_digest",
                "archive_pairs",
                "archive_rows_per_turn",
                "reported_turn_input",
                "reported_turn_output",
            )
            if k in result
        },
    }
    if (target / "report.html").is_file():
        output["report"] = name + "/report.html"
    else:
        output["report"] = name + ".log"
    if not result.get("completed"):
        output.update(status="error", detail=result.get("refusal") or f"pytest={proc.returncode}; see {name}.log")
    elif result.get("outcome") == "limited" or (result.get("passed") and output["coverage_gaps"]):
        output.update(status="limited", detail=", ".join(output["coverage_gaps"]))
    elif not result["passed"] or proc.returncode:
        output.update(status="fail", detail=", ".join(k for k, ok in output["checks"].items() if not ok))
    else:
        output["status"] = "pass"
    return output


def run_matrix(
    entries, cases, directory, servers, profiles, *, previous=(), retry=False, parallel=3,
    max_seconds=3600, operator="",
):
    from tools.project_chat_provider import BUILTIN_ADAPTERS

    lock = threading.Lock()
    stop = threading.Event()
    run = {"operator": operator, "max_seconds": max_seconds}
    timer = threading.Timer(max_seconds, stop.set)

    def progress(cell, **updates):
        with lock:
            if any(cell.get(k) != v for k, v in updates.items()):
                cell.update(updates)
                persist(directory, cells, run)

    def worker(items):
        preflights = {}
        refusals = {}
        for cell, url, token, ca, entry in items:
            if stop.is_set():
                return
            route = (cell["transport"], cell["endpoint"], cell["layer"], cell["model"])
            workload_route = (*route, cell.get("profile"))
            repeated = next(
                (detail for detail, count in (refusals.get(route, ("", 0)), refusals.get(workload_route, ("", 0)))
                 if count >= 2),
                None,
            )
            if repeated:
                progress(cell, status="blocked", detail=f"repeated route refusal: {repeated}")
                continue
            name = f"{cell['server']}-{cell['transport']}-{cell['endpoint']}-{cell['case']}-{uuid.uuid4().hex[:8]}"
            progress(cell, status="running", evidence=name, report=name + ".log")
            print(f"{cell['server']} {cell['transport']} {cell['model']} {cell['case']}", flush=True)
            try:
                if (
                    cell["layer"] == "provider" and cell["transport"] == "api"
                    and not entry.get("suite") and entry.get("adapter", "openai") in BUILTIN_ADAPTERS
                ):
                    if route not in preflights:
                        probe = {
                            **cell, "case": "route-check", "evidence": name + "-route-check",
                            "load": {**cell["load"], "batches": 1, "records": 3, "max_tokens": 64},
                        }

                        def probe_progress(_cell, **updates):
                            progress(cell, stage="route-check", preflight_report=updates["report"])

                        preflights[route] = execute_cell(directory, probe, url, token, ca, entry, probe_progress, stop)
                    result = preflights[route]
                    progress(cell, preflight_report=result["report"], stage="")
                    if result["status"] != "pass":
                        progress(
                            cell, status="interrupted" if stop.is_set() else "blocked",
                            detail=result.get("detail") or "route preflight failed", report=result["report"],
                        )
                        continue
                updates = execute_cell(directory, cell, url, token, ca, entry, progress, stop)
            except (OSError, ValueError, KeyError, IndexError) as exc:
                updates = {"status": "error", "detail": f"worker: {type(exc).__name__}"}
            detail = updates.get("detail")
            tracked = updates["status"] == "error" and detail in ("HTTP 401", "HTTP 403", "HTTP 429")
            if not tracked:
                refusals.pop(route, None)
            if detail != "context-refused":
                refusals.pop(workload_route, None)
            if tracked or detail == "context-refused":
                key = route if tracked else workload_route
                previous_detail, count = refusals.get(key, ("", 0))
                refusals[key] = (detail, count + 1 if detail == previous_detail else 1)
            progress(cell, **updates)

    timer.start()
    try:
        cells, jobs = plan_matrix(
            entries, cases, directory, servers, profiles, previous=previous, retry=retry, stop=stop
        )
        persist(directory, cells, run)
        with concurrent.futures.ThreadPoolExecutor(max_workers=min(parallel, max(1, len(jobs)))) as pool:
            try:
                list(pool.map(worker, jobs.values()))
            except KeyboardInterrupt:
                stop.set()
                raise
        if stop.is_set():
            run["stop_reason"] = "run time limit reached"
            persist(directory, cells, run)
    finally:
        timer.cancel()
    measured = [c for c in cells if c["status"] != "not-applicable"]
    return bool(measured) and all(c["status"] == "pass" for c in measured)


@contextmanager
def writer_lock(directory):
    with (directory / ".writer.lock").open("a+b") as lock:
        if lock.tell() == 0:
            lock.write(b"0")
            lock.flush()
        lock.seek(0)
        try:
            if os.name == "nt":
                import msvcrt

                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            raise RuntimeError("another matrix worker owns this run") from exc
        yield  # closing the file also releases the OS lock on crashes


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("inventory", type=Path)
    parser.add_argument("--cases", nargs="+")
    parser.add_argument("--servers", nargs="+", help="execute only these inventory servers from this host")
    parser.add_argument(
        "--profiles",
        nargs="+",
        choices=("boundary", "stress", "native"),
        default=("boundary", "stress", "native"),
    )
    parser.add_argument("--output", type=Path)
    parser.add_argument("--parallel-servers", type=int, default=3)
    parser.add_argument("--operator", required=True, help="person responsible for monitoring and results")
    parser.add_argument("--max-minutes", type=int, default=60, help="time limit per invocation (default: 60)")
    parser.add_argument(
        "--resume", type=Path, help="continue an existing run without repeating completed cells"
    )
    parser.add_argument("--retry", action="store_true", help="also repeat failed or limited completed cells")
    args = parser.parse_args()
    spec = json.loads(args.inventory.read_text(encoding="utf-8-sig"))
    if spec.keys() - {"endpoints", "required_servers"}:
        parser.error("unexpected inventory fields")
    if args.parallel_servers < 1:
        parser.error("--parallel-servers must be positive")
    if not args.operator.strip() or args.max_minutes < 1:
        parser.error("--operator must be nonempty and --max-minutes must be positive")
    entries = inventory(spec["endpoints"])
    servers = dict.fromkeys((e["server"] for e in entries), False)
    servers.update(dict.fromkeys(spec.get("required_servers", []), True))
    if args.servers:
        if any(s not in servers for s in args.servers):
            parser.error("unknown requested server")
        servers = {s: servers[s] for s in args.servers}
        entries = [e for e in entries if e["server"] in servers]
    allowed = tuple(dict.fromkeys([*WORKLOAD, *(c for e in entries for c in e.get("cases", []))]))
    args.cases = args.cases or allowed
    if any(c not in allowed for c in args.cases):
        parser.error("unknown case")
    if not servers:
        parser.error("inventory contains no servers")
    if args.resume and args.output or args.retry and not args.resume:
        parser.error("--resume and --output are exclusive; --retry requires --resume")
    directory = (
        args.resume
        or args.output
        or ROOT / ".tmp" / "project-chat-eval" / ("matrix-" + uuid.uuid4().hex[:10])
    ).resolve()
    request = {
        "inventory": spec,
        "servers": list(servers),
        "cases": list(args.cases),
        "profiles": list(args.profiles),
        "seed": os.environ.get("STUDIO_EVAL_SEED", "41"),
        "engine": os.environ.get("STUDIO_EVAL_ENGINE", "chromium"),
        "initial_width": int(os.environ.get("STUDIO_EVAL_WIDTH", "1280")),
    }
    if not args.resume:
        directory.mkdir(parents=True, exist_ok=False)
    with writer_lock(directory):
        previous = []
        if args.resume:
            if json.loads((directory / "request.json").read_text(encoding="utf-8")) != request:
                parser.error("inventory or workload differs from the original run")
            if (directory / "matrix.json").exists():
                previous = json.loads((directory / "matrix.json").read_text(encoding="utf-8"))["cells"]
        else:
            (directory / "request.json").write_text(
                json.dumps(request, ensure_ascii=False, indent=2), encoding="utf-8"
            )
        print(directory, flush=True)
        passed = run_matrix(
            entries,
            tuple(dict.fromkeys(args.cases)),
            directory,
            servers,
            tuple(dict.fromkeys(args.profiles)),
            previous=previous,
            retry=args.retry,
            parallel=args.parallel_servers,
            max_seconds=args.max_minutes * 60,
            operator=args.operator.strip(),
        )
        return 0 if passed else 1


if __name__ == "__main__":
    sys.exit(main())
