//! Validate an isolated database copy and rotate the application's registered fields.
//! Cryptography and the SQLite rotation callback stay with the caller.
use crate::backup_checks::{backup_file, backup_integrity, backup_relations, backup_schema, issue};
use crate::sqlite::{Db, Obj};
use pyo3::exceptions::{PyFileNotFoundError, PyOSError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList};
type Dict<'py> = Bound<'py, PyDict>;

fn version(db: &Obj<'_>) -> PyResult<i64> {
    db.one("PRAGMA user_version", ())?.get_item(0)?.extract()
}

#[pyfunction]
pub(super) fn backup_prepare<'py>(
    db: &Obj<'py>,
    out: &Dict<'py>,
    current: i64,
    migrate: &Obj<'py>,
) -> PyResult<bool> {
    let py = db.py();
    let verdict = PyList::empty(py);
    let read = || -> PyResult<()> {
        for row in db.run("PRAGMA integrity_check", ())?.try_iter()? {
            verdict.append(row?.get_item(0)?)?;
        }
        Ok(())
    };
    if let Err(e) = read() {
        if !e.is_instance(py, &py.import("sqlite3")?.getattr("DatabaseError")?) {
            return Err(e);
        }
        verdict.call_method0("clear")?;
    }
    if !backup_integrity(out, &verdict)? || !backup_schema(out, version(db)?, current)? {
        return Ok(false);
    }
    if let Err(e) = migrate.call1((db,)) {
        if !e.is_instance(py, &py.import("sqlite3")?.getattr("Error")?) {
            return Err(e);
        }
        issue(out, "шаги схемы к копии не применились")?;
        return Ok(false);
    }
    let schema = version(db)?;
    let users = db
        .one("SELECT COUNT(*) FROM users", ())?
        .get_item(0)?
        .extract()?;
    backup_relations(out, schema, &db.run("PRAGMA foreign_key_check", ())?, users)?;
    Ok(true)
}

#[pyfunction]
fn backup_check_fields<'py>(
    db: &Obj<'py>,
    out: &Dict<'py>,
    fields: &Obj<'py>,
    readable: &Obj<'py>,
) -> PyResult<()> {
    check_fields(db, out, fields, |blob| readable.call1((blob,))?.is_truthy())
}

pub(super) fn check_fields<'py>(
    db: &Obj<'py>,
    out: &Dict<'py>,
    fields: &Obj<'py>,
    readable: impl Fn(Obj<'py>) -> PyResult<bool>,
) -> PyResult<()> {
    for spec in fields.try_iter()? {
        let (name, words, sql): (String, String, String) = spec?.extract()?;
        let rows = db.run(&sql, ())?;
        let checks = rows.try_iter()?.map(|row| readable(row?.get_item(0)?));
        crate::backup_checks::count_secrets(out, &name, &words, checks)?;
    }
    Ok(())
}

#[pyfunction]
pub(super) fn backup_check_files<'py>(
    db: &Obj<'py>,
    out: &Dict<'py>,
    folder: &Obj<'py>,
    clock: &Obj<'py>,
    budget: f64,
) -> PyResult<()> {
    let py = db.py();
    let data = out.as_any().get_item("files")?;
    let files = data.cast::<PyDict>()?;
    let rows = db.all("SELECT rel_path, size FROM media", ())?;
    files.set_item("total", rows.len()?)?;
    if let Err(e) = folder.call_method0("stat") {
        if !e.is_instance_of::<PyOSError>(py) {
            return Err(e);
        }
        files.set_item("state", "down")?;
        return issue(out, "шара недоступна: файлы не проверены");
    }
    let now = || clock.call0()?.extract::<f64>();
    let start = now()?;
    for row in rows.try_iter()? {
        if now()? - start > budget {
            files.set_item("state", "partial")?;
            return Ok(());
        }
        let row = row?;
        let expected = row.get_item(1)?;
        match folder
            .call_method1("__truediv__", (row.get_item(0)?,))?
            .call_method0("stat")
        {
            Ok(info) => {
                let size = info.getattr("st_size")?.extract()?;
                let mode = info.getattr("st_mode")?.extract::<u32>()?;
                backup_file(files, &expected, Some(size), mode & 0o170000 == 0o100000)?;
            }
            Err(e) if e.is_instance_of::<PyFileNotFoundError>(py) => {
                backup_file(files, &expected, None, false)?
            }
            Err(e) if e.is_instance_of::<PyOSError>(py) => {
                files.set_item("state", "down")?;
                return issue(out, "шара перестала отвечать: файлы проверены не все");
            }
            Err(e) => return Err(e),
        }
    }
    files.set_item("state", "ok")
}

#[pyfunction]
pub(super) fn backup_rotate_fields<'py>(
    db: &Obj<'py>,
    current: i64,
    prefix: &str,
    updates: &Obj<'py>,
    stamp: &Obj<'py>,
) -> PyResult<()> {
    if version(db)? != current {
        return Err(PyValueError::new_err(
            "rotation requires the current schema",
        ));
    }
    let pattern = format!("{prefix}*");
    let secrets = "SELECT id, secret_enc FROM mcp_servers";
    let stored = db.all(secrets, ())?;
    let aliases = PyDict::new(db.py());
    for row in db
        .run(
            "SELECT key, value FROM settings WHERE key GLOB ?",
            (&pattern,),
        )?
        .try_iter()?
    {
        let row = row?;
        aliases.set_item(row.get_item(0)?, row.get_item(1)?)?;
    }
    db.run("DELETE FROM settings WHERE key GLOB ?", (&pattern,))?;
    for statement in updates.try_iter()? {
        db.run(statement?.extract::<&str>()?, ())?;
    }
    let after = PyDict::new(db.py());
    for row in db.run(secrets, ())?.try_iter()? {
        let row = row?;
        after.set_item(row.get_item(0)?, row.get_item(1)?)?;
    }
    for row in stored.try_iter()? {
        let row = row?;
        let old = stamp.call1((row.get_item(1)?,))?;
        let new = stamp.call1((after.as_any().get_item(row.get_item(0)?)?,))?;
        let original = aliases.get_item(format!("{prefix}{old}"))?.unwrap_or(old);
        db.run(
            "INSERT INTO settings(key, value) VALUES(?, ?)",
            (format!("{prefix}{new}"), original),
        )?;
    }
    Ok(())
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(backup_prepare, m)?)?;
    m.add_function(wrap_pyfunction!(backup_check_fields, m)?)?;
    m.add_function(wrap_pyfunction!(backup_check_files, m)?)?;
    m.add_function(wrap_pyfunction!(backup_rotate_fields, m)?)?;
    Ok(())
}
