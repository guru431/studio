//! Чтение версий, подготовка исходника PDF, ожидание конвертера и сверка публикаций.
use crate::share_views::share_comparison;
use crate::sqlite::Obj;
use pyo3::IntoPyObjectExt;
use pyo3::exceptions::{PyFileNotFoundError, PyOSError};
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyInt, PyString};
use sha2::{Digest, Sha256};
use std::fs::{File, OpenOptions};
use std::io::{Read, Write};
use std::path::PathBuf;

#[pyfunction]
pub(super) fn dialog_diff_read(
    py: Python<'_>,
    paths: Vec<PathBuf>,
    limit: u64,
) -> Option<Vec<Option<String>>> {
    py.detach(move || {
        paths
            .into_iter()
            .map(|path| {
                let mut data = Vec::new();
                File::open(path)
                    .ok()?
                    .take(limit.saturating_add(1))
                    .read_to_end(&mut data)
                    .ok()?;
                if data.len() as u64 > limit {
                    return Some(None);
                }
                let text = data.strip_prefix(b"\xef\xbb\xbf").unwrap_or(&data);
                Some(Some(std::str::from_utf8(text).ok()?.to_owned()))
            })
            .collect()
    })
}

#[pyfunction]
pub(super) fn dialog_pdf_source(py: Python<'_>, path: PathBuf, document: &str) -> PyResult<()> {
    py.detach(move || {
        let mut options = OpenOptions::new();
        options.create_new(true).write(true);
        #[cfg(unix)]
        {
            use std::os::unix::fs::OpenOptionsExt;
            options.mode(0o600);
        }
        #[cfg(windows)]
        let document = document.replace('\n', "\r\n");
        options.open(path)?.write_all(document.as_bytes())
    })?;
    Ok(())
}

#[pyfunction]
pub(super) fn dialog_pdf_wait(
    process: &Obj<'_>,
    timeout: f64,
    cancel: &Obj<'_>,
    monotonic: &Obj<'_>,
) -> PyResult<bool> {
    let py = process.py();
    let expired = py.import("subprocess")?.getattr("TimeoutExpired")?;
    let now = || monotonic.call0()?.extract::<f64>();
    let deadline = now()? + timeout;
    while process.call_method0("poll")?.is_none() {
        let left = deadline - now()?;
        if left <= 0.0 || !cancel.is_none() && cancel.call_method0("is_set")?.is_truthy()? {
            return Ok(false);
        }
        if let Err(e) = process.call_method("wait", (), Some(&obj!(py,"timeout"=>left.min(0.25)))) {
            if !e.matches(py, &expired)? {
                return Err(e);
            }
        }
    }
    Ok(true)
}

#[pyfunction]
pub(super) fn dialog_pdf_cleanup(
    root: &Obj<'_>,
    pauses: &Obj<'_>,
    remove: &Obj<'_>,
    sleep: &Obj<'_>,
) -> PyResult<()> {
    let py = root.py();
    for pause in pauses.try_iter()? {
        match remove.call1((root,)) {
            Ok(_) => return Ok(()),
            Err(e) if e.is_instance_of::<PyFileNotFoundError>(py) => return Ok(()),
            Err(e) if e.is_instance_of::<PyOSError>(py) => {
                sleep.call1((pause?,))?;
            }
            Err(e) => return Err(e),
        }
    }
    remove.call((root,), Some(&obj!(py,"ignore_errors"=>true)))?;
    Ok(())
}

#[pyfunction]
pub(super) fn dialog_share_update<'py>(
    current: &Obj<'py>,
    expected: &Obj<'py>,
    refresh: bool,
    body: &Obj<'py>,
    data: (Obj<'py>, Obj<'py>, bool),
    handlers: (Obj<'py>, Obj<'py>, Obj<'py>, Obj<'py>),
) -> PyResult<Obj<'py>> {
    let py = current.py();
    let (snapshot, raw, transcript) = data;
    let (decrypt, published, encode, invalid) = handlers;
    let id = |row: &Obj<'py>| {
        if row.is_truthy()? {
            row.get_item("id")
        } else {
            Ok(py.None().into_bound(py))
        }
    };
    let current_id = id(current)?;
    if !current_id.eq(id(expected)?)? {
        return "changed".into_bound_py_any(py);
    }
    if !refresh {
        return Ok(py.None().into_bound(py));
    }
    if current.is_none() {
        return "gone".into_bound_py_any(py);
    }
    let previous = (|| -> PyResult<Option<Obj<'py>>> {
        decrypt.call1((current.get_item("token_enc")?,))?;
        if !body.getattr("preview")?.is_truthy()?
            && !body.getattr("expected_snapshot")?.is_truthy()?
        {
            return Ok(None);
        }
        Ok(Some(published.call1((current,))?))
    })();
    let previous = match previous {
        Ok(Some(value)) => value,
        Ok(None) => return Ok(py.None().into_bound(py)),
        Err(e) if e.matches(py, &invalid)? => return "invalid".into_bound_py_any(py),
        Err(e) => return Err(e),
    };
    let encoded = encode.call1((&previous,))?;
    let hash = Sha256::new()
        .chain_update(current_id.extract::<&str>()?)
        .chain_update(encoded.extract::<&str>()?)
        .chain_update(raw.extract::<&str>()?);
    let version = format!("{:x}", hash.finalize()).into_bound_py_any(py)?;
    if body.getattr("preview")?.is_truthy()? {
        return Ok(share_comparison(&previous, &snapshot, &version, transcript)?.into_any());
    }
    if !version.eq(body.getattr("expected_snapshot")?)? {
        return "changed".into_bound_py_any(py);
    }
    Ok(py.None().into_bound(py))
}

#[pyfunction]
pub(super) fn dialog_archive_source<'py>(
    uid: &Obj<'py>,
    sid: &Obj<'py>,
    stamp: &Obj<'py>,
    aid: &Obj<'py>,
    mime: &Obj<'py>,
    rules: (Obj<'py>, Obj<'py>),
    handlers: (Obj<'py>, Obj<'py>, Obj<'py>),
) -> PyResult<Option<(Obj<'py>, Obj<'py>)>> {
    let (ids, types) = rules;
    let (row, fingerprint, denied) = handlers;
    if !sid.is_exact_instance_of::<PyInt>()
        || !aid.is_instance_of::<PyString>()
        || ids.call_method1("fullmatch", (aid,))?.is_none()
    {
        return Ok(None);
    }
    let server = match row.call1((uid, sid)) {
        Ok(server) => server,
        Err(e) if e.matches(uid.py(), &denied)? => return Ok(None),
        Err(e) => return Err(e),
    };
    if !server.get_item("enabled")?.is_truthy()?
        || !fingerprint
            .call1((server.get_item("secret_enc")?,))?
            .eq(stamp)?
    {
        return Ok(None);
    }
    let mime = if types.contains(mime)? {
        mime.clone()
    } else {
        "application/octet-stream".into_bound_py_any(uid.py())?
    };
    Ok(Some((server, mime)))
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(dialog_diff_read, m)?)?;
    m.add_function(wrap_pyfunction!(dialog_pdf_source, m)?)?;
    m.add_function(wrap_pyfunction!(dialog_pdf_wait, m)?)?;
    m.add_function(wrap_pyfunction!(dialog_pdf_cleanup, m)?)?;
    m.add_function(wrap_pyfunction!(dialog_share_update, m)?)?;
    m.add_function(wrap_pyfunction!(dialog_archive_source, m)?)?;

    Ok(())
}
