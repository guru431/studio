"""Ограниченные сводки штатных событий Codex. Без чтения файлов и записи текстов на диск."""

from .native import core

DIFF_MAX = core.CODEX_DIFF_MAX
FILES_MAX = core.CODEX_FILES_MAX
AGENTS_MAX = core.CODEX_AGENTS_MAX

patch_summary = core.codex_patch
children = core.codex_children
plan = core.codex_plan
