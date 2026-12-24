"""Replay the same browser workload against a reference gateway or an installed local model."""

import json
import hashlib
import os
import secrets
import uuid
from contextlib import suppress
from pathlib import Path

import pytest

from browser import CHROMIUM_ARGS, find_browser, run_playwright
from live_app import localhost_tls, start_live_app
from project_chat_cases import BATCHES, CASES, ORACLE_VERSION as BASE_ORACLE_VERSION, VERSION, build, check_file, corpus_digest
from project_chat_challenges import NAMES, ORACLE_VERSION, build_challenge
from project_chat_reference import install


def launch_browser(driver, pw, engine):
    executable = find_browser() if engine == "chromium" else None
    try:
        return getattr(driver, engine).launch(
            executable_path=executable, args=CHROMIUM_ARGS if engine == "chromium" else []
        )
    except pw.Error as exc:
        if executable is None and "Executable doesn't exist" in str(exc):
            pytest.skip(f"Install the {engine} browser for this Playwright version")
        raise


@pytest.mark.parametrize(
    "name", ("dialog", "reconnect", "isolation", "office", "archive", "stop") + CASES + NAMES
)
@pytest.mark.parametrize(
    "mode",
    [
        pytest.param("reference", marks=[pytest.mark.integration, pytest.mark.timeout(180)]),
        pytest.param("reference-mcp", marks=[pytest.mark.integration, pytest.mark.timeout(180)]),
        pytest.param("model", marks=[pytest.mark.manual, pytest.mark.timeout(18_000)]),
    ],
)
def test_project_chat_workload(tmp_path, monkeypatch, name, mode):
    from project_chat_run import Report, exercise, exercise_challenge
    from project_chat_ui_cases import (
        exercise_dialog,
        exercise_isolation,
        exercise_reconnect,
        exercise_office,
        exercise_stop,
    )
    from project_chat_challenges import VERSION as challenge_version
    import chat
    import chat_stream
    import connections
    import mcp_client
    import release
    import playwright.sync_api as pw

    seed = int(os.environ.get("STUDIO_EVAL_SEED", "41"))
    window = int(os.environ.get("STUDIO_EVAL_WINDOW", "12288"))
    max_tokens = int(os.environ.get("STUDIO_EVAL_MAX_OUTPUT", "2048"))
    batches = int(os.environ.get("STUDIO_EVAL_BATCHES", str(BATCHES)))
    records = int(os.environ.get("STUDIO_EVAL_RECORDS", "80"))
    thinking = os.environ.get("STUDIO_EVAL_THINKING", "1")
    assert thinking in ("0", "1"), "STUDIO_EVAL_THINKING must be 0 or 1"
    assert batches > 0 and max_tokens > 0 and 3 <= records <= 1800
    if name in NAMES:
        case = build_challenge(name, seed, batches, records)
    else:
        case = build(name if name in CASES else "stock", seed, batches, records)
    assert window > 0
    reference = mode != "model"
    transport = (
        ("mcp" if mode == "reference-mcp" else "api")
        if reference
        else os.environ.get("STUDIO_EVAL_TRANSPORT", "api")
    )
    assert transport in ("api", "mcp")
    model, conn, mcp_server = "local-gemma-abl", None, None
    if mode == "model":
        model = os.environ.get("STUDIO_EVAL_MODEL")
        url, token = os.environ.get("STUDIO_EVAL_GATEWAY"), os.environ.get("STUDIO_EVAL_TOKEN")
        no_token = transport == "mcp" and os.environ.get("STUDIO_EVAL_AUTH") == "none"
        if not (model and url and (token or no_token)):
            pytest.skip("set STUDIO_EVAL_MODEL, STUDIO_EVAL_GATEWAY and STUDIO_EVAL_TOKEN")
        if transport == "mcp":
            mcp_server = mcp_client.ServerIn(
                name="Приёмка MCP",
                url=url,
                token=token,
                headers=json.loads(os.environ.get("STUDIO_EVAL_HEADERS") or "{}"),
            )
        else:
            kind = os.environ.get("STUDIO_EVAL_KIND", "srvllm")
            conn = connections.ConnIn(
                name="Приёмка",
                kind="openai" if kind == "s06" else kind,
                s06=kind == "s06",
                base_url=url,
                token=token,
                local_models=True,
                sections=["chat"],
            )
    elif transport == "mcp":
        from test_mcp import URL, TOKEN

        model = "chat-b"
        mcp_server = mcp_client.ServerIn(name="Приёмка MCP", url=URL, token=TOKEN)
    root = Path(__file__).resolve().parents[1]
    source = hashlib.sha256()
    for relative in (
        "app/chat.py",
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
        "app/mcp_sections.py",
        "app/chat_continue.py",
        "app/chat_pending.py",
        "app/static/js/chat.js",
        "app/static/js/chat-list.js",
        "app/static/js/menu.js",
        "app/static/js/status-bar.js",
    ):
        source.update(relative.encode())
        source.update((root / relative).read_bytes())
    series_root = Path(os.environ.get("STUDIO_EVAL_SERIES_DIR") or root / ".tmp" / "project-chat-eval")
    directory = series_root / f"{mode}-{name}-{uuid.uuid4().hex[:10]}"
    if not reference and os.environ.get("STUDIO_EVAL_RESULT_DIR"):
        directory = Path(os.environ["STUDIO_EVAL_RESULT_DIR"])
    server = "reference" if reference else os.environ.get("STUDIO_EVAL_SERVER", "custom")
    engine = os.environ.get("STUDIO_EVAL_ENGINE", "chromium")
    width = int(os.environ.get("STUDIO_EVAL_WIDTH", "1280"))
    assert engine in ("chromium", "firefox", "webkit") and width > 0
    endpoint = "reference" if reference else os.environ.get("STUDIO_EVAL_ENDPOINT", server)
    profile = os.environ.get("STUDIO_EVAL_PROFILE", "boundary")
    turn_timeout = int(os.environ.get("STUDIO_EVAL_TURN_TIMEOUT", "3600" if profile == "native" else "900"))
    assert turn_timeout > 0
    shared = transport == "mcp" and (
        name == "isolation" if reference else os.environ.get("STUDIO_EVAL_SHARED") == "1"
    )
    report = Report(
        directory,
        mode="reference" if reference else mode,
        server=server,
        endpoint=endpoint,
        transport=transport,
        shared=shared,
        case=name,
        model=model,
        studio=release.VERSION,
        engine=engine,
        initial_width=width,
        version=VERSION if name in CASES else challenge_version,
        seed=seed,
        oracle_version=ORACLE_VERSION if name in NAMES else BASE_ORACLE_VERSION,
        scoring_version=2,
        window=window,
        batches=batches,
        records=records,
        temperature=0,
        profile=profile,
        turn_timeout=turn_timeout,
        source_digest=source.hexdigest(),
        corpus_digest=corpus_digest(case),
        thinking=thinking == "1",
        max_tokens=max_tokens,
    )
    print(f"Project chat evidence: {directory}", flush=True)
    password = secrets.token_urlsafe(24)
    completed = False
    try:
        cert, key = os.getenv("STUDIO_EVAL_TLS_CERT"), os.getenv("STUDIO_EVAL_TLS_KEY")
        if bool(cert) != bool(key):
            raise ValueError("set both STUDIO_EVAL_TLS_CERT and STUDIO_EVAL_TLS_KEY for localhost")
        tls = (Path(cert), Path(key)) if cert else localhost_tls(tmp_path) if engine != "chromium" else None
        report.settings["browser_tls"] = (
            "trusted-localhost" if cert else "ephemeral-localhost" if tls else "http-localhost"
        )
        if os.environ.get("STUDIO_EVAL_PDF_IMAGE"):
            monkeypatch.setenv("STUDIO_MD2PDF", str(root / "tools/project_chat_pdf_container.py"))
            report.settings["pdf_renderer"] = "offline-studio-container"
        monkeypatch.setattr(chat_stream, "_events", report.observe_sse(chat_stream._events))
        monkeypatch.setattr(chat.StreamTask, "_round", report.observe_round(chat.StreamTask._round))
        live = start_live_app(
            tmp_path,
            tls=tls,
            chat_connection=conn,
            chat_model=model,
            password=password,
            mcp_server=mcp_server,
            reference_mcp=reference and transport == "mcp",
            mcp_shared=shared,
            ca_file=None if reference else os.environ.get("STUDIO_EVAL_CA") or None,
            http_hooks={"request": [report.upstream_request], "response": [report.upstream_response]},
        )
        try:
            if reference:
                install(live.gw, case, transport, report)
            with (
                run_playwright(pw) as driver,
                launch_browser(driver, pw, engine) as browser,
                browser.new_context(
                    ignore_https_errors=bool(tls and not cert),
                    viewport={"width": width, "height": 900},
                    has_touch=width < 600,
                    is_mobile=width < 600 and engine != "firefox",
                ) as context,
            ):
                report.settings["browser_version"] = browser.version
                report.event("browser", engine=engine, version=browser.version, width=width)
                page = context.new_page()
                page.goto(live.url)
                try:
                    special = {
                        "dialog": exercise_dialog,
                        "isolation": exercise_isolation,
                        "reconnect": exercise_reconnect,
                        "office": exercise_office,
                        "stop": exercise_stop,
                    }
                    run = special.get(name, exercise if name in CASES else exercise_challenge)
                    if name == "archive":
                        from project_chat_archive_eval import exercise_archive

                        exercise_archive(page, report, case, model, password, window, live.mcp_id, live)
                    else:
                        run(page, report, case, model, password, window, live.mcp_id)
                except Exception as exc:
                    if "/login" not in page.url:
                        report.event("failure", message=str(exc))
                        with suppress(pw.Error):
                            page.screenshot(path=directory / "failure.png", timeout=5000)
                    raise
        finally:
            live.stop()
        completed = True
    finally:
        report.finish(completed)
    assert report.checks and all(report.checks.values()), (
        f"{[k for k, ok in report.checks.items() if not ok]} — {directory}"
    )
    expected_gaps = {"file-upload"} if mode == "reference-mcp" and name == "translations" else set()
    assert set(report.gaps) == expected_gaps, f"coverage gaps: {list(report.gaps)} — {directory}"


def test_oracle_rejects_stale_decisions_and_lost_context():
    case = build("stock")
    wrong = dict(case.metadata, holds=case.holds[1:], total=case.total + 1)
    assert check_file(case, "manifest.json", json.dumps(wrong).encode()) == ["holds", "total"]
    assert check_file(case, "result.csv", b"site,qty\nW,0\n") == ["rows"]
    assert check_file(case, "manifest.json", b"{}{}") == ["JSONDecodeError"]
