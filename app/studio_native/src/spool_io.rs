//! Открытие файлов медиаворкера без перехода по ссылкам, запись индекса и результатов.
use crate::agent_json::{json_bytes, json_decode};
use pyo3::exceptions::{PyFileNotFoundError, PyOSError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyTuple};
use std::fs::{self, OpenOptions};
use std::io::{self, Write};
use std::path::{Path, PathBuf};

type V<'py> = Bound<'py, PyAny>;

fn configured_dir<'py>(py: Python<'py>, key: &str, fallback: V<'py>) -> PyResult<V<'py>> {
    let app = py.import("media_spool")?;
    let path = app
        .getattr("os")?
        .getattr("environ")?
        .call_method1("get", (key,))?;
    if path.is_truthy()? {
        app.call_method1("Path", (path,))
    } else {
        Ok(fallback)
    }
}

#[pyfunction]
fn spool_control_root(py: Python<'_>) -> PyResult<V<'_>> {
    configured_dir(py, "STUDIO_MEDIA_WORKBENCH", py.None().into_bound(py))
}

#[pyfunction]
fn spool_data_root(control: V<'_>) -> PyResult<V<'_>> {
    configured_dir(control.py(), "STUDIO_MEDIA_DATA", control)
}

#[pyfunction]
fn spool_relative<'py>(name: &V<'py>) -> PyResult<V<'py>> {
    let checked = crate::media_inventory::media_result_name(name)?;
    name.py()
        .import("media_spool")?
        .call_method1("Path", (checked,))
}

// Веб и воркер могут работать в разных процессах. Временный файл создаётся
// в той же папке с эксклюзивным доступом, содержимое видимо лишь после rename.
fn publish(path: &Path, nonce: &str, bytes: &[u8]) -> io::Result<()> {
    let tmp = path.with_file_name(format!(".tmp-{nonce}"));
    let mut options = OpenOptions::new();
    options.write(true).create_new(true);
    #[cfg(unix)]
    {
        use std::os::unix::fs::OpenOptionsExt;
        options.mode(0o600);
    }
    let mut file = options.open(&tmp)?;
    let result = file.write_all(bytes);
    drop(file);
    let result = result.and_then(|_| fs::rename(&tmp, path));
    if result.is_err() {
        let _ = fs::remove_file(tmp);
    }
    result
}

#[pyfunction]
fn spool_write(path: PathBuf, value: &V<'_>, nonce: &str) -> PyResult<()> {
    if path.file_name().is_none()
        || nonce.is_empty()
        || !nonce.bytes().all(|b| b.is_ascii_alphanumeric())
    {
        return Err(PyValueError::new_err("invalid name"));
    }
    let data = json_bytes(value, true, false, None, true)?;
    let bytes = data.as_bytes();
    Ok(value.py().detach(|| publish(&path, nonce, bytes))?)
}

// Для POSIX открываем каждый каталог относительно предыдущего fd. Держим тот же
// дескриптор файла до конца чтения, включая проверку типа через fstat.
fn descriptor(os: &V<'_>, path: &V<'_>) -> PyResult<i32> {
    let py = path.py();
    let flag = |name: &str| os.getattr(name)?.extract::<i32>();
    if os.getattr("name")?.eq("posix")? {
        let read = flag("O_RDONLY")? | flag("O_NOFOLLOW")?;
        let directory = read | flag("O_DIRECTORY")?;
        let mut parent = os
            .call_method1("open", (path.getattr("anchor")?, directory))?
            .extract::<i32>()?;
        let result = (|| -> PyResult<i32> {
            let parts = path.getattr("parts")?;
            let parts = parts.cast::<PyTuple>()?;
            for component in parts.iter().skip(1).take(parts.len().saturating_sub(2)) {
                let child = os
                    .call_method(
                        "open",
                        (component, directory),
                        Some(&obj!(py,"dir_fd"=>parent)),
                    )?
                    .extract()?;
                let previous = std::mem::replace(&mut parent, child);
                os.call_method1("close", (previous,))?;
            }
            os.call_method(
                "open",
                (path.getattr("name")?, read | flag("O_NONBLOCK")?),
                Some(&obj!(py,"dir_fd"=>parent)),
            )?
            .extract()
        })();
        os.call_method1("close", (parent,))?;
        result
    } else {
        for node in std::iter::once(Ok(path.clone())).chain(path.getattr("parents")?.try_iter()?) {
            let node = node?;
            if node.call_method0("is_symlink")?.is_truthy()?
                || node.call_method0("is_junction")?.is_truthy()?
            {
                return Err(PyOSError::new_err("invalid file"));
            }
        }
        os.call_method1("open", (path, flag("O_RDONLY")? | flag("O_BINARY")?))?
            .extract()
    }
}

#[pyfunction]
fn spool_open<'py>(path: &V<'py>) -> PyResult<V<'py>> {
    let py = path.py();
    let os = py.import("os")?;
    let fd = descriptor(&os, &path.call_method0("absolute")?)?;
    let regular = (|| -> PyResult<bool> {
        let mode = os.call_method1("fstat", (fd,))?.getattr("st_mode")?;
        py.import("stat")?
            .call_method1("S_ISREG", (mode,))?
            .is_truthy()
    })();
    if !matches!(regular, Ok(true)) {
        os.call_method1("close", (fd,))?;
        regular?;
        return Err(PyOSError::new_err("invalid file"));
    }
    os.call_method1("fdopen", (fd, "rb"))
}

#[pyfunction]
fn spool_read<'py>(path: &V<'py>, default: &V<'py>, opener: &V<'py>) -> PyResult<V<'py>> {
    let result = (|| {
        let file = opener.call1((path,))?;
        let value = file
            .call_method0("read")
            .and_then(|bytes| json_decode(&bytes));
        file.call_method0("close")?;
        value
    })();
    match result {
        Err(err) if err.is_instance_of::<PyFileNotFoundError>(path.py()) => Ok(default.clone()),
        other => other,
    }
}

#[pyfunction]
#[pyo3(signature=(path, default=None))]
fn spool_read_file<'py>(path: &V<'py>, default: Option<V<'py>>) -> PyResult<V<'py>> {
    let py = path.py();
    let value = default.unwrap_or_else(|| py.None().into_bound(py));
    spool_read(
        path,
        &value,
        &py.import("media_spool")?.getattr("open_regular")?,
    )
}

#[pyfunction]
fn spool_write_file(path: PathBuf, value: &V<'_>) -> PyResult<()> {
    let nonce = value
        .py()
        .import("uuid")?
        .call_method0("uuid4")?
        .getattr("hex")?;
    spool_write(path, value, nonce.extract()?)
}

#[pyfunction]
fn spool_job_status<'py>(path: &V<'py>) -> PyResult<V<'py>> {
    let py = path.py();
    let file = path.call_method1("joinpath", ("status.json",))?;
    py.import("media_spool")?
        .call_method1("read", (file, PyDict::new(py)))
}

#[pyfunction]
fn spool_owner_folder<'py>(root: &V<'py>, uid: &V<'py>) -> PyResult<V<'py>> {
    let number = root.py().get_type::<pyo3::types::PyInt>().call1((uid,))?;
    root.call_method1("joinpath", ("library", number.str()?))
}

#[pyfunction]
fn spool_owner_entries<'py>(root: &V<'py>, uid: &V<'py>) -> PyResult<V<'py>> {
    let py = root.py();
    let dir = py
        .import("media_library")?
        .call_method1("directory", (root, uid))?;
    let index = dir.call_method1("joinpath", ("index.json",))?;
    py.import("media_spool")?
        .call_method1("read", (index, PyDict::new(py)))
}

#[pyfunction]
fn spool_log<'py>(path: &V<'py>, opener: &V<'py>, limit: u64) -> PyResult<V<'py>> {
    let py = path.py();
    let read = || -> PyResult<V<'py>> {
        let file = opener.call1((path,))?;
        let result = (|| {
            let size = py
                .import("os")?
                .call_method1("fstat", (file.call_method0("fileno")?,))?
                .getattr("st_size")?
                .extract::<u64>()?;
            file.call_method1("seek", (size.saturating_sub(limit),))?;
            file.call_method1("read", (limit,))
        })();
        file.call_method0("close")?;
        result
    };
    match read() {
        Err(err) if err.is_instance_of::<PyOSError>(py) => {
            Ok(pyo3::types::PyBytes::new(py, b"").into_any())
        }
        other => other,
    }
}

#[pyfunction]
pub(super) fn media_discard(paths: &V<'_>) -> PyResult<()> {
    let py = paths.py();
    let flags = obj!(py,"missing_ok"=>true);
    for path in paths.try_iter()? {
        if let Err(err) = path?.call_method("unlink", (), Some(&flags)) {
            if !err.is_instance_of::<PyOSError>(py) {
                return Err(err);
            }
        }
    }
    Ok(())
}

#[pyfunction]
pub(super) fn media_save_parts(folder: &V<'_>, parts: &V<'_>, replace: &V<'_>) -> PyResult<()> {
    let py = folder.py();
    let write = || -> PyResult<()> {
        folder.call_method(
            "mkdir",
            (),
            Some(&obj!(py,"parents"=>true,"exist_ok"=>true)),
        )?;
        for part in parts.try_iter()? {
            let (tmp, target, body): (V, V, V) = part?.extract()?;
            tmp.call_method1("write_bytes", (body,))?;
            replace.call1((tmp, target))?;
        }
        Ok(())
    };
    if let Err(err) = write() {
        if err.is_instance_of::<PyOSError>(py) {
            for part in parts.try_iter()? {
                let part = part?;
                media_discard(PyTuple::new(py, [part.get_item(0)?, part.get_item(1)?])?.as_any())?;
            }
        }
        return Err(err);
    }
    Ok(())
}

#[pyfunction]
fn media_file_row<'py>(
    db: &V<'py>,
    uid: &V<'py>,
    ident: &V<'py>,
    require: &V<'py>,
    error: &V<'py>,
    gone: &V<'py>,
) -> PyResult<V<'py>> {
    require.call1((uid, ident))?;
    let sql = "SELECT id, rel_path, mime, has_thumb, download_name FROM media WHERE id = ? AND user_id = ?";
    let row = db
        .call_method1("execute", (sql, (ident, uid)))?
        .call_method0("fetchone")?;
    if row.is_none() {
        return Err(PyErr::from_value(error.call1((404, gone))?));
    }
    Ok(row)
}
pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(spool_control_root, m)?)?;
    m.add_function(wrap_pyfunction!(spool_data_root, m)?)?;
    m.add_function(wrap_pyfunction!(spool_relative, m)?)?;
    m.add_function(wrap_pyfunction!(spool_read_file, m)?)?;
    m.add_function(wrap_pyfunction!(spool_write_file, m)?)?;
    m.add_function(wrap_pyfunction!(spool_job_status, m)?)?;
    m.add_function(wrap_pyfunction!(spool_owner_folder, m)?)?;
    m.add_function(wrap_pyfunction!(spool_owner_entries, m)?)?;
    m.add_function(wrap_pyfunction!(spool_write, m)?)?;
    m.add_function(wrap_pyfunction!(spool_open, m)?)?;
    m.add_function(wrap_pyfunction!(spool_read, m)?)?;
    m.add_function(wrap_pyfunction!(spool_log, m)?)?;
    m.add_function(wrap_pyfunction!(media_discard, m)?)?;
    m.add_function(wrap_pyfunction!(media_save_parts, m)?)?;
    m.add_function(wrap_pyfunction!(media_file_row, m)?)?;
    Ok(())
}
