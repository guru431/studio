"""Compare saved model acceptance results for one workload."""
import argparse
import json
from pathlib import Path


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("runs", type=Path, nargs="+", help="run directories or result.json files")
    args = parser.parse_args()
    results = [json.loads((p / "result.json" if p.is_dir() else p).read_text(encoding="utf-8")) for p in args.runs]
    for key in ("case", "version", "seed", "window", "batches", "temperature", "thinking", "max_tokens"):
        if any(key not in row or row[key] != results[0].get(key) for row in results):
            parser.error(f"workload differs or lacks {key}")

    def row(label, values):
        print(" | ".join([label, *map(str, values)]))

    row("check", [f"{r['model']} ({r['mode']}, Studio {r['studio']})" for r in results])
    row("---", ["---"] * len(results))
    for key in ("completed", "passed", "turns", "summaries", "peak_input_tokens", "seconds"):
        row(key, [r.get(key) for r in results])
    for key in dict.fromkeys(k for r in results for k in r["checks"]):
        row(key, [{True: "pass", False: "FAIL", None: "missing"}[r["checks"].get(key)] for r in results])


if __name__ == "__main__":
    main()
