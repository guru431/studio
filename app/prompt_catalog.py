"""Versioned server prompt overrides. Only the operator's offline CLI writes to this directory."""
import argparse
import secrets
from string import Formatter
import sys
from studio_native import core

# Имя шаблона, разрешённые и обязательные подстановки. Порядок совпадает с командой list.
RULES, PUBLIC = core.chat_prompt_rules()
effective = core.chat_prompt_effective
directory = core.chat_prompt_dir
versions = core.chat_prompt_versions
read = core.chat_prompt_read
render = core.chat_prompt_render
public = core.chat_prompt_public
save = core.chat_prompt_save


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("list", "show", "history", "set", "reset", "restore", "diff"))
    parser.add_argument("name", choices=RULES, nargs="?")
    parser.add_argument("version", nargs="?")
    args = parser.parse_args()
    for line in core.chat_prompt_command(args, sys.stdin, parser.error):
        print(line)


if __name__ == "__main__":
    try:
        main()
    except (ValueError, KeyError, OSError):
        raise SystemExit("Cannot read or validate the prompt version.") from None
