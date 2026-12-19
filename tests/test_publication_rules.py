"""Локальные правила проверки перед публичным push. В журнал выводятся только номера строк."""
from pathlib import Path
import re
import shutil
import subprocess

import pytest

ROOT = Path(__file__).resolve().parents[1]


def test_local_publication_rules():
    deny = ROOT / ".github-push-deny"
    sanitize = ROOT / ".sanitize-patterns"
    if not deny.exists() and not sanitize.exists():
        return
    git = shutil.which("git")
    grep = shutil.which("grep") or (Path(git).resolve().parents[1] / "usr/bin/grep.exe" if git else None)
    rules = []
    for path in (deny, sanitize):
        assert path.is_file(), path.name
        for number, line in enumerate(path.read_text(encoding="utf-8-sig").splitlines(), 1):
            if not line.strip() or line.lstrip().startswith("#"):
                continue
            try:
                pattern = re.compile(line)
            except re.error:
                pytest.fail(f"{path.name}, строка {number}: синтаксис регулярного выражения", pytrace=False)
            if path == deny:
                rules.append(pattern)
        assert grep and subprocess.run([grep, "-E", "-f", path], input=b"", stdout=subprocess.DEVNULL,
                                       stderr=subprocess.DEVNULL, timeout=5).returncode in (0, 1), path.name
    names = [".env", "app/.env.test", "client/test.local.py", "client/test.local.ps1", ".github-push-deny",
             ".sanitize-patterns.local", "docs/private/example.md", "deploy/local-profile.sh", "SPARK_CARDS.md",
             "Ideas-archive.PDF", "FINDINGS.md", ".tmp/test", ".cache/test", "dist/example"]
    result = subprocess.run(["git", "check-ignore", "--stdin"], input=("\n".join(names) + "\n").encode(),
                            stdout=subprocess.PIPE, cwd=ROOT, timeout=5, check=True)
    assert set(result.stdout.decode().splitlines()) == set(names)
    for name in names:
        assert any(p.search(name) for p in rules), name
