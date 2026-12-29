"""Эталон команд локального каталога шаблонов."""
import difflib

from .reference_agent_json import json_bytes
from .reference_assets import effective_prompt
from .reference_prompt_editions import prompt_publish, prompt_read, prompt_version_files
from .reference_prompt_rules import prompt_fields, prompt_history


def _history(name, rules, directory):
    return prompt_history([path.name for path in prompt_version_files(name, rules, directory)])


def prompt_save(name, value, rules, directory, parse, token):
    if value is not None:
        effective_prompt(value, *rules[name], parse)
    root = directory()
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    _, revision = _history(name, rules, directory)
    content = json_bytes(value, ensure_ascii=False)
    prompt_publish(root, name, revision, content, token(8), rules)
    return revision


def prompt_command(args, rules, directory, handlers):
    save, stdin, error = handlers
    action, name, version = args.action, args.name, args.version
    if action == "list":
        return [f"{key} {prompt_fields(fields, required)}" for key, (fields, required) in rules.items()]
    if not name or action in ("restore", "diff") and not version:
        error("specify name and required version")
        return []
    if action == "history":
        return _history(name, rules, directory)[0]
    if action == "show":
        return [prompt_read(name, version, rules, directory) or ""]
    if action == "diff":
        old = prompt_read(name, version, rules, directory) or ""
        current = prompt_read(name, None, rules, directory) or ""
        return ["".join(difflib.unified_diff(old.splitlines(True), current.splitlines(True), version, "current"))]
    text = None
    if action == "set":
        text = stdin.buffer.read(64001).decode("utf-8-sig")
    elif action == "restore":
        text = prompt_read(name, version, rules, directory)
    return [save(name, text)]
