"""Контракты локальных процессов и клиентов моста. Внешние службы не вызываются."""
import ast
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1] / "studio_agent"


@pytest.mark.parametrize("path", sorted(ROOT.glob("*.py")), ids=lambda path: path.name)
def test_process_contracts(path):
    """Один раз разбираем модуль и обходим дерево со стеком объемлющих функций."""
    source = path.read_text(encoding="utf-8")
    stack = [(ast.parse(source), ())]
    while stack:
        node, functions = stack.pop()
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            functions += (node,)
        elif isinstance(node, ast.Call):
            name = node.func.id if isinstance(node.func, ast.Name) else getattr(node.func, "attr", None)
            assert name != "urlopen"
            if name == "build_opener":
                assert "Redirect" in ast.unparse(node)
                # Привязка и обновление используют адрес Studio, выбранный владельцем на машине.
                assert "HOSTS" in source or path.name in {"enroll.py", "updater.py"}
        elif (isinstance(node, ast.List) and node.elts and isinstance(node.elts[0], ast.Constant)
              and node.elts[0].value == "git"):
            if path.name != "selfcheck.py" or ast.literal_eval(node) != ["git", "--version"]:
                for fn in functions:
                    assert "SAFE" in ast.unparse(node) and "OFFLINE" in ast.unparse(fn), fn.name
        stack.extend((child, functions) for child in ast.iter_child_nodes(node))
