"""Recheck downloaded project-chat files offline. Keep the original run and live verdict intact."""

import argparse
import hashlib
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tests"))
from project_chat_cases import CASES, ORACLE_VERSION as BASE_ORACLE_VERSION, build, check_file, corpus_digest
from project_chat_challenges import NAMES, ORACLE_VERSION, build_challenge, check_download


def regrade(record, result):
    name = result["case"]
    legacy = name in CASES
    row = {k: result.get(k) for k in ("server", "endpoint", "transport", "model", "case", "seed", "seconds")}
    row.update(
        source=str(record),
        original_outcome=result.get("outcome"),
        original_oracle=result.get("oracle_version", 1),
        oracle_version=BASE_ORACLE_VERSION if legacy else ORACLE_VERSION,
    )
    if not result.get("completed") or not result.get("finished"):
        return {**row, "unverified": "run did not finish"}
    if not all(type(result.get(k)) is int for k in ("seed", "batches", "records")):
        return {**row, "unverified": "missing corpus parameters"}
    load = (name, result["seed"], result["batches"], result["records"])
    case = build(*load, version=result.get("version", 1)) if legacy else build_challenge(*load)
    if corpus_digest(case) != result.get("corpus_digest"):
        return {**row, "unverified": "original corpus hash missing or different"}
    files = (
        ("manifest.json", "result.csv", "handover.md")
        if legacy
        else ("plan.tsv", "audit.jsonl", "brief.html")
    )
    checks = result.get("checks")
    if not isinstance(checks, dict):
        row["unverified"] = "checks missing or invalid"
        return row
    row["files"] = {}
    for filename in files:
        path = record.parent / filename
        old = checks.get("content/" + filename)
        verdict = row["files"][filename] = {"original": old}
        downloaded = checks.get("download/" + filename)
        if downloaded is not True:
            verdict["unverified"] = "not downloaded" if downloaded is False else "download not observed"
            continue
        if path.is_symlink() or not path.is_file():
            verdict["unverified"] = "downloaded bytes unavailable"
            continue
        data = path.read_bytes()
        checksum = hashlib.sha256(data).hexdigest()
        expected = result.get("download_hashes", {}).get(filename)
        verdict.update(sha256=checksum, original_hash_available=expected is not None)
        if expected is not None and checksum != expected:
            verdict["unverified"] = "download hash changed"
            continue
        verdict["passed"] = (
            not check_file(case, filename, data) if legacy else check_download(case, filename, data)
        )
    return row


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "runs", type=Path, nargs="+", help="browser run directories, series, or result.json files"
    )
    parser.add_argument("--output", type=Path, help="write a new JSON report; default: standard output")
    args = parser.parse_args()
    paths = set()
    for source in args.runs:
        if source.is_dir():
            paths.update(p.resolve() for p in source.rglob("result.json"))
        elif source.is_file() and source.name == "result.json":
            paths.add(source.resolve())
        else:
            parser.error(f"not a run or series: {source}")
    rows = []
    for record in sorted(paths):
        result = json.loads(record.read_text(encoding="utf-8"))
        if result.get("case") in (*CASES, *NAMES):
            rows.append(regrade(record, result))
    if not rows:
        parser.error("no browser file-workload results found")
    body = json.dumps({"scope": "downloaded-file-content-only", "runs": rows}, ensure_ascii=False, indent=2)
    if args.output:
        with args.output.open("x", encoding="utf-8") as target:
            target.write(body + "\n")
    else:
        print(body)


if __name__ == "__main__":
    main()
