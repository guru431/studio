"""Именованные режимы доступа; меняются только явным выбором владельца в студии."""

from .native import core

CLAUDE = ("default", "auto", "acceptEdits", "plan", "bypassPermissions", "dontAsk")
CODEX = ("read-only", "workspace-write", "danger-full-access")
OPENCODE = ("default", "auto")
DEEPSEEK = ("default", "read-only", "workspace-write", "danger-full-access")
ANTIGRAVITY = ("default", "danger-full-access")
PI = ("default", "read-only", "danger-full-access")


def valid(engine, value):
    allowed = {"claude": CLAUDE, "studio": CLAUDE, "codex": CODEX, "opencode": OPENCODE, "deepseek": DEEPSEEK,
               "antigravity": ANTIGRAVITY, "pi": PI}.get(engine, ())
    return value is None or isinstance(value, str) and value in allowed


def codex_start(value):
    """Пресеты студии: никакой подмены настроек при отсутствии явного выбора."""
    return core.codex_policy(value, False)


def codex_turn(value):
    return core.codex_policy(value, True)


codex_value = core.codex_value
token_usage = core.token_usage
context = core.provider_context
claude_cache_ttl = core.claude_cache_ttl
