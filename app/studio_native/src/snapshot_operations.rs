//! Переход на новую схему, копии при смене ключа и запуск репетиции восстановления.
use crate::backup_report::backup_report;
use crate::database_handles::{database_seal_copy, database_snapshot};
use crate::maintenance::backup_status;
use crate::operator_commands::rehearsal_prepare;
use crate::operator_flow::with_database;
use crate::service_records::snapshot_schema;
use crate::snapshot_files::{publish_rotation, rehearsal_launch};
use crate::snapshot_index::snapshot_parts;
use crate::sqlite::Obj;
use pyo3::prelude::*;
use pyo3::types::{PyBytes, PyDict, PyList};

type Triple<'py> = (Obj<'py>, Obj<'py>, Obj<'py>);

fn temporary<'py, T>(
    parent: &Obj<'py>,
    prefix: &str,
    action: impl FnOnce(Obj<'py>) -> PyResult<T>,
) -> PyResult<T> {
    let py = parent.py();
    let tmp = py.import("tempfile")?.call_method(
        "TemporaryDirectory",
        (),
        Some(&obj!(py,"prefix"=>prefix,"dir"=>parent)),
    )?;
    let result = tmp
        .getattr("name")
        .and_then(|name| parent.call_method1("joinpath", (name,)))
        .and_then(action);
    tmp.call_method0("cleanup")?;
    result
}

fn read_only<'py, T>(
    source: &Obj<'py>,
    action: impl FnOnce(&Obj<'py>) -> PyResult<T>,
) -> PyResult<T> {
    let py = source.py();
    let uri = source
        .call_method0("resolve")?
        .call_method0("as_uri")?
        .add("?mode=ro")?;
    let src = py
        .import("sqlite3")?
        .call_method("connect", (uri,), Some(&obj!(py,"uri"=>true)))?;
    let result = action(&src);
    src.call_method0("close")?;
    result
}

#[pyfunction]
pub(super) fn snapshot_migration<'py>(
    cfg: &Obj<'py>,
    version: i64,
    pattern: &Obj<'py>,
    now: &Obj<'py>,
    operations: Triple<'py>,
) -> PyResult<(u8, Option<String>)> {
    let py = cfg.py();
    let (folder, publish, rotate) = operations;
    let db = cfg.getattr("db_path")?;
    read_only(&db, |src| {
        let previous = snapshot_schema(src)?.extract::<i64>()?;
        if previous == version {
            return Ok((0, None));
        }
        if previous > version {
            return Ok((
                1,
                Some("migration backup: database schema is newer than the image".into()),
            ));
        }
        let dir = folder.call1((cfg,))?;
        dir.call_method("mkdir", (), Some(&obj!(py,"mode"=>0o700,"exist_ok"=>true)))?;
        let migrations = dir.call_method1("joinpath", ("migrations",))?;
        let (target, name) = temporary(&db.getattr("parent")?, ".studio-migration-", |path| {
            let local = path.call_method1("joinpath", ("snapshot.db",))?;
            with_database(&py.import("sqlite3")?.into_any(), &local, |dst| {
                database_snapshot(src, dst, Some(previous))
            })?;
            let time = py.import("datetime")?;
            let date = time.getattr("datetime")?.call_method1(
                "fromtimestamp",
                (now.call0()?, time.getattr("timezone")?.getattr("utc")?),
            )?;
            let stamp = date.call_method1("strftime", ("%Y%m%dT%H%M%SZ",))?;
            let nonce = py.import("secrets")?.call_method1("token_hex", (6,))?;
            let name = format!("schema-{previous}-{stamp}-{nonce}.db");
            let target = migrations.call_method1("joinpath", (&name,))?;
            publish.call1((local, &target))?;
            Ok((target, name))
        })?;
        rotate.call1((dir, target))?;
        snapshot_parts(&migrations, false, pattern)?;
        Ok((0, Some(format!("migration backup: {name}"))))
    })
}

#[pyfunction]
pub(super) fn snapshot_rotation<'py>(
    cfg: &Obj<'py>,
    target: &Obj<'py>,
    backup: &Obj<'py>,
    key: &Obj<'py>,
    names: Vec<String>,
    services: Triple<'py>,
) -> PyResult<()> {
    let py = cfg.py();
    let (db, rotate, verify) = services;
    temporary(&target.getattr("parent")?, ".studio-rotate-", |folder| {
        let original = folder.call_method1("joinpath", ("original.db",))?;
        let candidate = folder.call_method1("joinpath", ("candidate.db",))?;
        let sqlite = py.import("sqlite3")?.into_any();
        for (src, dst) in [
            (&cfg.getattr("db_path")?, &original),
            (&original, &candidate),
        ] {
            read_only(src, |source| {
                with_database(&sqlite, dst, |dest| database_snapshot(source, dest, None))
            })?;
        }
        with_database(&db, &candidate, |conn| {
            rotate.call1((conn, cfg, key))?;
            let report = backup_report(py, names, false)?;
            let updated = py.import("dataclasses")?.call_method(
                "replace",
                (cfg,),
                Some(&obj!(py,"data_key"=>key)),
            )?;
            verify.call(
                (conn, updated, &report),
                Some(&obj!(py,"check_media"=>false)),
            )?;
            database_seal_copy(conn, report.as_any())
        })?;
        publish_rotation(
            py,
            original.extract()?,
            candidate.extract()?,
            backup.extract()?,
            target.extract()?,
        )
    })
}

#[pyfunction]
pub(super) fn snapshot_verify_result<'py>(
    cfg: &Obj<'py>,
    report: &Obj<'py>,
    latest: bool,
    db: &Obj<'py>,
    record: &Obj<'py>,
    err: &Obj<'py>,
) -> PyResult<u8> {
    let py = cfg.py();
    if latest
        && cfg
            .getattr("db_path")?
            .call_method0("is_file")?
            .is_truthy()?
    {
        let saved = with_database(db, &cfg.getattr("db_path")?, |conn| {
            record.call1((conn, report))
        });
        if let Err(e) = saved {
            if !e.is_instance(py, &py.import("sqlite3")?.getattr("Error")?) {
                return Err(e);
            }
            err.call_method1(
                "write",
                (format!(
                    "итог проверки не записан в базу ({})\n",
                    e.get_type(py).name()?
                ),),
            )?;
        }
    }
    backup_status(report)
}

type Launch<'py> = (
    Bound<'py, PyDict>,
    Bound<'py, PyList>,
    Obj<'py>,
    Bound<'py, PyBytes>,
);
#[pyfunction]
pub(super) fn snapshot_rehearsal<'py>(
    source: &Obj<'py>,
    root: &Obj<'py>,
    meta: &Bound<'py, PyDict>,
    cfg: &Obj<'py>,
    checks: (u64, Vec<String>),
    credentials: Triple<'py>,
    services: (Obj<'py>, Obj<'py>, Obj<'py>, Obj<'py>, Obj<'py>),
) -> PyResult<Option<Launch<'py>>> {
    let (db, check, hash, now, app) = services;
    let (reserve, names) = checks;
    let py = source.py();
    let shutil = py.import("shutil")?;
    let size = source
        .call_method0("stat")?
        .getattr("st_size")?
        .extract::<u64>()?;
    let free = shutil
        .call_method1("disk_usage", (root,))?
        .getattr("free")?
        .extract::<u64>()?;
    if free < size.saturating_add(reserve.max(size / 10)) {
        meta.set_item("stage", "space")?;
        return Ok(None);
    }
    let copy = cfg.getattr("db_path")?;
    let media = cfg.getattr("media_dir")?;
    let socket = root.call_method1("joinpath", ("web.sock",))?;
    media.call_method0("mkdir")?;
    root.call_method1("joinpath", ("tmp",))?
        .call_method0("mkdir")?;
    shutil.call_method1("copyfile", (source, &copy))?;
    let report = backup_report(py, names.clone(), false)?;
    let payload = with_database(&db, &copy, |conn| {
        check.call((conn, cfg, &report), Some(&obj!(py,"check_media"=>false)))?;
        rehearsal_prepare(
            conn,
            meta,
            &report,
            names,
            credentials,
            (db.getattr("next_user_id")?, hash, now, media.clone()),
        )
    })?;
    let Some(payload) = payload else {
        return Ok(None);
    };
    let (env, args) = rehearsal_launch(
        &py.import("os")?.getattr("environ")?,
        &cfg.getattr("data_key")?.extract::<String>()?,
        &copy,
        &media,
        &cfg.getattr("origin")?.extract::<String>()?,
        &py.import("sys")?
            .getattr("executable")?
            .extract::<String>()?,
        &app,
        &socket,
    )?;
    meta.set_item("stage", "startup")?;
    Ok(Some((env, args, socket, payload)))
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(snapshot_migration, m)?)?;
    m.add_function(wrap_pyfunction!(snapshot_rotation, m)?)?;
    m.add_function(wrap_pyfunction!(snapshot_verify_result, m)?)?;
    m.add_function(wrap_pyfunction!(snapshot_rehearsal, m)?)?;
    Ok(())
}
