//! Команды хоста и отчёты о проверке копии. Ключи и файлы остаются в Python.
use crate::gallery::fields;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList};

type Value<'py> = Bound<'py, PyAny>;
type Dict<'py> = Bound<'py, PyDict>;

#[pyfunction]
pub fn backup_report<'py>(py: Python<'py>, names: Vec<String>, full: bool) -> PyResult<Dict<'py>> {
    let report = PyDict::new(py);
    if full {
        for key in [
            "backup",
            "at",
            "size",
            "integrity",
            "schema_from",
            "schema_to",
            "users",
        ] {
            report.set_item(key, py.None())?;
        }
    } else {
        report.set_item("problems", PyList::empty(py))?;
    }
    for name in names {
        report.set_item(name, obj!(py, "ok"=>0, "failed"=>0))?;
    }
    if full {
        report.set_item(
            "files",
            obj!(py, "state"=>"skipped", "present"=>0, "missing"=>0,
                                        "mismatched"=>0, "checked"=>0, "total"=>0),
        )?;
        report.set_item("ok", false)?;
        report.set_item("skipped", false)?;
        report.set_item("took", 0)?;
        report.set_item("problems", PyList::empty(py))?;
    }
    Ok(report)
}

fn flag(out: &Value<'_>, key: &str) -> PyResult<bool> {
    out.call_method1("get", (key,))?.is_truthy()
}

#[pyfunction]
pub fn backup_summary<'py>(
    out: &Value<'py>,
    names: Vec<String>,
    notified: bool,
    now: &Value<'py>,
) -> PyResult<Dict<'py>> {
    let skipped = flag(out, "skipped")?;
    let summary = PyDict::new(out.py());
    if out.contains("files")? {
        let mut valid =
            flag(out, "schema_to")? && !flag(out, "foreign_key_violations")? && flag(out, "users")?;
        if valid {
            for name in names {
                if out.contains(&name)? && flag(&out.get_item(&name)?, "failed")? {
                    valid = false;
                    break;
                }
            }
        }
        summary.set_item("database_ok", valid)?;
        summary.set_item(
            "files",
            fields(
                &out.get_item("files")?,
                &["state", "checked", "total", "missing", "mismatched"],
            )?,
        )?;
    }
    let ok = out.get_item("ok")?.is_truthy()?;
    summary.set_item("ok", ok)?;
    summary.set_item("skipped", skipped)?;
    summary.set_item("problems", out.get_item("problems")?.len()?)?;
    summary.set_item("at", now)?;
    summary.set_item("backup_at", out.call_method1("get", ("at",))?)?;
    summary.set_item("notified", ok || skipped || notified)?;
    Ok(summary)
}

#[pyfunction]
pub fn rehearsal_issue(report: &Value<'_>, names: Vec<String>) -> PyResult<Option<&'static str>> {
    for name in names {
        if report.get_item(name)?.get_item("failed")?.is_truthy()? {
            return Ok(Some("key"));
        }
    }
    Ok((flag(report, "skipped")? || report.get_item("problems")?.is_truthy()?).then_some("schema"))
}

#[pyfunction]
pub fn reconcile_report<'py>(
    expected: &Value<'py>,
    available: &Value<'py>,
    list_paths: bool,
) -> PyResult<Dict<'py>> {
    let py = expected.py();
    let missing = expected.sub(available)?;
    let extra = available.sub(expected)?;
    let result = obj!(py, "expected"=>expected.len()?, "available"=>available.len()?,
                          "missing"=>missing.len()?, "extra"=>extra.len()?);
    if list_paths {
        // Сортировка Python сохраняет в точности и имена файлов с surrogateescape.
        let sorted = py.import("builtins")?.getattr("sorted")?;
        result.set_item("missing_paths", sorted.call1((missing,))?)?;
        result.set_item("extra_paths", sorted.call1((extra,))?)?;
    }
    Ok(result)
}

#[pyfunction]
pub fn manage_operation(argv: &Bound<'_, PyList>) -> PyResult<Option<String>> {
    if argv.is_empty() {
        return Ok(None);
    }
    let Ok(command) = argv.get_item(0)?.extract::<String>() else {
        return Ok(None);
    };
    let valid = match (command.as_str(), argv.len()) {
        ("set-email" | "recover-email" | "create-admin" | "backup" | "migration-backup", 1)
        | ("verify-backup", 1 | 2)
        | ("rehearse-restore" | "rotate-data-key" | "reconcile-media", 2) => true,
        ("record-rehearsal", 2) => {
            let result = argv.get_item(1)?;
            result.eq("ok")? || result.eq("failed")?
        }
        ("rehearse-restore", 3) => argv.get_item(2)?.eq("--record")?,
        ("reconcile-media", 3) => argv.get_item(2)?.eq("--list")?,
        _ => false,
    };
    Ok(valid.then_some(command))
}
