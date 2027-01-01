"""Compatibility and access contracts that can be checked without running a user workload."""
import ast
from functools import cache
from graphlib import TopologicalSorter
import importlib.util
from pathlib import Path
import re
import shutil
import subprocess
import sys

import pytest

ROOT = Path(__file__).resolve().parents[1]
APP = ROOT / "app"


UNAVAILABLE = {"annotationlib", "compression", "string.templatelib", "concurrent.interpreters"}
MODULES = {file.stem: file for file in sorted(APP.glob("*.py"))}


@cache
def _module(path):
    # Синтаксис, импорты и владельцы коллекций проверяются в одном процессе. Деревья не храним.
    imports, caches = set(), set()
    empty = {"{}", "[]", "dict()", "set()", "list()", "deque()", "OrderedDict()", "WeakValueDictionary()"}
    for node in ast.parse(path.read_bytes(), str(path), feature_version=(3, 13)).body:
        if isinstance(node, ast.Import):
            imports.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            imports.add(node.module)
        elif isinstance(node, (ast.Assign, ast.AnnAssign)) and node.value and ast.unparse(node.value) in empty:
            target = node.target if isinstance(node, ast.AnnAssign) else node.targets[0]
            if isinstance(target, ast.Name):
                caches.add(f"{path.stem}.{target.id}")
    return imports, caches


@pytest.mark.parametrize("name", list(MODULES))
def test_server_module_runs_on_supported_python(name):
    imports, _ = _module(MODULES[name])
    assert not imports & UNAVAILABLE


def test_module_caches_have_a_reset_or_a_resource_owner():
    import lifecycle
    explicit = {f"{module}.{name}" for module, names in lifecycle.CACHE_NAMES.items() for name in names.split()}
    # Эти коллекции владеют задачами, таймерами или открытыми соединениями. Их закрывают владельцы.
    explicit.update("bridge.LINKS bridge.WATCHERS bridge.INITIATORS bridge.TURN_REQUESTS bridge.CARDS bridge.TASKS "
                    "bridge.FORGET_HOOKS knowledge.WORKER my_files.LINK_SNAPSHOTS owui_link.LINKS push.ON_SCREEN "
                    "push.TASKS state.PINNED state.RETIRED totp.TASKS".split())
    for file in MODULES.values():
        assert _module(file)[1] <= explicit


@pytest.mark.parametrize(("directory", "minor"), [("agent/studio_agent", 13), ("client", 8)])
def test_source_runs_on_the_supported_python(directory, minor):
    for path in (ROOT / directory).glob("*.py"):
        if ".local." in path.name:
            continue
        tree = ast.parse(path.read_bytes(), str(path), feature_version=(3, minor))
        for node in tree.body:
            if isinstance(node, ast.Import):
                assert not {alias.name for alias in node.names} & UNAVAILABLE, path.name
            elif isinstance(node, ast.ImportFrom):
                assert node.module not in UNAVAILABLE, path.name
        if minor == 8 and not any(isinstance(n, ast.ImportFrom) and n.module == "__future__" and
                                  any(a.name == "annotations" for a in n.names) for n in tree.body):
            for node in ast.walk(tree):
                annotation = getattr(node, "annotation", None) or getattr(node, "returns", None)
                if annotation:
                    for part in ast.walk(annotation):
                        assert not isinstance(part, ast.BinOp) or not isinstance(part.op, ast.BitOr), path.name
                        assert not (isinstance(part, ast.Subscript) and isinstance(part.value, ast.Name)
                                    and part.value.id in {"list", "tuple", "dict", "set", "frozenset", "type"}), path.name


@pytest.mark.parametrize("library", [None, "API = 12"])
def test_native_loader_rejects_missing_or_incompatible_core(tmp_path, monkeypatch, library):
    loader = shutil.copy(APP / "studio_native" / "__init__.py", tmp_path)
    if library:
        (tmp_path / "_core.py").write_text(library, encoding="utf-8")
    spec = importlib.util.spec_from_file_location("test_studio_native", loader)
    package = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, spec.name, package)
    try:
        with pytest.raises(ImportError, match=r"app/studio_native/build\.py"):
            spec.loader.exec_module(package)
    finally:
        sys.modules.pop(spec.name + "._core", None)


def test_live_sql_inserts_name_the_columns():
    positional = re.compile(r"\bINSERT(?: OR \w+)? INTO \w+\s+(?:VALUES|SELECT)\b", re.I)
    chat_insert = re.compile(r"INSERT\s+(?:OR\s+\w+\s+)?INTO\s+chats\b(\s*\(([^)]*)\))?", re.I)
    native = APP / "studio_native"
    sources = [*APP.glob("*.py"), *(native / "src").rglob("*.rs")]
    found_native_chat_insert = False
    for path in sources:
        if path == native / "src" / "db_migrations.rs":
            continue
        source = path.read_bytes()
        if b"insert" not in source.lower():
            continue
        text = source.decode("utf-8")
        assert not positional.search(text), path.name
        for match in chat_insert.finditer(text):
            # A new dialog without seen never becomes unread. NULL is reserved for old rows.
            columns = re.split(r"[\s,\"']+", match.group(2) or "")
            assert "seen" in columns, path.name
            found_native_chat_insert |= path.suffix == ".rs"
    assert found_native_chat_insert


def test_server_modules_have_no_top_level_import_cycles():
    graph = {name: _module(file)[0] & MODULES.keys() for name, file in MODULES.items()}
    TopologicalSorter(graph).prepare()


@pytest.mark.integration  # Node.js разбирает весь набор модулей страницы, под xdist замерено 1,03–1,49 с.
def test_browser_storage_dialogs_and_errors_follow_their_contracts():
    node = shutil.which("node")
    if node is None:
        pytest.skip("Node.js is required for JavaScript checks")
    subprocess.run([node, "--expose-internals", Path(__file__).with_name("check_js_guards.cjs"), APP / "static"],
                   check=True, timeout=15)


def test_new_encryption_writers_have_a_backup_category_or_an_ephemeral_lifetime():
    import manage
    permanent = {
        "knowledge_records": "knowledge_files", "media_proxy": "media_proxy", "my_files": "file_links",
        "owui_tokens": "owui", "project_links": "file_links", "yandex_disk": "yandex_disk",
    }
    # Include callbacks passed to PyO3 as well as direct calls. Ignore prose in comments and docstrings.
    writers = set()
    for path in APP.glob("*.py"):
        source = path.read_bytes()
        if b"encrypt" not in source:
            continue
        tree = ast.parse(source, str(path))
        if any(isinstance(node, ast.Attribute) and node.attr == "encrypt" and
               isinstance(node.value, ast.Name) and node.value.id == "security" for node in ast.walk(tree)):
            writers.add(path.stem)
    assert writers == permanent.keys()

    # PyO3 also obtains encrypt directly, including for the encrypted pending turn.
    native = {
        "chat_publication": "shares", "chat_resume": "pending",
        "cleaner_gateway": "cleaner", "integration_cleaner": "cleaner", "personal_delivery": "file_links",
        "integration_manual": "cleaner", "integration_accounts": "owui",
        "session_keys": "totp", "conversation_services/shares": "shares",
        "conversation_services/memory": "memory", "conversation_services/file_links": "file_links",
        "integrations_api/cleaner": "cleaner_gateway", "integrations_api/mcp": "mcp",
        "integrations_api/providers": "tokens", "integrations_api/work": "work_items",
        "processing_api/workbench": "media_proxy", "server_api/copies": "mirrors",
        "server_api/notifications": "notifications",
        "server_api/directory": ("ldap", "smtp"), "server_api/owner": "exa_keys", "server_api/studio_cli": "studio_cli",
    }
    # Web Push encrypts the message, rotation rewrites existing fields, media jobs have a temporary proxy snapshot.
    other = {"notice_delivery", "snapshot_verification", "workbench_requests",
             "integrations_api/mcp_sections", "processing_api/voices", "server_api/installers"}  # временные билеты и проба голоса
    calls = re.compile(rb'\.(?:getattr|call_method[01]?)\s*\(\s*"encrypt"')
    root = APP / "studio_native" / "src"
    writers = {path.relative_to(root).with_suffix("").as_posix() for path in root.rglob("*.rs")
               if calls.search(path.read_bytes())}
    assert writers == native.keys() | other
    fields = {field for value in native.values() for field in ((value,) if isinstance(value, str) else value)}
    assert set(permanent.values()) | fields <= {name for name, _, _ in manage._ENCRYPTED_COLUMNS}
