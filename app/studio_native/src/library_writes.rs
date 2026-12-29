//! Блокировка медиатеки, восстановление незавершённых публикаций и фиксация индекса.
use crate::{
    library_publication::{library_after_write, library_clear, library_start_write},
    media_persistence::{
        library_change_entries, library_finish_publication, library_prepare_publication,
    },
    sqlite::Obj,
    worker_files::{library_link, library_publish_batch},
    worker_recovery::stage_entries,
};
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PySet, PyTuple};

type Index<'py> = Bound<'py, PyDict>;

fn scope<'py, T>(manager: &Obj<'py>, run: impl FnOnce(Obj<'py>) -> PyResult<T>) -> PyResult<T> {
    let py = manager.py();
    let result = run(manager.call_method0("__enter__")?);
    match &result {
        Ok(_) => manager.call_method1("__exit__", (py.None(), py.None(), py.None()))?,
        Err(e) => {
            manager.call_method1("__exit__", (e.get_type(py), e.value(py), e.traceback(py)))?
        }
    };
    result
}

#[pyclass]
struct RemoveFile {
    root: Py<PyAny>,
    uid: Py<PyAny>,
    locate: Py<PyAny>,
}

#[pymethods]
impl RemoveFile {
    fn __call__(&self, key: &Obj<'_>) -> PyResult<()> {
        let py = key.py();
        let file = self
            .locate
            .bind(py)
            .call1((self.root.bind(py), self.uid.bind(py), key))?;
        file.call_method("unlink", (), Some(&obj!(py,"missing_ok"=>true)))?;
        Ok(())
    }
}

fn with_index<'py, T>(
    app: &Obj<'py>,
    root: &Obj<'py>,
    uid: &Obj<'py>,
    update: impl FnOnce(&Obj<'py>, &Index<'py>) -> PyResult<T>,
) -> PyResult<T> {
    let py = root.py();
    let folder = app.call_method1("directory", (root, uid))?;
    folder.call_method(
        "mkdir",
        (),
        Some(&obj!(py,"mode"=>0o700,"parents"=>true,"exist_ok"=>true)),
    )?;
    let local = scope(&app.getattr("LOCK")?, |_| {
        let guard = app.getattr("threading")?.call_method0("Lock")?;
        app.getattr("WRITERS")?
            .call_method1("setdefault", (uid, guard))
    })?;
    scope(&local, |_| {
        // Сервер и медиаворкер в Docker используют разные процессы.
        let lock = folder
            .call_method1("joinpath", (".lock",))?
            .call_method1("open", ("a",))?;
        scope(&lock, |handle| {
            if py.import("os")?.getattr("name")?.eq("posix")? {
                let fcntl = py.import("fcntl")?;
                fcntl.call_method1("flock", (handle, fcntl.getattr("LOCK_EX")?))?;
            }
            let spool = app.getattr("spool")?;
            let entries = app
                .call_method1("read", (root, uid))?
                .cast_into::<PyDict>()?;
            let remove = Py::new(
                py,
                RemoveFile {
                    root: root.clone().unbind(),
                    uid: uid.clone().unbind(),
                    locate: app.getattr("file_path")?.unbind(),
                },
            )?;
            let intent = folder.call_method1("joinpath", (".publishing.json",))?;
            let previous =
                library_start_write(&entries, &intent, &spool.getattr("read")?, remove.bind(py))?;
            // При отказе записи индекса удаляем только новые файлы. Старые
            // можно убирать лишь после успешной атомарной замены index.json.
            let result = update(&folder, &entries).and_then(|value| {
                let index = folder.call_method1("joinpath", ("index.json",))?;
                spool.call_method1("write", (index, &entries))?;
                Ok(value)
            });
            library_after_write(
                &entries,
                &previous,
                &intent,
                remove.bind(py),
                result.is_err(),
            )?;
            result
        })
    })
}

#[pyfunction]
fn library_publish_job(
    path: &Obj<'_>,
    job: &Index<'_>,
    names: &Bound<'_, PyList>,
    snapshots: &Obj<'_>,
    downloads: &Obj<'_>,
) -> PyResult<bool> {
    let py = path.py();
    let app = py.import("media_library")?;
    let spool = app.getattr("spool")?;
    let (uid, legacy, changes, destination, history, created, output, folder) =
        library_prepare_publication(path, job, snapshots, &spool, &app.getattr("directory")?)?;
    let history = history.unwrap_or_else(|| py.None().into_bound(py));
    let os = py.import("os")?;
    let shutil = py.import("shutil")?;
    let errno = py.import("errno")?;
    let reserve = spool.getattr("DISK_FLOOR")?.extract()?;
    let fallback = PyTuple::new(
        py,
        [
            errno.getattr("EXDEV")?,
            errno.getattr("EOPNOTSUPP")?,
            errno.getattr("EPERM")?,
        ],
    )?;
    let io = (
        os.getattr("link")?,
        shutil.getattr("disk_usage")?,
        shutil.getattr("copyfile")?,
    );
    let no_space = errno.getattr("ENOSPC")?.extract()?;
    let temporary = py.import("tempfile")?.call_method(
        "TemporaryDirectory",
        (),
        Some(&obj!(py,"dir"=>&folder,"prefix"=>".publish-")),
    )?;
    let (status, ids) = scope(&temporary, |raw| {
        let temp = py.import("pathlib")?.call_method1("Path", (raw,))?;
        let prepared = stage_entries(names, &output, &temp, legacy, |source, target| {
            library_link(
                source,
                target,
                &folder,
                reserve,
                io.clone(),
                &fallback,
                no_space,
            )
        })?;
        with_index(&app, &path.getattr("parent")?, &uid, |index, entries| {
            let intent = index.call_method1("joinpath", (".publishing.json",))?;
            library_publish_batch(
                (path.clone(), folder.clone(), intent),
                entries,
                names,
                &prepared,
                &destination,
                (
                    changes.cast_into::<PyList>()?,
                    snapshots.clone(),
                    history.clone(),
                ),
                &created,
                downloads,
                (
                    spool.getattr("read")?,
                    spool.getattr("write")?,
                    os.getattr("replace")?,
                ),
                (
                    app.getattr("create")?,
                    app.getattr("Full")?,
                    app.getattr("Conflict")?,
                ),
                spool.getattr("LIBRARY_MAX")?.extract()?,
            )
        })
    })?;
    if let Some(already) = status {
        return Ok(already);
    }
    let ids =
        ids.ok_or_else(|| pyo3::exceptions::PyValueError::new_err("missing publication ids"))?;
    library_finish_publication(
        snapshots,
        &history,
        names,
        &ids,
        &output,
        &shutil.getattr("rmtree")?,
    )
}

#[pyfunction]
fn library_update<'py>(
    root: &Obj<'py>,
    uid: &Obj<'py>,
    action: &str,
    ids: &Obj<'py>,
    parent: &Obj<'py>,
    name: &str,
) -> PyResult<Option<Obj<'py>>> {
    let app = root.py().import("media_library")?;
    with_index(&app, root, uid, |_, entries| {
        let actions = (
            root.py().import("time")?.getattr("time")?,
            app.getattr("create")?,
            app.getattr("Conflict")?,
        );
        library_change_entries(entries, action, ids, parent, name, actions)
    })
}

#[pyfunction]
fn library_erase(root: &Obj<'_>, uid: &Obj<'_>) -> PyResult<()> {
    let py = root.py();
    let app = py.import("media_library")?;
    let folder = app.call_method1("directory", (root, uid))?;
    if !folder.call_method0("is_dir")?.is_truthy()? {
        return Ok(());
    }
    with_index(&app, root, uid, |_, entries| {
        let storage = app.getattr("spool")?.call_method1("storage", (root,))?;
        let data = app.call_method1("directory", (storage, uid))?;
        let folders = PySet::new(py, [folder, data])?;
        library_clear(entries, &folders)
    })
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(library_publish_job, m)?)?;
    m.add_function(wrap_pyfunction!(library_update, m)?)?;
    m.add_function(wrap_pyfunction!(library_erase, m)?)?;
    Ok(())
}
