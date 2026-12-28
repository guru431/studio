"""История и публикация серверных шаблонов в каталоге оператора."""
import os

from .reference_agent_json import json_decode
from .reference_assets import effective_prompt
from .reference_prompt_rules import prompt_version


def prompt_version_files(name, rules, directory):
    if name not in rules:
        raise ValueError("unknown template")
    return sorted(directory().glob(name + "." + "[0-9]" * 8 + ".json"))


def prompt_read(name, version, rules, directory):
    if name not in rules:
        raise ValueError("invalid version")
    revision = prompt_version(version)
    path = directory() / (name + "." + revision + ".json")
    if not path.exists() and not version:
        return None
    if path.is_symlink() or path.stat().st_size > 100000:
        raise ValueError("invalid file")
    return json_decode(path.read_text(encoding="utf-8"))


def prompt_render(name, values, rules, directory, parse):
    text = prompt_read(name, None, rules, directory)
    if text is not None:
        allowed, required = rules[name]
        return effective_prompt(text, allowed, required, parse).format(**values)


def prompt_public(names, render):
    prompts = {k: v for k in names if (v := render(k, part="{part}")) is not None}
    return {"tool_prompts": prompts} if prompts else {}


def prompt_publish(root, name, revision, content, nonce, rules):
    if name not in rules or not revision.isascii() or not revision.isdigit() or not nonce.isascii() or not nonce.isalnum():
        raise ValueError("invalid version")
    with (root / f"{name}.{revision}.json").open("xb") as stream:
        stream.write(content)
    stage = root / ("tmp" + nonce)
    fd = os.open(stage, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(content)
        os.replace(stage, root / (name + ".current.json"))
    finally:
        stage.unlink(missing_ok=True)
