//! Локальные команды оператора. Выбор команды, коды возврата и работа с отдельными копиями.
use crate::agent_json::json_encode;
use crate::operator_commands::operator_command;
use crate::operator_flow::with_database;
use crate::operator_input::operator_rotation_ready;
use crate::snapshot_operations::{snapshot_rotation, snapshot_verify_result};
use crate::sqlite::Obj;
use pyo3::exceptions::{PyOSError, PyRuntimeError, PyTypeError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList};

fn output(py: Python<'_>, code: u8, message: impl std::fmt::Display) -> PyResult<u8> {
    let stream = if code == 0 { "stdout" } else { "stderr" };
    py.import("sys")?
        .getattr(stream)?
        .call_method1("write", (format!("{message}\n"),))?;
    Ok(code)
}

#[pyfunction]
fn operator_verify(app: &Obj<'_>, args: &Bound<'_, PyList>) -> PyResult<u8> {
    let py = app.py();
    let cfg = match app.getattr("config")?.call_method0("load") {
        Err(err) if err.is_instance_of::<PyRuntimeError>(py) => {
            return output(py, 2, err.value(py));
        }
        result => result?,
    };
    app.getattr("state")?.setattr("CFG", &cfg)?;
    let newest = args.is_empty();
    let path = if newest {
        py.None().into_bound(py)
    } else {
        args.get_item(0)?
    };
    let report = app.call_method1("verify_backup", (path,))?;
    output(
        py,
        0,
        json_encode(&report, false, true, false, None, Some(1))?,
    )?;
    snapshot_verify_result(
        &cfg,
        &report,
        newest,
        &app.getattr("db")?,
        &app.getattr("record_check")?,
        &py.import("sys")?.getattr("stderr")?,
    )
}

#[pyfunction]
fn operator_rotate(app: &Obj<'_>, target: &Obj<'_>, values: &Obj<'_>) -> PyResult<u8> {
    let py = app.py();
    let target = target.call_method0("absolute")?;
    let backup = target.call_method1("with_name", (target.getattr("name")?.add(".before")?,))?;
    let key = values.call_method1("get", ("STUDIO_NEW_DATA_KEY", ""))?;
    let ready = (|| -> PyResult<_> {
        let cfg = app.getattr("config")?.call_method0("load")?;
        app.call_method1("Fernet", (&key,))?;
        let decode = py.import("base64")?.getattr("urlsafe_b64decode")?;
        let spool = py.import("media_spool")?;
        let allowed = operator_rotation_ready(&cfg, &target, &backup, &key, &decode, &spool)?;
        Ok((cfg, allowed))
    })();
    let cfg = match ready {
        Ok((cfg, true)) => cfg,
        Ok((_, false)) => {
            return output(
                py,
                2,
                "Завершите или удалите прерванные задания «Медиа» с разовым прокси перед ротацией",
            );
        }
        Err(err)
            if err.is_instance_of::<PyValueError>(py)
                || err.is_instance_of::<PyRuntimeError>(py)
                || err.is_instance_of::<PyOSError>(py) =>
        {
            return output(
                py,
                2,
                "Проверьте исходную базу, новый ключ STUDIO_NEW_DATA_KEY и свободный путь для копий",
            );
        }
        Err(err) => return Err(err),
    };
    let services = (
        app.getattr("db")?,
        app.getattr("_rotated_copy")?,
        app.getattr("_check_copy")?,
    );
    match snapshot_rotation(
        &cfg,
        &target,
        &backup,
        &key,
        app.getattr("_BACKUP_NAMES")?.extract()?,
        services,
    ) {
        Ok(()) => output(
            py,
            0,
            "Проверенная копия и резервная копия исходной базы готовы",
        ),
        Err(err)
            if err.is_instance_of::<PyOSError>(py)
                || err.is_instance_of::<PyValueError>(py)
                || err.is_instance_of::<PyTypeError>(py)
                || err.is_instance(py, &app.getattr("InvalidToken")?)
                || err.is_instance(py, &app.getattr("sqlite3")?.getattr("Error")?) =>
        {
            output(
                py,
                1,
                "Ротация не выполнена. Проверьте схему, ключ, целостность базы и свободное место",
            )
        }
        Err(err) => Err(err),
    }
}

#[pyfunction]
fn operator_run<'py>(
    app: &Obj<'py>,
    argv: &Bound<'py, PyList>,
    folder: &Obj<'py>,
    read: &Obj<'py>,
) -> PyResult<u8> {
    let py = app.py();
    let load = app.getattr("config")?.getattr("load")?;
    let newest = app.getattr("_newest_backup")?;
    let (command, args) = match operator_command(argv, folder, &load, &newest, read) {
        Err(err) if err.is_instance_of::<PyValueError>(py) => {
            let code = if argv.len() == 3 && argv.get_item(0)?.eq("rehearse-restore")? {
                1
            } else {
                2
            };
            return output(py, code, err.value(py));
        }
        result => result?,
    };
    let command = command.as_deref().unwrap_or_default();
    let sqlite_error = app.getattr("sqlite3")?.getattr("Error")?;
    match command {
        "set-email" | "recover-email" | "create-admin" | "backup" | "rotate-data-key" => {
            app.call_method1(command.replace('-', "_"), args)?.extract()
        }
        "verify-backup" => app.call_method1("verify_command", args)?.extract(),
        "migration-backup" => match load
            .call0()
            .and_then(|cfg| app.call_method1("migration_backup", (cfg,)))
        {
            Ok(result) => result.extract(),
            Err(err)
                if err.is_instance_of::<PyOSError>(py)
                    || err.is_instance_of::<PyRuntimeError>(py)
                    || err.is_instance(py, &sqlite_error) =>
            {
                output(
                    py,
                    1,
                    format!("migration backup failed ({})", err.get_type(py).name()?),
                )
            }
            Err(err) => Err(err),
        },
        "rehearse-restore" => {
            if args.get_item(0)?.is_none() {
                Ok(1)
            } else {
                app.call_method1("rehearsal", args)?.extract()
            }
        }
        "record-rehearsal" => {
            let path = load.call0()?.getattr("db_path")?;
            with_database(&app.getattr("db")?, &path, |db| {
                let report = obj!(py, "ok"=>args.get_item(0)?, "at"=>app.getattr("clock")?.call_method0("NOW")?);
                app.call_method1("_record_result", (db, "restore_rehearsal", report))?;
                Ok(0)
            })
        }
        "reconcile-media" => {
            let paths = obj!(py, "list_paths"=>args.get_item(2)?);
            match app.call_method(
                "reconcile_media",
                (args.get_item(0)?, args.get_item(1)?),
                Some(&paths),
            ) {
                Ok(report) => output(py, 0, json_encode(&report, false, true, false, None, None)?),
                Err(err)
                    if err.is_instance_of::<PyOSError>(py)
                        || err.is_instance(py, &sqlite_error)
                        || err.is_instance_of::<PyValueError>(py)
                        || err.is_instance_of::<PyTypeError>(py) =>
                {
                    output(
                        py,
                        1,
                        "сверка медиа не выполнена: копия или хранилище недоступны либо повреждены",
                    )
                }
                Err(err) => Err(err),
            }
        }
        _ => output(py, 2, app.getattr("USAGE")?),
    }
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(operator_run, m)?)?;
    m.add_function(wrap_pyfunction!(operator_verify, m)?)?;
    m.add_function(wrap_pyfunction!(operator_rotate, m)?)?;
    Ok(())
}
