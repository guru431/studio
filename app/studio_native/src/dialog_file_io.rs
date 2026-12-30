//! Синхронное чтение файлов чата в пуле сервера. Проверки доступа выполняет владелец запроса.
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::PyBytes;
use std::fs::{self, File};
use std::io::{self, Read};
use std::path::PathBuf;

fn read_at_most(path: PathBuf, limit: u64) -> io::Result<Vec<u8>> {
    let mut raw = Vec::new();
    File::open(path)?.take(limit).read_to_end(&mut raw)?;
    Ok(raw)
}

#[pyfunction]
pub(super) fn dialog_file_read(
    py: Python<'_>,
    path: PathBuf,
    limit: Option<u64>,
) -> PyResult<Bound<'_, PyBytes>> {
    let raw = py.detach(move || match limit {
        Some(size) => read_at_most(path, size),
        None => fs::read(path),
    })?;
    Ok(PyBytes::new(py, &raw))
}

#[pyfunction]
pub(super) fn dialog_archive_check(py: Python<'_>, paths: Vec<PathBuf>) -> PyResult<()> {
    py.detach(move || -> io::Result<()> {
        for path in paths {
            if !path.is_file() {
                return Err(io::ErrorKind::NotFound.into());
            }
            let _ = File::open(path)?.read(&mut [0u8; 1])?;
        }
        Ok(())
    })?;
    Ok(())
}

#[pyfunction]
pub(super) fn dialog_pdf_result(
    py: Python<'_>,
    path: PathBuf,
    code: i64,
    maximum: u64,
) -> PyResult<Bound<'_, PyBytes>> {
    let raw = py
        .detach(move || -> io::Result<Option<Vec<u8>>> {
            if code != 0
                || !path.is_file()
                || !(1024..=maximum).contains(&fs::metadata(&path)?.len())
            {
                return Ok(None);
            }
            // The converter runs in another process. Check the actual length as well
            // and never allocate an arbitrarily large file if it changed after stat.
            let raw = read_at_most(path, maximum.saturating_add(1))?;
            Ok(
                ((1024..=maximum).contains(&(raw.len() as u64)) && raw.starts_with(b"%PDF-"))
                    .then_some(raw),
            )
        })?
        .ok_or_else(|| PyValueError::new_err("pdf"))?;
    Ok(PyBytes::new(py, &raw))
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(dialog_file_read, m)?)?;
    m.add_function(wrap_pyfunction!(dialog_archive_check, m)?)?;
    m.add_function(wrap_pyfunction!(dialog_pdf_result, m)?)?;
    Ok(())
}
