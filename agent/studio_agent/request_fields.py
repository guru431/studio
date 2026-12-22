"""Форматы полей просьб и имена помощников по протоколу моста."""
import re

ID = re.compile(r"[0-9a-f]{16}")
ID_MAX = 64  # длиннее — без ответа: такой id не вернуть
SESSION = re.compile(r"[0-9a-f]{32}")
VERSION = re.compile(r"[0-9a-f]{64}")
TURN_TEXT_MAX = 100_000
STEER_RECEIPT_SEC = 1800
STEER_RECEIPTS_MAX = 1000
UNSENT_MAX = 200
NAMES = {"codex": "Codex", "opencode": "OpenCode", "deepseek": "DeepSeek Harness",
         "antigravity": "Antigravity CLI", "pi": "Pi Coding Agent"}
