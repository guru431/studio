"""Compare saved model acceptance results for one workload."""

import argparse
import json
from pathlib import Path


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("runs", type=Path, nargs="+", help="run directories or result.json files")
    args = parser.parse_args()
    results = [
        json.loads((p / "result.json" if p.is_dir() else p).read_text(encoding="utf-8")) for p in args.runs
    ]
    for key in ("case", "version", "seed", "window", "batches", "temperature", "thinking", "max_tokens"):
        if any(key not in row or row[key] != results[0].get(key) for row in results):
            parser.error(f"workload differs or lacks {key}")

    def row(label, values):
        print(" | ".join([label, *map(str, values)]))

    def verdict(value):
        if value is True:
            return "pass"
        if value is False:
            return "FAIL"
        return "missing" if value is None else "invalid"

    for key, default in (("records", 80), ("profile", "boundary"), ("oracle_version", 1), ("scoring_version", 1)):
        if any(r.get(key, default) != results[0].get(key, default) for r in results):
            parser.error(f"workload differs in {key}")
    for key in ("corpus_digest", "archive_digest"):
        fingerprints = {r[key] for r in results if key in r}
        if len(fingerprints) > 1 or (fingerprints and any(not r.get(key) for r in results)):
            parser.error(f"generated input corpora differ in {key}")
    row(
        "check",
        [
            f"{r.get('server', 'legacy')}/{r.get('transport', 'api')}/{r.get('endpoint', 'default')} "
            f"{r.get('model', '?')} ({r.get('mode', '?')}, Studio {r.get('studio', '?')})"
            for r in results
        ],
    )
    row("---", ["---"] * len(results))
    for key in (
        "completed",
        "passed",
        "turns",
        "summaries",
        "observed_window",
        "observed_output_limit",
        "observed_temperature",
        "coverage_gaps",
        "peak_input_tokens",
        "archive_pairs",
        "archive_rows_per_turn",
        "reported_turn_input",
        "reported_turn_output",
        "seconds",
    ):
        row(key, [r.get(key) for r in results])
    checks = [r["checks"] if isinstance(r.get("checks"), dict) else {} for r in results]
    for key in dict.fromkeys(key for outcomes in checks for key in outcomes):
        row(key, [verdict(outcomes.get(key)) for outcomes in checks])


if __name__ == "__main__":
    main()
