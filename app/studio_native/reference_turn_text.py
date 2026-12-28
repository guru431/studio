"""Эталон буфера и ограничений серверного ответа."""


class TurnText:
    def __init__(self, text=""):
        self.text = text

    def __len__(self):
        return len(self.text)

    def append(self, piece):
        self.text += piece

    def needs_space(self):
        return bool(self.text and not self.text[-1].isspace())

    def replace_tail(self, length, replacement):
        self.text = self.text[:len(self.text) - length] + replacement

    def clip(self, maximum, mark):
        if len(self.text) <= maximum:
            return False
        self.text = self.text[:maximum] + mark
        return True


def turn_thought(task, now):
    if not task.reasoning:
        return None, None
    running = now() - task.think_from if task.think_from is not None else 0.0
    return task.reasoning.text, task.reasoning_sec + running


def turn_thought_end(task, now):
    if task.think_from is not None:
        task.reasoning_sec += now() - task.think_from
        task.think_from = None


def turn_card_wait(previous, now, holding, maximum):
    shown, counted = previous or (now, now)
    if holding:
        counted = now
    if now - counted >= maximum:
        return None
    return (shown, counted), now - shown


def turn_output_full(params, limit, reserve):
    output = max(params.get("max_tokens", 0), params.get("max_completion_tokens", 0))
    return limit is not None and output >= limit - reserve


def turn_scan_failure(rows, count, label):
    failed = next((r for r in rows if r["state"] in ("error", "cancelled")), None)
    if len(rows) < count or failed is not None:
        return f"{label}: {'документ удалён' if failed is None else failed['detail']}"
