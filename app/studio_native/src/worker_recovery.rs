//! Восстановление прерванных заданий, остановка владельца и публикация результатов.
use crate::media_retry::worker_cleanup;
use pyo3::exceptions::PyFileNotFoundError;
use pyo3::prelude::*;
use pyo3::types::PyDict;

type Value<'py> = Bound<'py, PyAny>;
type Dict<'py> = Bound<'py, PyDict>;

fn child<'py>(path: &Value<'py>, name: &str) -> PyResult<Value<'py>> {
    path.call_method1("joinpath", (name,))
}

fn exists(path: &Value<'_>, name: &str) -> PyResult<bool> {
    child(path, name)?.call_method0("exists")?.is_truthy()
}

fn modified(path: &Value<'_>) -> PyResult<f64> {
    path.call_method0("stat")?.getattr("st_mtime")?.extract()
}

#[pyfunction]
pub(super) fn worker_expired<'py>(
    folders: &Value<'py>,
    now: f64,
    lifetime: f64,
) -> PyResult<Vec<Value<'py>>> {
    let mut result = Vec::new();
    for folder in folders.try_iter()? {
        let folder = folder?;
        match modified(&folder) {
            Ok(stamp) if now - stamp > lifetime => result.push(folder),
            Ok(_) => (),
            Err(e) if e.is_instance_of::<PyFileNotFoundError>(folders.py()) => (),
            Err(e) => return Err(e),
        }
    }
    Ok(result)
}

#[pyfunction]
fn worker_recover(
    folders: &Value<'_>,
    startup: bool,
    now: f64,
    spool: &Value<'_>,
    publish: &Value<'_>,
    restart: &Value<'_>,
    cancel: &Value<'_>,
) -> PyResult<()> {
    restore_jobs(
        folders,
        startup,
        now,
        spool,
        |path, job, status, snapshots| publish.call1((path, job, status, snapshots))?.is_truthy(),
        restart,
        |path| cancel.call1((path,)).map(drop),
    )
}

pub(super) fn restore_jobs<'py>(
    folders: &Value<'py>,
    startup: bool,
    now: f64,
    spool: &Value<'py>,
    publish: impl Fn(&Value<'py>, &Value<'py>, &Value<'py>, &Value<'py>) -> PyResult<bool>,
    restart: &Value<'py>,
    cancel: impl Fn(&Value<'py>) -> PyResult<()>,
) -> PyResult<()> {
    let py = folders.py();
    let snapshots = PyDict::new(py);
    let status_of = spool.getattr("status")?;
    let ttl = spool.getattr("TTL")?.extract()?;
    let mut pending = Vec::new();
    for path in folders.try_iter()? {
        let path = path?;
        let published: f64 = if startup {
            status_of
                .call1((&path,))?
                .call_method1("get", ("published", 0))?
                .extract()?
        } else {
            0.0
        };
        pending.push((published, path));
    }
    if startup {
        // Унаследованные файлы ссылаются на результаты предыдущих публикаций.
        pending.sort_by(|a, b| a.0.total_cmp(&b.0));
    }
    for (_, path) in pending {
        let status = status_of.call1((&path,))?;
        let file = child(&path, "status.json")?;
        let data = if file.call_method0("exists")?.is_truthy()? {
            &file
        } else {
            &path
        };
        let stamp = match modified(data) {
            Ok(value) => value,
            Err(e) if e.is_instance_of::<PyFileNotFoundError>(py) => continue,
            Err(e) => return Err(e),
        };
        let state = status.call_method1("get", ("state",))?;
        if state.eq("done")?
            && child(&path, "output")?
                .call_method0("is_dir")?
                .is_truthy()?
            && !exists(&path, "purge")?
        {
            let job = spool.call_method1("read", (child(&path, "job.json")?, PyDict::new(py)))?;
            let edit = job.call_method1("get", ("edit",))?;
            let dry_run =
                edit.is_truthy()? && edit.call_method1("get", ("dry_run",))?.is_truthy()?;
            if !dry_run
                && job.contains("owner")?
                && !publish(&path, &job, &status, snapshots.as_any())?
            {
                // На время сбоя импорта не удаляем старый результат даже при истёкшем TTL.
                continue;
            }
        }
        let action = worker_cleanup(
            &state,
            startup,
            now - stamp,
            ttl,
            exists(&path, "purge")?,
            exists(&path, "cancel")?,
        );
        match action {
            Some("purge") => {
                spool.call_method1("remove_job", (&path,))?;
            }
            Some("restart") => {
                let work = spool.call_method1("work", (&path,))?;
                restart.call((&path, work), Some(&obj!(py, "restart" => true)))?;
                spool.call_method1(
                    "write",
                    (file, obj!(py, "state" => "failed", "reason" => "restart")),
                )?;
            }
            Some("cancel") => {
                cancel(&path)?;
                if !state.eq("cancelled")? {
                    spool.call_method1("write", (file, obj!(py, "state" => "cancelled")))?;
                }
            }
            _ => (),
        }
    }
    Ok(())
}

#[pyfunction]
pub(super) fn worker_stop_jobs(
    folders: &Value<'_>,
    uid: &Value<'_>,
    purge: bool,
    spool: &Value<'_>,
    broker: &Value<'_>,
) -> PyResult<()> {
    let py = folders.py();
    let stop = |folder: &Value<'_>| -> PyResult<()> {
        let job = spool.call_method1("read", (child(folder, "job.json")?, PyDict::new(py)))?;
        if !job.call_method1("get", ("owner",))?.eq(uid)? {
            return Ok(());
        }
        if !purge {
            let state = spool
                .call_method1("status", (folder,))?
                .call_method1("get", ("state",))?;
            if !spool.getattr("ACTIVE")?.contains(state)? {
                return Ok(());
            }
        }
        child(folder, "cancel")?.call_method0("touch")?;
        if !broker.is_none() {
            broker.call_method1("cancel", (folder.getattr("name")?,))?;
        }
        if purge {
            child(folder, "purge")?.call_method0("touch")?;
        }
        Ok(())
    };
    for folder in folders.try_iter()? {
        if let Err(e) = stop(&folder?) {
            if !e.is_instance_of::<PyFileNotFoundError>(py) {
                return Err(e);
            }
        }
    }
    Ok(())
}

#[pyfunction]
fn library_stage<'py>(
    names: &Value<'py>,
    output: &Value<'py>,
    temp: &Value<'py>,
    legacy: bool,
    copy: &Value<'py>,
) -> PyResult<Dict<'py>> {
    stage_entries(names, output, temp, legacy, |source, target| {
        copy.call1((source, target)).map(|_| ())
    })
}

pub(super) fn stage_entries<'py>(
    names: &Value<'py>,
    output: &Value<'py>,
    temp: &Value<'py>,
    legacy: bool,
    copy: impl Fn(&Value<'py>, &Value<'py>) -> PyResult<()>,
) -> PyResult<Dict<'py>> {
    let prepared = PyDict::new(names.py());
    for (index, item) in names.try_iter()?.enumerate() {
        let source = output.call_method1("joinpath", (item?,))?;
        if !source.call_method0("is_file")?.is_truthy()?
            || source.call_method0("is_symlink")?.is_truthy()?
            || !source
                .call_method0("resolve")?
                .call_method1("is_relative_to", (output.call_method0("resolve")?,))?
                .is_truthy()?
        {
            if legacy {
                continue;
            }
            return Err(PyFileNotFoundError::new_err(()));
        }
        let target = child(temp, &index.to_string())?;
        copy(&source, &target)?;
        prepared.set_item(index, (target, modified(&source)?))?;
    }
    Ok(prepared)
}

#[pyfunction]
pub(super) fn library_measure<'py>(prepared: &Dict<'py>) -> PyResult<Dict<'py>> {
    let result = PyDict::new(prepared.py());
    for (key, entry) in prepared {
        let (source, stamp): (Value, Value) = entry.extract()?;
        let bytes = source.call_method0("stat")?.getattr("st_size")?;
        result.set_item(key, (bytes, stamp))?;
    }
    Ok(result)
}

#[pyfunction]
pub(super) fn worker_archive_files<'py>(
    path: &Value<'py>,
    contents: &Dict<'py>,
) -> PyResult<Dict<'py>> {
    let py = path.py();
    let archives = PyDict::new(py);
    let kwargs = obj!(py, "encoding" => "utf-8");
    for (index, records) in contents {
        let name = format!("archive-{}.txt", index.extract::<usize>()?);
        let file = path.call_method1("joinpath", ("run", name))?;
        file.call_method("write_text", (records,), Some(&kwargs))?;
        archives.set_item(index, file.str()?)?;
    }
    Ok(archives)
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(worker_expired, m)?)?;
    m.add_function(wrap_pyfunction!(worker_recover, m)?)?;
    m.add_function(wrap_pyfunction!(worker_stop_jobs, m)?)?;
    m.add_function(wrap_pyfunction!(library_stage, m)?)?;
    m.add_function(wrap_pyfunction!(library_measure, m)?)?;
    m.add_function(wrap_pyfunction!(worker_archive_files, m)?)?;
    Ok(())
}
