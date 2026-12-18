"""Контракты локальных процессов и клиентов моста. Внешние службы не вызываются."""
import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1] / "studio_agent"


def test_git_commands_use_the_project_policy():
    for path in ROOT.glob("*.py"):
        for fn in ast.walk(ast.parse(path.read_bytes())):
            if not isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            for node in ast.walk(fn):
                if not (isinstance(node, ast.List) and node.elts and isinstance(node.elts[0], ast.Constant)
                        and node.elts[0].value == "git"):
                    continue
                if path.name == "selfcheck.py" and ast.literal_eval(node) == ["git", "--version"]:
                    continue
                command = ast.unparse(node)
                assert "SAFE" in command and "OFFLINE" in ast.unparse(fn), (path.name, fn.name)


def test_http_openers_declare_redirect_and_destination_policies():
    for path in ROOT.glob("*.py"):
        source = path.read_text(encoding="utf-8")
        for call in ast.walk(ast.parse(source)):
            if not isinstance(call, ast.Call):
                continue
            name = ast.unparse(call.func).split(".")[-1]
            assert name != "urlopen", path.name
            if name == "build_opener":
                assert "Redirect" in ast.unparse(call), path.name
                # Привязка и обновление используют адрес Studio, выбранный владельцем на машине.
                assert "HOSTS" in source or path.name in {"enroll.py", "updater.py"}, path.name
