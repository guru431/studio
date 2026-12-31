//! Операции копирования и проверка восстановления из CLI. Все ресурсы
//! проверки принадлежат временному каталогу, запись результата выполняется
//! отдельно, в том числе при отказе запуска.
use crate::{
    operator_commands::rehearsal_probe,
    operator_flow::with_database,
    snapshot_jobs::snapshot_record_copy,
    snapshot_operations::{snapshot_migration, snapshot_rehearsal},
    sqlite::Obj,
};
use pyo3::exceptions::{PyKeyError, PyOSError, PyRuntimeError, PyTypeError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::PyDict;

fn message(app: &Obj<'_>, text: &Obj<'_>, failed: bool) -> PyResult<()> {
    let py = app.py();
    let dest = app
        .getattr("sys")?
        .getattr(if failed { "stderr" } else { "stdout" })?;
    py.import("builtins")?
        .call_method("print", (text,), Some(&obj!(py,"file"=>dest)))?;
    Ok(())
}

#[pyfunction]
fn operator_backup(app: &Obj<'_>) -> PyResult<u8> {
    let py = app.py();
    let cfg = match app.getattr("config")?.call_method0("load") {
        Err(e) if e.is_instance_of::<PyRuntimeError>(py) => {
            message(app, e.value(py).as_any(), true)?;
            return Ok(2);
        }
        cfg => cfg?,
    };
    let path = cfg.getattr("db_path")?;
    if !path.call_method0("is_file")?.is_truthy()? {
        message(
            app,
            format!("нет базы {path}").into_pyobject(py)?.as_any(),
            true,
        )?;
        return Ok(2);
    }
    let copy = || -> PyResult<u8> {
        let action = wrap_pyfunction!(daily_locked, py)?;
        app.call_method1("_locked", (cfg, action, app))?.extract()
    };
    match copy() {
        Err(e) if e.is_instance(py, &app.getattr("sqlite3")?.getattr("Error")?) => {
            let kind = e.get_type(py).name()?;
            let text = format!("не удалось взять блокировку копии ({kind})");
            message(app, text.into_pyobject(py)?.as_any(), true)?;
            Ok(1)
        }
        outcome => outcome,
    }
}

#[pyfunction]
fn daily_locked<'py>(cfg: &Obj<'py>, app: &Obj<'py>) -> PyResult<u8> {
    let result = app.call_method1("_copy_backup", (cfg,))?.extract()?;
    snapshot_record_copy(
        cfg,
        &app.getattr("COPY_KEY")?,
        result == 0,
        &app.getattr("clock")?.getattr("NOW")?,
        &app.getattr("sys")?.getattr("stderr")?,
    )?;
    Ok(result)
}

#[pyfunction]
fn migration_locked<'py>(cfg: &Obj<'py>, app: &Obj<'py>) -> PyResult<(u8, Option<String>)> {
    let hooks = (
        app.getattr("_backup_folder")?,
        app.getattr("_publish_backup")?,
        app.getattr("_rotate_backups")?,
    );
    snapshot_migration(
        cfg,
        app.getattr("db")?.getattr("VERSION")?.extract()?,
        &app.getattr("MIGRATION_NAME")?,
        &app.getattr("clock")?.getattr("NOW")?,
        hooks,
    )
}

#[pyfunction]
fn operator_migration_copy(app: &Obj<'_>, cfg: &Obj<'_>) -> PyResult<u8> {
    if !cfg
        .getattr("db_path")?
        .call_method0("exists")?
        .is_truthy()?
    {
        return Ok(0);
    }
    let py = app.py();
    let action = wrap_pyfunction!(migration_locked, py)?;
    let (result, text): (u8, Option<String>) =
        app.call_method1("_locked", (cfg, action, app))?.extract()?;
    if let Some(text) = text.filter(|s| !s.is_empty()) {
        message(app, text.into_pyobject(py)?.as_any(), result != 0)?;
    }
    Ok(result)
}

fn stop_web(app: &Obj<'_>, web: &Obj<'_>) -> PyResult<()> {
    let py = app.py();
    web.call_method0("terminate")?;
    match web.call_method("wait", (), Some(&obj!(py,"timeout"=>10))) {
        Err(e) if e.is_instance(py, &app.getattr("subprocess")?.getattr("TimeoutExpired")?) => {
            web.call_method0("kill")?;
            web.call_method0("wait")?;
        }
        result => {
            result?;
        }
    }
    Ok(())
}

fn rehearse<'py>(
    app: &Obj<'py>,
    source: &Obj<'py>,
    meta: &Bound<'py, PyDict>,
    resources: &Obj<'py>,
) -> PyResult<bool> {
    let py = app.py();
    let key = app
        .getattr("os")?
        .getattr("environ")?
        .call_method1("get", ("STUDIO_DATA_KEY", ""))?;
    app.call_method1("Fernet", (&key,))?;
    meta.set_item("stage", "copy")?;
    let temp = app.getattr("tempfile")?.call_method(
        "TemporaryDirectory",
        (),
        Some(&obj!(py,"prefix"=>"studio-rehearsal-")),
    )?;
    let folder = resources.call_method1("enter_context", (temp,))?;
    let root = app.call_method1("Path", (folder,))?;
    let origin = "https://studio.example.com";
    let cfg = app.getattr("config")?.call_method1(
        "Config",
        (
            key,
            root.call_method1("joinpath", ("studio.db",))?,
            root.call_method1("joinpath", ("media",))?,
            origin,
        ),
    )?;
    let secrets = app.getattr("secrets")?;
    let credentials = (
        secrets.call_method1("token_hex", (12,))?,
        secrets.call_method1("token_urlsafe", (24,))?,
        secrets.call_method1("token_hex", (16,))?,
    );
    let limits = (
        app.getattr("VERIFY_RESERVE")?.extract()?,
        app.getattr("_BACKUP_NAMES")?.extract()?,
    );
    let parent = app
        .call_method1("Path", (app.getattr("__file__")?,))?
        .getattr("parent")?;
    let services = (
        app.getattr("db")?,
        app.getattr("_check_copy")?,
        app.getattr("security")?.getattr("hash_password")?,
        app.getattr("clock")?.getattr("NOW")?,
        parent,
    );
    let Some((env, args, sock, payload)) = snapshot_rehearsal(
        source,
        &root,
        meta,
        &cfg,
        limits,
        credentials.clone(),
        services,
    )?
    else {
        return Ok(false);
    };
    let process = app.getattr("subprocess")?;
    let null = process.getattr("DEVNULL")?;
    let options = obj!(py,"env"=>env,"stdout"=>&null,"stderr"=>&null);
    let web = resources.call_method1(
        "enter_context",
        (process.call_method("Popen", (args,), Some(&options))?,),
    )?;
    let tested = || -> PyResult<bool> {
        let transport = app.call_method(
            "_RehearsalTransport",
            (),
            Some(&obj!(py,"uds"=>sock.str()?)),
        )?;
        let options =
            obj!(py,"base_url"=>origin,"transport"=>transport,"timeout"=>5,"trust_env"=>false);
        let http = app.getattr("httpx")?;
        let client = http.call_method("Client", (), Some(&options))?;
        let time = app.getattr("time")?;
        let tested = rehearsal_probe(
            &web,
            &client,
            meta,
            credentials,
            (
                origin.into_pyobject(py)?.into_any(),
                app.getattr("auth")?.getattr("COOKIE")?,
                payload.into_any(),
            ),
            (
                time.getattr("monotonic")?,
                time.getattr("sleep")?,
                http.getattr("HTTPError")?,
            ),
        );
        client.call_method0("close")?;
        tested
    };
    let result = tested();
    stop_web(app, &web)?;
    result
}

#[pyfunction]
fn operator_rehearsal<'py>(
    app: &Obj<'py>,
    source: &Obj<'py>,
    record: Option<&Obj<'py>>,
) -> PyResult<u8> {
    let py = app.py();
    let meta = obj!(py,"ok"=>false,"stage"=>"key");
    let run = || -> PyResult<bool> {
        let stack = py.import("contextlib")?.call_method0("ExitStack")?;
        let result = rehearse(app, source, &meta, &stack);
        stack.call_method0("close")?;
        result
    };
    let outcome = match run() {
        Ok(true) => {
            meta.set_item("ok", true)?;
            meta.set_item("stage", "done")?;
            Ok(0)
        }
        Ok(false) => Ok(1),
        Err(e)
            if e.is_instance_of::<PyValueError>(py)
                || e.is_instance_of::<PyKeyError>(py)
                || e.is_instance_of::<PyTypeError>(py)
                || e.is_instance_of::<PyOSError>(py)
                || e.is_instance(py, &app.getattr("sqlite3")?.getattr("Error")?)
                || e.is_instance(py, &app.getattr("httpx")?.getattr("HTTPError")?) =>
        {
            Ok(1)
        }
        Err(e) => Err(e),
    };
    if let Some(record) = record {
        with_database(&app.getattr("db")?, record, |conn| {
            let fields = obj!(py,"ok"=>meta.as_any().get_item("ok")?,"at"=>app.getattr("clock")?.call_method0("NOW")?);
            app.call_method1("_record_result", (conn, "restore_rehearsal", fields))?;
            Ok(())
        })?;
    }
    let output = app.getattr("core")?.call_method1("json_encode", (meta,))?;
    message(app, &output, false)?;
    outcome
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(operator_backup, m)?)?;
    m.add_function(wrap_pyfunction!(operator_migration_copy, m)?)?;
    m.add_function(wrap_pyfunction!(operator_rehearsal, m)?)?;
    Ok(())
}
