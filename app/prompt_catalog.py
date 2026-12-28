"""Versioned server prompt overrides. Only the operator's offline CLI writes to this directory."""
import argparse
import difflib
import os
from pathlib import Path
import secrets
from string import Formatter
import sys
from studio_native import core

# name -> allowed and required substitutions
RULES = {
    "image_prompt": ((), ()), "image_prompt_snofs": ((), ()), "image_prompt_chroma": ((), ()),
    "image_prompt_fineview": ((), ()), "video_prompt": (("framing", "light", "seconds"), ()),
    "dub_shorten_system": ((), ()), "dub_shorten_task": (("max_chars", "length", "text"), ("max_chars", "text")),
    "protocol": ((), ()), "protocol_notes": (("part",), ("part",)),
    "ocr": ((), ()), "translate_text": (("lang", "source"), ("lang",)),
    "subs_translate": ((), ()), "subs_ru_hint": ((), ()), "kb_scenarios": ((), ()),
}
PUBLIC = ("image_prompt", "image_prompt_snofs", "image_prompt_chroma", "image_prompt_fineview", "protocol", "protocol_notes")


def effective(name, text):
    allowed, required = RULES[name]
    return core.effective_prompt(text, allowed, required, Formatter().parse)


def directory():
    root = os.getenv("STUDIO_PROMPT_DIR")
    if not root or not Path(root).is_absolute():
        raise ValueError("set STUDIO_PROMPT_DIR to an absolute path")
    return Path(root)


def versions(name):
    return core.prompt_version_files(name, RULES, directory)


def _history(name):
    return core.prompt_history([path.name for path in versions(name)])


def read(name, version=None):
    return core.prompt_read(name, version, RULES, directory)


def render(name, **values):
    if not os.getenv("STUDIO_PROMPT_DIR"):
        return None
    try:
        return core.prompt_render(name, values, RULES, directory, Formatter().parse)
    except (OSError, KeyError, ValueError, RecursionError):
        return None


def public():
    if not os.getenv("STUDIO_PROMPT_DIR"):
        return {}
    return core.prompt_public(PUBLIC, render)


def save(name, value):
    if value is not None:
        effective(name, value)
    root = directory()
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    _, revision = _history(name)
    content = core.json_bytes(value, ensure_ascii=False)
    core.prompt_publish(root, name, revision, content, secrets.token_hex(8), RULES)
    return revision


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("list", "show", "history", "set", "reset", "restore", "diff"))
    parser.add_argument("name", choices=RULES, nargs="?")
    parser.add_argument("version", nargs="?")
    args = parser.parse_args()
    action, name, version = args.action, args.name, args.version
    if action == "list":
        for key, (fields, required) in RULES.items():
            print(key, core.prompt_fields(fields, required))
        return
    if not name or action in ("restore", "diff") and not version:
        parser.error("specify name and required version")
    if action == "history":
        for revision in _history(name)[0]:
            print(revision)
    elif action == "show":
        print(read(name, version) or "")
    elif action == "diff":
        old, current = read(name, version) or "", read(name) or ""
        print("".join(difflib.unified_diff(old.splitlines(True), current.splitlines(True), version, "current")))
    else:
        text = None
        if action == "set":
            text = sys.stdin.buffer.read(64001).decode("utf-8-sig")
        elif action == "restore":
            text = read(name, version)
        print(save(name, text))


if __name__ == "__main__":
    try:
        main()
    except (ValueError, KeyError, OSError):
        raise SystemExit("Cannot read or validate the prompt version.") from None
