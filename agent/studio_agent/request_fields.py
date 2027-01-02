"""Форматы полей просьб и имена помощников по протоколу моста."""

ID_MAX = 64  # длиннее — без ответа: такой id не вернуть
TURN_TEXT_MAX = 100_000
STEER_RECEIPT_SEC = 1800
STEER_RECEIPTS_MAX = 1000
UNSENT_MAX = 200
NAMES = {"codex": "Codex", "opencode": "OpenCode", "deepseek": "DeepSeek Harness",
         "antigravity": "Antigravity CLI", "pi": "Pi Coding Agent"}
