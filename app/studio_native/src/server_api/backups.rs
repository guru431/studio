//! Проверка и публикация локальных копий. Ссылку на модуль команды
//! принимаем от вызывающего кода: manage.py также запускается как __main__.
use super::{Dict, now};
use crate::{
    database_handles::database_integrity,
    maintenance::backup_media,
    media_reconcile::backup_inventory,
    operator_flow::{operator_mail, operator_provision},
    request_state::scope,
    service_records::snapshot_media,
    snapshot_files::publish_snapshot,
    snapshot_index::snapshot_directory,
    snapshot_jobs::snapshot_daily,
    snapshot_verification::{check_snapshot, rotate_database, verify_database},
    sqlite::{Obj, write},
};
use pyo3::prelude::*;
use pyo3::types::PyDict;
use std::path::PathBuf;

#[pyfunction]
fn operator_account_result(py: Python<'_>, outcome: (bool, String)) -> PyResult<u8> {
    let (ok, message) = outcome;
    if !message.is_empty() {
        let stream = py
            .import("sys")?
            .getattr(if ok { "stdout" } else { "stderr" })?;
        py.import("builtins")?
            .call_method("print", (message,), Some(&obj!(py,"file"=>stream)))?;
    }
    Ok(if ok { 0 } else { 2 })
}

#[pyfunction]
fn operator_account_action(values: &Dict<'_>, recover: Option<bool>) -> PyResult<u8> {
    let py = values.py();
    let pattern = py.import("auth")?.getattr("LOGIN_RE")?;
    let email = py.import("email_accounts")?.getattr("email_address")?;
    let load = py.import("config")?.getattr("load")?;
    let database = py.import("db")?.into_any();
    let result = if let Some(action) = recover {
        operator_mail(
            values,
            action,
            pattern.extract()?,
            &email,
            &load,
            (
                database,
                py.import("state")?.into_any(),
                py.import("security_log")?.getattr("record")?,
            ),
        )?
    } else {
        operator_provision(
            values,
            pattern.extract()?,
            &email,
            &load,
            (
                database,
                py.import("security")?.into_any(),
                py.import("clock")?.getattr("NOW")?,
            ),
        )?
    };
    operator_account_result(py, result)
}

#[pyfunction]
fn operator_locked<'py>(
    cfg: &Obj<'py>,
    operation: &Obj<'py>,
    app: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    scope(&app.call_method1("_backup_lock", (cfg,))?, |_| {
        operation.call1((cfg, app))
    })
}

fn read_copy<'py, T>(
    path: &Obj<'py>,
    query: &str,
    action: impl FnOnce(&Obj<'py>) -> PyResult<T>,
) -> PyResult<T> {
    let py = path.py();
    let uri = path.call_method0("as_uri")?.add(query)?;
    let conn = py
        .import("sqlite3")?
        .call_method("connect", (uri,), Some(&obj!(py,"uri"=>true)))?;
    let result = action(&conn);
    conn.call_method0("close")?;
    result
}

#[pyfunction]
fn operator_publish_copy(local: &Obj<'_>, target: &Obj<'_>) -> PyResult<()> {
    let py = local.py();
    read_copy(local, "?mode=ro", database_integrity)?;
    publish_snapshot(
        local,
        target,
        &py.import("shutil")?.getattr("copyfile")?,
        &py.import("os")?.getattr("replace")?,
    )
}

#[pyfunction]
fn operator_copy_today(app: &Obj<'_>, cfg: &Obj<'_>) -> PyResult<u8> {
    let py = cfg.py();
    let day = app.getattr("datetime")?.call_method1(
        "fromtimestamp",
        (now(py)?, app.getattr("timezone")?.getattr("utc")?),
    )?;
    let name = day.call_method1("strftime", ("studio-%Y%m%d.db",))?;
    let sys = py.import("sys")?;
    snapshot_daily(
        cfg,
        name.extract()?,
        (
            app.getattr("_backup_folder")?,
            app.getattr("_publish_backup")?,
            app.getattr("_rotate_backups")?,
        ),
        &sys.getattr("stdout")?,
        &sys.getattr("stderr")?,
    )
}

#[pyfunction]
fn operator_newest_copy<'py>(folder: &Obj<'py>, pattern: &str) -> PyResult<Option<Obj<'py>>> {
    let (_, name) = snapshot_directory(folder, pattern, true)?;
    match name {
        Some(name) if name.is_truthy()? => folder.call_method1("joinpath", (name,)).map(Some),
        _ => Ok(None),
    }
}

#[pyfunction]
fn operator_check_copy(
    app: &Obj<'_>,
    conn: &Obj<'_>,
    cfg: &Obj<'_>,
    out: &Dict<'_>,
    check_media: bool,
) -> PyResult<()> {
    let py = app.py();
    let media = if check_media {
        Some((
            py.import("clock")?.getattr("NOW")?,
            app.getattr("VERIFY_FILES_SEC")?.extract()?,
        ))
    } else {
        None
    };
    let database = py.import("db")?;
    verify_database(
        conn,
        cfg,
        out,
        (
            database.getattr("VERSION")?.extract()?,
            database.getattr("migrate")?,
        ),
        &app.getattr("ENCRYPTED_BACKUP_FIELDS")?,
        (app.getattr("Fernet")?, app.getattr("InvalidToken")?),
        media,
    )
}

#[pyfunction]
fn operator_rotate_copy(
    app: &Obj<'_>,
    conn: &Obj<'_>,
    cfg: &Obj<'_>,
    new_key: &Obj<'_>,
) -> PyResult<()> {
    let py = conn.py();
    let cleaner = py.import("cleaner_route")?;
    let sources = py.import("mcp_sources")?;
    let key = cfg.getattr("data_key")?;
    let before = app.call_method1("Fernet", (&key,))?;
    let after = app.call_method1("Fernet", (new_key,))?;
    let cipher = app
        .getattr("core")?
        .call_method1("RotationCipher", (before, &after))?;
    conn.call_method1("create_function", ("rotate_fernet", 1, cipher))?;
    write(conn, true, || {
        rotate_database(
            conn,
            py.import("db")?.getattr("VERSION")?.extract()?,
            &app.getattr("_ROTATION_UPDATES")?,
            &sources,
            (py.import("security")?.getattr("DERIVATION_SEED_KEY")?, key),
            &after,
            &cleaner,
        )
    })
}

#[pyfunction]
fn operator_verify_copy<'py>(app: &Obj<'py>, path: &Obj<'py>) -> PyResult<Dict<'py>> {
    let py = app.py();
    let files = (
        app.getattr("_backup_folder")?,
        app.getattr("_newest_backup")?,
        app.getattr("shutil")?.getattr("disk_usage")?,
        app.getattr("secrets")?.getattr("token_hex")?,
    );
    check_snapshot(
        &py.import("state")?.getattr("CFG")?,
        path,
        app.getattr("_BACKUP_NAMES")?.extract()?,
        app.getattr("VERIFY_RESERVE")?.extract()?,
        &py.import("clock")?.getattr("NOW")?,
        files,
        &app.getattr("_check_copy")?,
    )
}

#[pyfunction(signature=(source,folder,*,list_paths=false))]
fn operator_reconcile_media<'py>(
    source: &Obj<'py>,
    folder: PathBuf,
    list_paths: bool,
) -> PyResult<Dict<'py>> {
    let path = source.call_method0("resolve")?;
    let expected = read_copy(&path, "?mode=ro&immutable=1", |conn| {
        backup_media(&snapshot_media(conn)?)
    })?;
    backup_inventory(folder, &expected, list_paths)
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    functions!(
        m,
        operator_account_action,
        operator_account_result,
        operator_locked,
        operator_publish_copy,
        operator_copy_today,
        operator_newest_copy,
        operator_check_copy,
        operator_rotate_copy,
        operator_verify_copy,
        operator_reconcile_media
    )
}
