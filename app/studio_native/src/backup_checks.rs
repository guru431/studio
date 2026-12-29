//! Проверка копий без доступа к файлам, ключам и базе.
use crate::text::{lines, trim};
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList};

type Value<'py> = Bound<'py, PyAny>;
type Dict<'py> = Bound<'py, PyDict>;
type List<'py> = Bound<'py, PyList>;

#[pyfunction]
fn management_pairs<'py>(py: Python<'py>, text: &str) -> PyResult<Dict<'py>> {
    let pairs = PyDict::new(py);
    for line in lines(text) {
        if !trim(line).starts_with('#') {
            if let Some((key, value)) = line.split_once('=') {
                pairs.set_item(trim(key), value)?;
            }
        }
    }
    Ok(pairs)
}

#[pyfunction]
pub(super) fn backup_retired<'py>(
    daily: &List<'py>,
    migrations: &List<'py>,
    published: &Value<'py>,
) -> PyResult<List<'py>> {
    // Path сравнивается по правилам текущей ОС. При одинаковой дате сохраняем только что опубликованную копию.
    let daily = daily.get_slice(0, daily.len());
    daily.call_method0("sort")?;
    let snapshots = PyList::empty(daily.py());
    for record in migrations {
        let path = record.get_item(1)?;
        snapshots.append((record.get_item(0)?, path.eq(published)?, path))?;
    }
    snapshots.call_method0("sort")?;
    let keep_daily = if snapshots.is_empty() { 2 } else { 1 };
    let keep_migrations = if daily.is_empty() { 2 } else { 1 };
    let out = daily.get_slice(0, daily.len().saturating_sub(keep_daily));
    for entry in snapshots
        .iter()
        .take(snapshots.len().saturating_sub(keep_migrations))
    {
        out.append(entry.get_item(2)?)?;
    }
    Ok(out)
}

pub(super) fn issue(out: &Dict<'_>, message: &str) -> PyResult<()> {
    out.as_any()
        .get_item("problems")?
        .cast::<PyList>()?
        .append(message)
}

#[pyfunction]
pub(super) fn backup_integrity(out: &Dict<'_>, verdict: &List<'_>) -> PyResult<bool> {
    let valid = verdict.len() == 1 && verdict.get_item(0)?.eq("ok")?;
    out.set_item("integrity", if valid { "ok" } else { "broken" })?;
    if !valid {
        issue(out, "копия повреждена или это не база SQLite")?;
    }
    Ok(valid)
}

#[pyfunction]
pub(super) fn backup_schema(out: &Dict<'_>, version: i64, current: i64) -> PyResult<bool> {
    out.set_item("schema_from", version)?;
    if version < 1 {
        issue(out, "копия пуста: схемы студии в ней нет")?;
    } else if version > current {
        out.set_item("skipped", true)?;
    }
    Ok((1..=current).contains(&version))
}

#[pyfunction]
pub(super) fn backup_relations(
    out: &Dict<'_>,
    version: i64,
    violations: &Value<'_>,
    users: i64,
) -> PyResult<()> {
    out.set_item("schema_to", version)?;
    let mut count = 0usize;
    for row in violations.try_iter()? {
        row?;
        count += 1;
    }
    out.set_item("foreign_key_violations", count)?;
    if count > 0 {
        issue(out, &format!("Нарушены связи в базе: {count}"))?;
    }
    out.set_item("users", users)?;
    if users == 0 {
        issue(out, "в копии нет ни одной учётки")?;
    }
    Ok(())
}

#[pyfunction]
fn backup_secrets(out: &Dict<'_>, name: &str, words: &str, checks: &Value<'_>) -> PyResult<()> {
    count_secrets(
        out,
        name,
        words,
        checks.try_iter()?.map(|check| check?.is_truthy()),
    )
}

pub(super) fn count_secrets(
    out: &Dict<'_>,
    name: &str,
    words: &str,
    checks: impl Iterator<Item = PyResult<bool>>,
) -> PyResult<()> {
    let count = out.as_any().get_item(name)?;
    let mut ok = count.get_item("ok")?.extract::<usize>()?;
    let mut failed = count.get_item("failed")?.extract::<usize>()?;
    for check in checks {
        if check? {
            ok += 1;
        } else {
            failed += 1;
        }
    }
    count.set_item("ok", ok)?;
    count.set_item("failed", failed)?;
    if failed > 0 {
        issue(
            out,
            &format!(
                "{words} не расшифрованы: {failed} из {} — проверьте данные копии и STUDIO_DATA_KEY",
                ok + failed
            ),
        )?;
    }
    Ok(())
}

#[pyfunction]
pub(super) fn backup_space(out: &Dict<'_>, size: u64, free: u64, reserve: u64) -> PyResult<bool> {
    if free < size || free - size < reserve.max(size / 10) {
        issue(out, "мало места на диске базы: копию проверить негде")?;
        return Ok(false);
    }
    Ok(true)
}

#[pyfunction]
pub(super) fn backup_file(
    files: &Dict<'_>,
    expected: &Value<'_>,
    actual: Option<u64>,
    regular: bool,
) -> PyResult<()> {
    let field = match actual {
        None => "missing",
        Some(size) if regular && expected.eq(size)? => "present",
        _ => "mismatched",
    };
    for name in [field, "checked"] {
        files.set_item(name, files.as_any().get_item(name)?.extract::<usize>()? + 1)?;
    }
    Ok(())
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(management_pairs, m)?)?;
    m.add_function(wrap_pyfunction!(backup_retired, m)?)?;
    m.add_function(wrap_pyfunction!(backup_integrity, m)?)?;
    m.add_function(wrap_pyfunction!(backup_schema, m)?)?;
    m.add_function(wrap_pyfunction!(backup_relations, m)?)?;
    m.add_function(wrap_pyfunction!(backup_secrets, m)?)?;
    m.add_function(wrap_pyfunction!(backup_space, m)?)?;
    m.add_function(wrap_pyfunction!(backup_file, m)?)?;
    Ok(())
}
