"""Compatibility and access contracts that can be checked without running a user workload."""
import ast
from pathlib import Path
import re
import shutil
import subprocess

import pytest

ROOT = Path(__file__).resolve().parents[1]
APP = ROOT / "app"


@pytest.mark.parametrize(("directory", "minor"), [("app", 13), ("agent/studio_agent", 13), ("client", 8)])
def test_source_runs_on_the_supported_python(directory, minor):
    unavailable = {"annotationlib", "compression", "string.templatelib", "concurrent.interpreters"}
    for path in (ROOT / directory).glob("*.py"):
        if ".local." in path.name:
            continue
        tree = ast.parse(path.read_bytes(), str(path), feature_version=(3, minor))
        for node in tree.body:
            if isinstance(node, ast.Import):
                assert not {alias.name for alias in node.names} & unavailable, path.name
            elif isinstance(node, ast.ImportFrom):
                assert node.module not in unavailable, path.name
        if minor == 8 and not any(isinstance(n, ast.ImportFrom) and n.module == "__future__" and
                                  any(a.name == "annotations" for a in n.names) for n in tree.body):
            for node in ast.walk(tree):
                annotation = getattr(node, "annotation", None) or getattr(node, "returns", None)
                if annotation:
                    for part in ast.walk(annotation):
                        assert not isinstance(part, ast.BinOp) or not isinstance(part.op, ast.BitOr), path.name
                        assert not (isinstance(part, ast.Subscript) and isinstance(part.value, ast.Name)
                                    and part.value.id in {"list", "tuple", "dict", "set", "frozenset", "type"}), path.name


def test_live_sql_inserts_name_the_columns():
    positional = re.compile(r"\bINSERT(?: OR \w+)? INTO \w+\s+(?:VALUES|SELECT)\b", re.I)
    for path in APP.glob("*.py"):
        if path.name != "db_migrations.py":
            assert not positional.search(path.read_text(encoding="utf-8")), path.name


def test_import_cycles_do_not_expand():
    modules = {file.stem: file for file in APP.glob("*.py")}
    graph = {}
    for name, file in modules.items():
        imports = set()
        for node in ast.parse(file.read_bytes()).body:
            if isinstance(node, ast.Import):
                imports.update(alias.name for alias in node.names)
            elif isinstance(node, ast.ImportFrom):
                imports.add(node.module)
        graph[name] = imports & modules.keys()

    def reachable(name):
        reached, pending = set(), list(graph[name])
        while pending:
            other = pending.pop()
            if other not in reached:
                reached.add(other)
                pending.extend(graph[other] - reached)
        return reached

    paths = {name: reachable(name) for name in graph}
    existing = [set(group.split()) for group in (
        "access cleaner_route connections sections upstream",
        "chat chat_info chat_list chat_parts chat_pending chat_stream chat_summary chat_tools mcp_files ocr",
        "mcp_client mcp_sources", "owui owui_link")]
    for name, reachable_modules in paths.items():
        cycle = {m for m in reachable_modules if name in paths[m]}
        assert not cycle or any(cycle <= group for group in existing), sorted(cycle)


def test_browser_storage_dialogs_and_errors_follow_their_contracts():
    node = shutil.which("node")
    if node is None:
        pytest.skip("Node.js is required for JavaScript checks")
    subprocess.run([node, "--expose-internals", Path(__file__).with_name("check_js_guards.cjs"), APP / "static"],
                   check=True, timeout=15)


def test_new_encryption_writers_have_a_backup_category_or_an_ephemeral_lifetime():
    import manage
    permanent = {
        "account_mail": "smtp", "account_profile": "exa_keys", "chat_pending": "pending", "chat_shares": "shares",
        "cleaner_client": "cleaner", "cleaner_manual": "cleaner", "cleaner_route": "cleaner_gateway",
        "connections": "tokens", "knowledge_records": "knowledge_files", "ldap_auth": "ldap", "mcp_client": "mcp",
        "media_proxy": "media_proxy", "memory": "memory", "mirror_groups": "mirrors", "my_files": "file_links",
        "ntfy": "notifications", "owui": "owui", "owui_tokens": "owui", "project_links": "file_links",
        "push": "notifications", "studio_cli": "studio_cli", "totp": "totp", "yandex_disk": "yandex_disk",
    }
    # Установочный билет моста, билет MCP, снимок прокси задания и временная проба голоса.
    ephemeral = {"agents", "mcp_sections", "media_workbench", "voices"}
    writers = {file.stem for file in APP.glob("*.py") if "security.encrypt(" in file.read_text(encoding="utf-8")}
    assert writers == permanent.keys() | ephemeral
    assert set(permanent.values()) <= {name for name, _, _ in manage._ENCRYPTED_COLUMNS}
