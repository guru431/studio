"""Versioned server prompt overrides. Only the operator's offline CLI writes to this directory."""
import argparse
import difflib
import json
import os
from pathlib import Path
import re
from string import Formatter
import sys
import tempfile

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
    if not isinstance(text, str) or len(text) > 16000 or "\x00" in text:
        raise ValueError("invalid template")
    lines = []
    enabled = True
    for line in text.splitlines():
        if line.startswith("## "):
            enabled = not line.startswith(("## [off] ", "## [выкл] "))
        if enabled:
            lines.append(line)
    value = "\n".join(lines).strip()
    fields = set()
    for _, key, fmt, conversion in Formatter().parse(value):
        if key is not None:
            if key not in allowed or fmt or conversion:
                raise ValueError("invalid substitution")
            fields.add(key)
    if not set(required).issubset(fields):
        raise ValueError("missing substitution")
    return value


def directory():
    root = os.getenv("STUDIO_PROMPT_DIR")
    if not root or not Path(root).is_absolute():
        raise ValueError("set STUDIO_PROMPT_DIR to an absolute path")
    return Path(root)


def versions(name):
    if name not in RULES:
        raise ValueError("unknown template")
    return sorted(directory().glob(name + ".[0-9]" + "[0-9]"*7 + ".json"))


def read(name, version=None):
    if name not in RULES or version is not None and not re.fullmatch("[0-9]{8}", version):
        raise ValueError("invalid version")
    path = directory() / (name + "." + (version or "current") + ".json")
    if not path.exists() and not version:
        return None
    if path.is_symlink() or path.stat().st_size > 100000:
        raise ValueError("invalid file")
    return json.loads(path.read_text(encoding="utf-8"))


def render(name, **values):
    if not os.getenv("STUDIO_PROMPT_DIR"):
        return None
    try:
        text = read(name)
        return effective(name, text).format(**values) if text is not None else None
    except (OSError, KeyError, ValueError, RecursionError):
        return None


def public():
    if not os.getenv("STUDIO_PROMPT_DIR"):
        return {}
    prompts = {k: v for k in PUBLIC if (v := render(k, part="{part}")) is not None}
    return {"tool_prompts": prompts} if prompts else {}


def save(name, value):
    if value is not None:
        effective(name, value)
    root = directory()
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    records = versions(name)
    n = 1 + (int(records[-1].name.split(".")[1]) if records else 0)
    content = json.dumps(value, ensure_ascii=False).encode("utf-8")
    record = root / f"{name}.{n:08}.json"
    with record.open("xb") as stream:
        stream.write(content)
    with tempfile.NamedTemporaryFile(dir=root, delete=False) as tmp:
        tmp.write(content)
    try:
        os.replace(tmp.name, root / (name + ".current.json"))
    finally:
        Path(tmp.name).unlink(missing_ok=True)
    return f"{n:08}"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("list", "show", "history", "set", "reset", "restore", "diff"))
    parser.add_argument("name", choices=RULES, nargs="?")
    parser.add_argument("version", nargs="?")
    args = parser.parse_args()
    action, name, version = args.action, args.name, args.version
    if action == "list":
        for key, (fields, required) in RULES.items():
            print(key, " ".join(field + ("*" if field in required else "") for field in fields))
        return
    if not name or action in ("restore", "diff") and not version:
        parser.error("specify name and required version")
    if action == "history":
        for path in versions(name):
            print(path.name.split(".")[1])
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
