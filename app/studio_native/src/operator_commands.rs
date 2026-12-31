//! Параметры команд хоста и проверка пробного восстановления.
use crate::backup_report::{manage_operation, rehearsal_issue};
use crate::snapshot_files::rehearsal_records;
use crate::sqlite::Obj;
use pyo3::exceptions::{PyKeyError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{PyBytes, PyDict, PyList, PySlice, PyTuple};

type Dict<'py> = Bound<'py, PyDict>;
type Tuple<'py> = Bound<'py, PyTuple>;
type Three<'py> = (Obj<'py>, Obj<'py>, Obj<'py>);
type Four<'py> = (Obj<'py>, Obj<'py>, Obj<'py>, Obj<'py>);

#[pyfunction]
pub(super) fn operator_command<'py>(
    argv: &Bound<'py, PyList>,
    folder: &Obj<'py>,
    load: &Obj<'py>,
    newest: &Obj<'py>,
    read: &Obj<'py>,
) -> PyResult<(Option<String>, Tuple<'py>)> {
    let py = argv.py();
    let command = manage_operation(argv)?;
    let path = py.import("pathlib")?.getattr("Path")?;
    let media = || -> PyResult<_> {
        if !folder.is_truthy()? {
            return Err(PyValueError::new_err(
                "укажите каталог хранилища в STUDIO_MEDIA_DIR",
            ));
        }
        path.call1((folder,))
    };
    let args = match command.as_deref() {
        Some("set-email" | "recover-email" | "create-admin") => {
            (read.call0()?,).into_pyobject(py)?
        }
        Some("verify-backup") => {
            (argv
                .as_any()
                .get_item(PySlice::new(py, 1, argv.len() as isize, 1))?,)
                .into_pyobject(py)?
        }
        Some("rotate-data-key") => {
            (path.call1((argv.get_item(1)?,))?, read.call0()?).into_pyobject(py)?
        }
        Some("reconcile-media") => {
            (path.call1((argv.get_item(1)?,))?, media()?, argv.len() == 3).into_pyobject(py)?
        }
        Some("record-rehearsal") => (argv.get_item(1)?.eq("ok")?,).into_pyobject(py)?,
        Some("rehearse-restore") => {
            let arg = argv.get_item(1)?;
            let cfg = if argv.len() == 3 {
                Some(load.call0()?)
            } else {
                None
            };
            let source = if arg.eq("newest")? {
                let base = match &cfg {
                    Some(cfg) => cfg.getattr("media_dir")?,
                    None => media()?,
                };
                newest.call1((base.call_method1("joinpath", ("backup",))?,))?
            } else {
                path.call1((arg,))?
            };
            if let Some(cfg) = cfg {
                let dest = cfg.getattr("db_path")?;
                if source.is_none()
                    || !source.call_method0("is_file")?.is_truthy()?
                    || !dest.call_method0("is_file")?.is_truthy()?
                    || source.call_method1("samefile", (&dest,))?.is_truthy()?
                {
                    return Err(PyValueError::new_err(
                        "rehearsal requires a backup separate from STUDIO_DB",
                    ));
                }
                (source, dest).into_pyobject(py)?
            } else {
                (source,).into_pyobject(py)?
            }
        }
        _ => PyTuple::empty(py),
    };
    Ok((command, args))
}

#[pyfunction]
pub(super) fn rehearsal_prepare<'py>(
    conn: &Obj<'py>,
    meta: &Dict<'py>,
    report: &Dict<'py>,
    names: Vec<String>,
    credentials: Three<'py>,
    services: Four<'py>,
) -> PyResult<Option<Bound<'py, PyBytes>>> {
    for key in ["schema_from", "schema_to"] {
        meta.set_item(key, report.call_method1("get", (key,))?)?;
    }
    if let Some(issue) = rehearsal_issue(report, names)? {
        meta.set_item("stage", issue)?;
        return Ok(None);
    }
    let (login, password, file_id) = credentials;
    let (next, hash, now, folder) = services;
    let user = next.call1((conn,))?.extract()?;
    rehearsal_records(
        conn,
        user,
        login.extract()?,
        &hash.call1((password,))?,
        &now,
        file_id.extract()?,
        folder
            .call_method1("joinpath", ("rehearsal.txt",))?
            .extract()?,
    )
    .map(Some)
}

#[pyfunction]
pub(super) fn rehearsal_probe<'py>(
    web: &Obj<'py>,
    client: &Obj<'py>,
    meta: &Dict<'py>,
    credentials: Three<'py>,
    expected: Three<'py>,
    services: Three<'py>,
) -> PyResult<bool> {
    let py = client.py();
    let (login, password, file_id) = credentials;
    let (origin, cookie, payload) = expected;
    let (clock, sleep, http_error) = services;
    let deadline = clock.call0()?.extract::<f64>()? + 30.;
    loop {
        if !web.call_method0("poll")?.is_none() || clock.call0()?.extract::<f64>()? >= deadline {
            return Ok(false);
        }
        let status = client
            .call_method1("get", ("/health",))
            .and_then(|r| r.call_method0("json"))
            .and_then(|data| data.get_item("status"));
        match status {
            Ok(status) if status.eq("ok")? => break,
            Ok(_) => {}
            Err(e)
                if e.is_instance(py, &http_error)
                    || e.is_instance_of::<PyValueError>(py)
                    || e.is_instance_of::<PyKeyError>(py) =>
            {
                sleep.call1((0.1,))?;
            }
            Err(e) => return Err(e),
        }
    }
    meta.set_item("stage", "login")?;
    let headers = obj!(py,"Origin"=>origin);
    let form = obj!(py,"login"=>login,"password"=>password);
    let reply = client.call_method(
        "post",
        ("/login",),
        Some(&obj!(py,"data"=>form,"headers"=>headers)),
    )?;
    if !reply.getattr("status_code")?.eq(303)? || !reply.getattr("cookies")?.contains(cookie)? {
        return Ok(false);
    }
    meta.set_item("stage", "file")?;
    let file = client.call_method1("get", (format!("/api/media/{file_id}"),))?;
    Ok(file.getattr("status_code")?.eq(200)? && file.getattr("content")?.eq(payload)?)
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(operator_command, m)?)?;
    m.add_function(wrap_pyfunction!(rehearsal_prepare, m)?)?;
    m.add_function(wrap_pyfunction!(rehearsal_probe, m)?)?;
    Ok(())
}
