"""Merge local evidence from provider runs, isolated Studio instances and matrices. No network access."""

import argparse
import html
import json
import os
import sys
import time
from collections import Counter
from pathlib import Path


WORKLOAD = ("case", "version", "seed", "window", "batches", "temperature", "thinking", "max_tokens",
            "records", "profile", "observed_window", "observed_output_limit", "oracle_version", "scoring_version", "corpus_digest", "archive_digest")


class NoRuns(ValueError):
    """Пока нет данных для первого отчёта."""


class OutsideRun(ValueError):
    """Недопустимый путь в описании прогона."""


def collect(directory):
    source = directory / "matrix.json"
    if source.is_file():
        value = json.loads(source.read_text(encoding="utf-8"))
        rows = value if isinstance(value, list) else value["cells"]
    elif (directory / "result.json").is_file():
        data = json.loads((directory / "result.json").read_text(encoding="utf-8"))
        if not data["completed"]:
            state = "error" if (directory / "report.html").is_file() else "running"
        elif not data["passed"]:
            state = "fail"
        else:
            state = "limited" if data.get("coverage_gaps") else "pass"
        rows = [{**data, "layer": "studio", "status": data.get("outcome", state)}]
    else:
        for child in sorted(directory.iterdir()):
            if not child.name.startswith(".") and child.is_dir() and not child.is_symlink():
                yield from collect(child)
        return
    legacy_active = None
    for row in rows:
        row = dict(row)
        row.setdefault("layer", "studio")
        if not isinstance(row.get("status"), str) or not row["status"]:
            row["status"] = "unknown"
        base = (directory / row.get("evidence", "")).resolve()
        if row.get("status") == "running" and row["layer"] == "studio" and not row.get("evidence"):
            if legacy_active is None:
                legacy_active = []
                for file in directory.glob("*/result.json"):
                    if not file.resolve().is_relative_to(directory.resolve()):
                        continue
                    snapshot = json.loads(file.read_text(encoding="utf-8"))
                    if not snapshot.get("finished"):
                        legacy_active.append((file.parent, snapshot))
            matching = [
                (p, v)
                for p, v in legacy_active
                if all(
                    v.get(k) == row.get(k)
                    for k in ("server", "transport", "endpoint", "model", "profile", "case")
                )
            ]
            if len(matching) == 1:
                base, snapshot = matching[0]
                row.update(stage=snapshot.get("stage"), seconds=snapshot.get("seconds"))
        if not base.is_relative_to(directory.resolve()):
            raise OutsideRun("evidence outside run directory")
        if (base / "result.json").is_file() and (base / "result.json").resolve().is_relative_to(directory.resolve()):
            result = json.loads((base / "result.json").read_text(encoding="utf-8"))
            for key in WORKLOAD:
                if key in result:
                    row[key] = result[key]
        path = directory / row["report"] if row.get("report") else base / "report.html"
        if not path.resolve().is_relative_to(directory.resolve()):
            raise OutsideRun("report outside run directory")
        if not path.is_file():
            fallback = (
                ("result.json", "events.jsonl", "pytest.log", "runner.log")
                if row.get("status") == "running"
                else ("events.jsonl", "result.json", "pytest.log")
            )
            path = next((base / name for name in fallback if (base / name).is_file()), source)
            if not path.resolve().is_relative_to(directory.resolve()):
                raise OutsideRun("report outside run directory")
        if row.get("case") == "native-context" and path.name == "events.jsonl":
            with path.open(encoding="utf-8") as trace:
                for line in trace:
                    if line.startswith('{"event": "occupancy"'):
                        metric = json.loads(line)
                        row["input_tokens"] = metric["input_tokens"]
                        row["declared_window"] = metric["declared_window"]
        yield row, path


def render(runs, directory):
    cells = []
    for root in runs:
        for row, path in collect(root.resolve()):
            row["run"] = root.name
            row["report"] = Path(os.path.relpath(path, directory)).as_posix()
            cells.append(row)
    if not cells:
        raise NoRuns("no runs to compare")
    workloads = {}
    for cell in cells:
        if cell.get("status") not in ("pass", "fail", "limited"):
            continue
        key = (cell.get("case"), cell.get("profile"), cell.get("layer"))
        workloads.setdefault(key, []).append(cell)
    warnings = []
    for key, group in workloads.items():
        if len(group) < 2:
            continue
        differences = [field for field in WORKLOAD if any(field in c for c in group)
                       and any(field not in c or c[field] != group[0].get(field) for c in group)]
        if not all(c.get("corpus_digest") or c.get("archive_digest") for c in group):
            differences.append("corpus digest missing")
        if differences:
            warnings.append(html.escape(f"{key}: {', '.join(differences)}"))
    labels = (
        "run",
        "server",
        "endpoint",
        "layer",
        "transport",
        "model",
        "profile",
        "case",
        "status",
        "stage",
        "seconds",
        "input_tokens",
        "oracle_version", "scoring_version", "seed", "batches", "window", "observed_window",
        "max_tokens", "observed_output_limit", "temperature", "thinking", "corpus_digest", "archive_digest",
    )
    counts = Counter(c["status"] for c in cells)
    stats = " · ".join(f"{html.escape(state)} {count}" for state, count in sorted(counts.items()))
    coverage = {}
    for cell in cells:
        key = (cell.get("server", ""), cell.get("transport", ""), cell.get("layer", "studio"))
        coverage.setdefault(key, Counter())[cell["status"]] += 1
    parts = [
        '<!doctype html><html lang="ru"><meta charset="utf-8"><meta name="viewport" content="width=device-width">'
        "<title>Испытания моделей</title><style>body{font:15px system-ui;margin:1.5em}th,td{padding:.35em .6em;"
        "border:1px solid #bbb;text-align:left}table{border-collapse:collapse}input{font:inherit;margin:0 0 1em}</style>"
        f"<h1>Испытания моделей</h1><p>Ячейки серий, включая повторы: {len(cells)}. {stats}</p>",
        ("<p>Несопоставимые прогоны, не сравнивайте итоги между моделями<br>" + "<br>".join(warnings) + "</p>" if warnings else ""),
        "<table><thead><tr><th>Сервер<th>Транспорт<th>Уровень<th>Запланировано<th>Завершено сценариев"
        "<th>Прошли все проверки<th>Ошибки<th>Прервано<th>Ожидают или выполняются<th>Без доступа<th>Неприменимо</tr></thead><tbody>"
    ]
    for (server, transport, layer), states in sorted(coverage.items()):
        values = [
            server,
            transport,
            layer,
            states.total() - states["not-applicable"],
            states["pass"] + states["fail"] + states["limited"],
            states["pass"],
            states["error"],
            states["interrupted"],
            states["queued"] + states["running"],
            states["blocked"],
            states["not-applicable"],
        ]
        parts.append("<tr>" + "".join("<td>" + html.escape(str(v)) + "</td>" for v in values) + "</tr>")
    parts.append("</tbody></table>")
    operations = {}
    for cell in cells:
        if not any(k in cell for k in ("advertised_tools", "tool_calls", "http_operations")):
            continue
        endpoint = tuple(str(cell.get(k, "")) for k in ("server", "endpoint", "transport", "layer"))
        tools_seen, calls, routes = operations.setdefault(endpoint, (set(), {}, {}))
        tools_seen.update(cell.get("advertised_tools", []))
        for field, counts in (("tool_calls", calls), ("http_operations", routes)):
            for name, results in cell.get(field, {}).items():
                counts.setdefault(name, Counter()).update(results)
    if operations:
        parts.append("<h2>Покрытие операций</h2>")
    for endpoint, (advertised, calls, routes) in sorted(operations.items()):
        reached = {name for name, counts in calls.items() if counts["succeeded"]}
        total = (
            f" · успешный вызов {len(reached & advertised)} из {len(advertised)} объявленных инструментов"
            if advertised
            else ""
        )
        parts.append("<details><summary>" + html.escape(" · ".join(endpoint) + total) + "</summary><ul>")
        for name in sorted(advertised | calls.keys()):
            counts = calls.get(name, {})
            parts.append(
                "<li>" + html.escape(name) + f" · попыток {counts.get('attempted', 0)}, "
                f"успешных ответов {counts.get('succeeded', 0)}, отказов инструмента {counts.get('failed', 0)}</li>"
            )
        for path, codes in sorted(routes.items()):
            parts.append(
                "<li>"
                + html.escape(path)
                + " · "
                + html.escape(", ".join(f"HTTP {code} × {count}" for code, count in sorted(codes.items())))
                + "</li>"
            )
        parts.append("</ul></details>")
    parts.append(
        '<h2>Сценарии</h2><label>Фильтр <input id="q" type="search"></label><table id="cases"><thead><tr>'
    )
    parts.extend(
        "<th>" + label + "</th>"
        for label in (
            "Серия",
            "Сервер",
            "Подключение",
            "Уровень",
            "Транспорт",
            "Модель",
            "Нагрузка",
            "Задание",
            "Состояние",
            "Этап",
            "Секунды",
            "Ввод в проверке окна",
            "Эталон", "Критерий", "Seed", "Пакеты", "Окно", "Фактическое окно", "Лимит ответа",
            "Фактический лимит", "Температура", "Рассуждение", "Хеш корпуса", "Хеш архива", "Подробности",
        )
    )
    parts.append("</tr></thead><tbody>")
    for row in cells:
        checks = row.get("checks")
        reason = (
            row.get("detail")
            or row.get("error")
            or (", ".join(k for k, v in checks.items() if not v) if isinstance(checks, dict) else "")
        )
        parts.append(
            "<tr>"
            + "".join("<td>" + html.escape(str(row.get(k, ""))) + "</td>" for k in labels)
            + '<td><a href="'
            + html.escape(row["report"], quote=True)
            + '">Ход</a> '
            + html.escape(str(reason))
            + "</td></tr>"
        )
    parts.append(
        '</tbody></table><script>document.getElementById("q").oninput=e=>{const q=e.target.value.toLowerCase();'
        'for(const row of document.querySelectorAll("#cases tbody tr"))row.hidden=!row.textContent.toLowerCase().includes(q)'
        "}</script></html>"
    )
    for name, value in (
        ("index.html", "\n".join(parts)),
        ("overview.json", json.dumps(cells, ensure_ascii=False, indent=2)),
    ):
        tmp = directory / (name + ".tmp")
        tmp.write_text(value, encoding="utf-8")
        tmp.replace(directory / name)
    return cells


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("runs", type=Path, nargs="*")
    parser.add_argument(
        "--runs-file", type=Path, help="JSON list of series directories relative to this file"
    )
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument(
        "--watch", type=int, metavar="SECONDS", help="refresh until all registered cells are terminal"
    )
    args = parser.parse_args()
    if args.watch is not None and args.watch < 1:
        parser.error("watch interval must be positive")
    directory = args.output.resolve()
    if not args.runs and not args.runs_file:
        parser.error("provide runs or --runs-file")
    directory.mkdir(parents=True, exist_ok=True)
    print(directory / "index.html", flush=True)
    while True:
        runs = list(args.runs)
        if args.runs_file:
            runs.extend(
                args.runs_file.parent / name
                for name in json.loads(args.runs_file.read_text(encoding="utf-8-sig"))
            )
        if directory in {root.resolve() for root in runs}:
            parser.error("use a separate directory for the combined report")
        try:
            cells = render(list(dict.fromkeys(runs)), directory)
        except (FileNotFoundError, json.JSONDecodeError, OutsideRun, NoRuns) as error:
            if not args.watch:
                raise
            if isinstance(error, OutsideRun):
                print(error, file=sys.stderr)
            time.sleep(args.watch)
            continue
        if not args.watch or not any(c["status"] in ("running", "queued") for c in cells):
            return
        time.sleep(args.watch)


if __name__ == "__main__":
    main()
