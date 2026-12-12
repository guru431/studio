"""Check public audit JSON for local project identities. Use --redact to replace them."""
import argparse
import json
import re
from pathlib import Path


AUDITS = Path(__file__).resolve().parents[1] / "docs" / "audits"
ALIAS = re.compile(r"project-[0-9]{3,}\Z")


def project_fields(value, *, catalog_item=False):
    """Yield project identifier fields, including the legacy full catalog's name field."""
    if isinstance(value, dict):
        for key, child in value.items():
            if isinstance(child, str) and (key == "project" or (catalog_item and key == "name")):
                yield value, key
            elif key == "full_real_catalog" and isinstance(child, dict) and isinstance(child.get("items"), list):
                for item in child["items"]:
                    yield from project_fields(item, catalog_item=True)
            else:
                yield from project_fields(child)
    elif isinstance(value, list):
        for child in value:
            yield from project_fields(child)


def check_audit(path, *, redact=False):
    data = json.loads(path.read_text(encoding="utf-8"))
    fields = list(project_fields(data))
    reserved = {row[key] for row, key in fields if ALIAS.fullmatch(row[key])}
    aliases = {}
    index = 1
    for row, key in fields:
        name = row[key]
        if ALIAS.fullmatch(name):
            continue
        if name not in aliases:
            while f"project-{index:03d}" in reserved:
                index += 1
            aliases[name] = f"project-{index:03d}"
            index += 1
        row[key] = aliases[name]

    bridge = data.get("bridge") if isinstance(data, dict) else None
    has_root = isinstance(bridge, dict) and "root" in bridge and bridge["root"] != "<projects>"
    if has_root:
        bridge["root"] = "<projects>"
    if not aliases and not has_root:
        return True
    if redact:
        path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n")
        return True
    return False


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--redact", action="store_true", help="replace local identities in the audit JSON")
    args = parser.parse_args()
    failed = False
    for path in sorted(AUDITS.glob("*.json")):
        try:
            if check_audit(path, redact=args.redact):
                continue
        except ValueError:
            reason = "unreadable audit JSON"
        except OSError as exc:
            reason = f"audit file could not be processed ({type(exc).__name__})"
        else:
            reason = "local project identities need redaction"
        print(f"{path.name}: {reason}")
        failed = True
    return int(failed)


if __name__ == "__main__":
    raise SystemExit(main())
