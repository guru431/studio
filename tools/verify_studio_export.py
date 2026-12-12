#!/usr/bin/env python3
"""Verify a Studio history ZIP locally, without extraction."""
import argparse
from collections import Counter
import hashlib
import json
import re
import zipfile
import zlib

FILE_FIELDS = {"file", "source_file", "mask_file", "listen_file", "result_file"}
SHA256 = re.compile(r"[0-9a-f]{64}")
READ_ERRORS = (OSError, EOFError, RuntimeError, ValueError, zipfile.BadZipFile, zlib.error)


def file_refs(card):
    pending = [card]
    while pending:
        value = pending.pop()
        if isinstance(value, dict):
            for name, child in value.items():
                if name in FILE_FIELDS and isinstance(child, str) and child.startswith("files/"):
                    yield child
                elif isinstance(child, (dict, list)):
                    pending.append(child)
        elif isinstance(value, list):
            pending.extend(value)


def inventory(manifest):
    if not isinstance(manifest, dict) or manifest.get("format") != "studio-export" or manifest.get("version") != 1:
        raise ValueError("unsupported manifest")
    expected = {}
    for kind in ("files", "entries"):
        if not isinstance(manifest.get(kind), list):
            raise ValueError("invalid manifest inventory")
        for item in manifest[kind]:
            if not isinstance(item, dict):
                raise ValueError("invalid manifest entry")
            name, digest = item.get("path"), item.get("sha256")
            if (not isinstance(name, str) or not name or name == "manifest.json" or name in expected
                    or not isinstance(digest, str) or not SHA256.fullmatch(digest)):
                raise ValueError("invalid manifest entry")
            expected[name] = digest
    missing = manifest.get("missing")
    if not isinstance(missing, list) or any(not isinstance(mid, str) or not mid for mid in missing):
        raise ValueError("invalid manifest missing list")
    return expected, sorted(set(missing))


def verify(path):
    try:
        archive = zipfile.ZipFile(path)
    except zipfile.BadZipFile:
        return 2, {"ok": False, "error": "invalid_or_unfinished_zip"}
    except OSError:
        return 2, {"ok": False, "error": "unreadable_zip"}

    with archive:
        names = Counter(info.filename for info in archive.infolist() if not info.is_dir())
        try:
            if names["manifest.json"] != 1:
                raise ValueError("missing or duplicate manifest")
            manifest = json.loads(archive.read("manifest.json"))
            expected, declared = inventory(manifest)
            counts = manifest.get("counts")
            if not isinstance(counts, dict) or any(type(n) is not int or n < 0 for n in counts.values()):
                raise ValueError("invalid counts")
        except READ_ERRORS:
            return 2, {"ok": False, "error": "invalid_manifest"}

        report = {"missing_paths": [], "sha256_mismatch": [], "broken_references": [], "unreadable_entries": [],
                  "duplicate_paths": sorted(name for name, count in names.items() if count > 1),
                  "unlisted_paths": sorted(names.keys() - expected.keys() - {"manifest.json"}),
                  "declared_missing": declared}
        report["missing_paths"].extend(sorted({"settings.json", "README.txt"} - expected.keys()))
        actual_counts = Counter(files=len(manifest["files"]))
        declared_ids = set(declared)
        for name, digest in expected.items():
            if not names[name]:
                report["missing_paths"].append(name)
                continue
            try:
                with archive.open(name) as stream:
                    actual = hashlib.sha256()
                    for block in iter(lambda: stream.read(1024 * 1024), b""):
                        actual.update(block)
                if actual.hexdigest() != digest:
                    report["sha256_mismatch"].append(name)
                if name.endswith(".json") and "/" in name and not name.startswith("files/"):
                    card = json.loads(archive.read(name))
                    section, filename = name.split("/", 1)
                    if section == "projects":
                        if not isinstance(card, dict):
                            raise ValueError("invalid project")
                        rows = card.get("files", [])
                        if (not isinstance(rows, list) or any(not isinstance(row, dict)
                                or not isinstance(row.get("id"), str)
                                or (row.get("parent_id") is not None and not isinstance(row["parent_id"], str))
                                or (row.get("file") is not None and not isinstance(row["file"], str)) for row in rows)):
                            raise ValueError("invalid project files")
                        folders = {row["id"] for row in rows if row.get("file") is None}
                        if any(row.get("parent_id") is not None and row["parent_id"] not in folders for row in rows):
                            report["broken_references"].append({"card": name, "file": "parent_id"})
                    if section == "chats":
                        actual_counts[section] += 1
                    elif re.fullmatch(r"[0-9]+\.json", filename) and section != "projects":
                        if not isinstance(card, list):
                            raise ValueError("invalid page")
                        actual_counts[section] += len(card)
                    for ref in sorted(set(file_refs(card))):
                        media_id = ref.removeprefix("files/").partition(".")[0]
                        if media_id not in declared_ids and (not names[ref] or ref not in expected):
                            report["broken_references"].append({"card": name, "file": ref})
            except READ_ERRORS:
                report["unreadable_entries"].append(name)
        report["count_mismatch"] = sorted(key for key in counts.keys() | actual_counts.keys()
                                          if counts.get(key) != actual_counts[key])
        ok = not any(report.values())
        return int(not ok), {"ok": ok, **report}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("zip", help="downloaded Studio history archive")
    status, report = verify(parser.parse_args(argv).zip)
    print(json.dumps(report, indent=2))
    return status


if __name__ == "__main__":
    raise SystemExit(main())
