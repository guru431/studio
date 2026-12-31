"""Versioned server prompt overrides. Only the operator's offline CLI writes to this directory."""
import argparse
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
    return core.chat_prompt_dir()


def versions(name):
    return core.prompt_version_files(name, RULES, directory)


def read(name, version=None):
    return core.prompt_read(name, version, RULES, directory)


def render(name, **values):
    return core.chat_prompt_text(name, values)


def public():
    return core.chat_prompt_public()


def save(name, value):
    return core.prompt_save(name, value, RULES, directory, Formatter().parse, secrets.token_hex)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("list", "show", "history", "set", "reset", "restore", "diff"))
    parser.add_argument("name", choices=RULES, nargs="?")
    parser.add_argument("version", nargs="?")
    args = parser.parse_args()
    for line in core.prompt_command(args, RULES, directory, (save, sys.stdin, parser.error)):
        print(line)


if __name__ == "__main__":
    try:
        main()
    except (ValueError, KeyError, OSError):
        raise SystemExit("Cannot read or validate the prompt version.") from None
