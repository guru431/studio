//! Публикация дневного снимка под внешней блокировкой. Сначала проверенная копия, затем ротация.
use crate::database_handles::database_snapshot;
use crate::snapshot_index::snapshot_parts;
use crate::snapshot_verification::snapshot_record;
use crate::sqlite::Obj;
use pyo3::exceptions::PyOSError;
use pyo3::prelude::*;
use pyo3::types::PyDict;
type Operations<'py> = (Obj<'py>, Obj<'py>, Obj<'py>);

#[pyfunction]
fn snapshot_folder<'py>(cfg: &Obj<'py>, mount: bool, run: &Obj<'py>) -> PyResult<Obj<'py>> {
    let dir = cfg
        .getattr("media_dir")?
        .call_method1("joinpath", ("backup",))?;
    if mount {
        let py = cfg.py();
        let name = dir.str()?;
        let args = vec![
            "findmnt",
            "-n",
            "-o",
            "FSTYPE",
            "--mountpoint",
            name.extract()?,
        ];
        let result = run.call((args,), Some(&obj!(py,"capture_output"=>true,"text"=>true)))?;
        if result.getattr("returncode")?.is_truthy()?
            || !result
                .getattr("stdout")?
                .call_method0("strip")?
                .eq("cifs")?
        {
            return Err(PyOSError::new_err("backup CIFS mount unavailable"));
        }
    }
    Ok(dir)
}

fn copy_to<'py>(
    sqlite: &Bound<'py, PyModule>,
    source: &Obj<'py>,
    local: &Obj<'py>,
) -> PyResult<()> {
    let src = sqlite.call_method1("connect", (source,))?;
    let result = (|| -> PyResult<()> {
        let dst = sqlite.call_method1("connect", (local,))?;
        let copied = database_snapshot(&src, &dst, None);
        dst.call_method0("close")?;
        copied
    })();
    src.call_method0("close")?;
    result
}

#[pyfunction]
pub(super) fn snapshot_daily<'py>(
    cfg: &Obj<'py>,
    name: &str,
    operations: Operations<'py>,
    out: &Obj<'py>,
    err: &Obj<'py>,
) -> PyResult<u8> {
    let py = cfg.py();
    let sqlite = py.import("sqlite3")?;
    let (folder, publish, rotate) = operations;
    let db = cfg.getattr("db_path")?;
    let local = db.call_method1("with_name", (format!(".{name}.part"),))?;
    let none = py.None().into_bound(py);
    let prepared = (|| -> PyResult<_> {
        let dir = folder.call1((cfg,))?;
        snapshot_parts(&db.getattr("parent")?, true, &none)?;
        copy_to(&sqlite, &db, &local)?;
        let target = dir.call_method1("joinpath", (name,))?;
        publish.call1((&local, &target))?;
        Ok((dir, target))
    })();
    let report = |text: &str, e: &PyErr| -> PyResult<()> {
        err.call_method1("write", (format!("{text} ({})\n", e.get_type(py).name()?),))?;
        Ok(())
    };
    let result = match prepared {
        Err(e)
            if e.is_instance_of::<PyOSError>(py)
                || e.is_instance(py, &sqlite.getattr("Error")?) =>
        {
            report("копия базы не сделана", &e).map(|_| None)
        }
        other => other.map(Some),
    };
    let cleanup = local.call_method("unlink", (), Some(&obj!(py,"missing_ok"=>true)));
    if let Err(e) = cleanup {
        if !e.is_instance_of::<PyOSError>(py) {
            return Err(e);
        }
        report("локальный снимок не убран", &e)?;
    }
    let Some((dir, target)) = result? else {
        return Ok(1);
    };
    out.call_method1("write", (format!("копия базы: {name}\n"),))?;
    let done = rotate
        .call1((&dir, target))
        .and_then(|_| snapshot_parts(&dir, false, &none));
    match done {
        Err(e) if e.is_instance_of::<PyOSError>(py) => {
            report("старые копии не убраны", &e)?;
            Ok(1)
        }
        other => other.map(|_| 0),
    }
}

#[pyfunction]
pub(super) fn snapshot_record_copy<'py>(
    cfg: &Obj<'py>,
    key: &Obj<'py>,
    ok: bool,
    now: &Obj<'py>,
    err: &Obj<'py>,
) -> PyResult<()> {
    let py = cfg.py();
    let sqlite = py.import("sqlite3")?;
    let save = (|| -> PyResult<()> {
        let conn = sqlite.call_method(
            "connect",
            (cfg.getattr("db_path")?,),
            Some(&obj!(py,"isolation_level"=>py.None())),
        )?;
        let result = (|| -> PyResult<()> {
            let record = obj!(py,"ok"=>ok,"at"=>now.call0()?,"notified"=>ok);
            snapshot_record(&conn, key, record.as_any())
        })();
        conn.call_method0("close")?;
        result
    })();
    match save {
        Err(e) if e.is_instance(py, &sqlite.getattr("Error")?) => {
            err.call_method1(
                "write",
                (format!(
                    "итог копирования не записан в базу ({})\n",
                    e.get_type(py).name()?
                ),),
            )?;
            Ok(())
        }
        other => other,
    }
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(snapshot_folder, m)?)?;
    m.add_function(wrap_pyfunction!(snapshot_daily, m)?)?;
    m.add_function(wrap_pyfunction!(snapshot_record_copy, m)?)?;
    Ok(())
}
