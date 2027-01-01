//! Чтение ограниченных по размеру файлов и проверка пакетов до публикации метаданных.
use crate::binary::base64_text;
use crate::bounded_body::{picture_encoded, picture_history};
use crate::cli::cli_probe;
use crate::digests::hex;
use crate::project_inputs::package_info;
use crate::sqlite::Obj;
use pyo3::exceptions::{PyKeyError, PyOSError, PyRuntimeError, PyTypeError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{PyBytes, PyDict};
use sha2::{Digest, Sha256};
use std::fs::File;
use std::io::{self, Read};
use std::path::PathBuf;

type Dict<'py> = Bound<'py, PyDict>;

fn read_limited(path: PathBuf, limit: u64) -> io::Result<Option<Vec<u8>>> {
    let f = File::open(path)?;
    let size = f.metadata()?.len();
    if size > limit {
        return Ok(None);
    }
    let mut raw = Vec::with_capacity(size.min(64 << 20) as usize);
    f.take(limit.saturating_add(1)).read_to_end(&mut raw)?;
    Ok(((raw.len() as u64) <= limit).then_some(raw))
}

#[pyfunction]
fn history_picture_file<'py>(
    py: Python<'py>,
    file: PathBuf,
    limit: u64,
    error: &Obj<'py>,
) -> PyResult<Bound<'py, PyBytes>> {
    if let Some(data) = py.detach(move || read_limited(file, limit))? {
        return Ok(PyBytes::new(py, &data));
    }
    let message = format!("фото должно быть непустым и не больше {} МиБ", limit >> 20);
    Err(PyErr::from_value(error.call1((message, 413))?))
}

#[pyfunction]
fn history_picture_fit<'py>(
    raw: &Obj<'py>,
    maximum: u64,
    history: u64,
    module: &Obj<'py>,
    transpose: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    let py = raw.py();
    let result = (|| -> PyResult<_> {
        let file = py.import("io")?.call_method1("BytesIO", (raw,))?;
        let image = module.call_method1("open", (file,))?;
        let value = picture_history(&image, maximum, history, transpose);
        image.call_method0("close")?;
        value
    })();
    match result {
        Ok(None) => Ok(raw.clone()),
        Ok(Some(image)) => picture_encoded(&image, "PNG", &obj!(py,"compress_level"=>1)),
        Err(e)
            if e.is_instance_of::<PyOSError>(py)
                || e.is_instance_of::<PyValueError>(py)
                || e.is_instance(py, &module.getattr("DecompressionBombError")?) =>
        {
            Ok(raw.clone())
        }
        Err(e) => Err(e),
    }
}

#[pyfunction]
fn desktop_package_info(py: Python<'_>, path: PathBuf, size: u64) -> PyResult<Dict<'_>> {
    // Хеш и версия должны относиться к одним байтам, даже при одновременной смене ZIP.
    let content = py.detach(move || -> io::Result<_> {
        Ok(read_limited(path, size)?
            .filter(|b| b.len() as u64 == size)
            .map(|data| {
                let digest = hex(Sha256::digest(&data).into());
                (data, digest)
            }))
    })?;
    let (data, digest) = content.ok_or_else(|| PyValueError::new_err("size"))?;
    let file = py
        .import("io")?
        .call_method1("BytesIO", (PyBytes::new(py, &data),))?;
    let archive = py.import("zipfile")?.call_method1("ZipFile", (file,))?;
    let result = package_info(&archive, &digest, size);
    archive.call_method0("close")?;
    result
}

#[pyfunction]
pub(super) fn desktop_package<'py>(
    path: &Obj<'py>,
    limit: u64,
    read: &Obj<'py>,
    bad_zip: &Obj<'py>,
) -> PyResult<Option<Obj<'py>>> {
    let py = path.py();
    let result = (|| -> PyResult<_> {
        let stat = path.call_method0("stat")?;
        let size = stat.getattr("st_size")?.extract::<u64>()?;
        if !(1..=limit).contains(&size) {
            return Ok(None);
        }
        let info = read.call1((path, stat.getattr("st_mtime_ns")?, size))?;
        Ok(Some(info.call_method0("copy")?))
    })();
    match result {
        Err(e)
            if e.is_instance_of::<PyOSError>(py)
                || e.is_instance_of::<PyValueError>(py)
                || e.is_instance_of::<PyKeyError>(py)
                || e.is_instance(py, bad_zip) =>
        {
            Ok(None)
        }
        other => other,
    }
}

#[pyfunction]
pub(super) fn android_package<'py>(
    apk: &Obj<'py>,
    read: &Obj<'py>,
) -> PyResult<Option<(Obj<'py>, Obj<'py>)>> {
    let py = apk.py();
    let result = (|| -> PyResult<_> {
        let path = apk.call_method("resolve", (), Some(&obj!(py,"strict"=>true)))?;
        let stat = path.call_method0("stat")?;
        let json = path
            .call_method1("with_suffix", (".json",))?
            .call_method0("stat")?;
        let manifest = read.call1((
            &path,
            stat.getattr("st_mtime_ns")?,
            json.getattr("st_mtime_ns")?,
            stat.getattr("st_size")?,
        ))?;
        Ok(manifest.is_truthy()?.then_some((path, manifest)))
    })();
    match result {
        Err(e)
            if e.is_instance_of::<PyOSError>(py)
                || e.is_instance_of::<PyValueError>(py)
                || e.is_instance_of::<PyTypeError>(py)
                || e.is_instance_of::<PyRuntimeError>(py) =>
        {
            Ok(None)
        }
        other => other,
    }
}

#[pyfunction]
pub(super) fn cli_probe_body<'py>(kind: Option<&str>, model: &Obj<'py>) -> PyResult<Dict<'py>> {
    let py = model.py();
    let encoded = if kind == Some("vision") {
        let image = py
            .import("PIL.Image")?
            .call_method1("new", ("RGB", (64, 64), "blue"))?;
        let png = picture_encoded(&image, "PNG", &PyDict::new(py))?;
        base64_text(&png)?.into_pyobject(py)?.into_any()
    } else {
        py.None().into_bound(py)
    };
    cli_probe(kind, model, &encoded)
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(history_picture_file, m)?)?;
    m.add_function(wrap_pyfunction!(history_picture_fit, m)?)?;
    m.add_function(wrap_pyfunction!(desktop_package_info, m)?)?;
    m.add_function(wrap_pyfunction!(desktop_package, m)?)?;
    m.add_function(wrap_pyfunction!(android_package, m)?)?;
    m.add_function(wrap_pyfunction!(cli_probe_body, m)?)?;
    Ok(())
}
