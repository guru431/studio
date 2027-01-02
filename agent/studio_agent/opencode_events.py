"""Проверка расширений ACP OpenCode; содержимое остаётся только в памяти хода."""

import re

from .native import core

SESSION_ID = re.compile(core.OPENCODE_SESSION_ID)

child_meta = core.opencode_child_meta
child = core.opencode_child
child_status = core.opencode_child_status
commands = core.opencode_commands
status = core.opencode_status
