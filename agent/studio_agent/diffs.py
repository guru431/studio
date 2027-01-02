"""Правки из протоколов CLI; файлы не читаются, отсутствующий старый текст не выдумывается."""

from .native import core

MAX_CHARS = core.DIFF_MAX_CHARS
MAX_FILES = core.DIFF_MAX_FILES
change = core.diff_change
for_tool = core.tool_changes
codex = core.codex_changes
acp = core.acp_changes
