//! Ограничения архивов ZIP и потокового TAR. Чтение данных остаётся у обработчика файлов.
use pyo3::exceptions::{PyOverflowError, PyValueError};
use pyo3::prelude::*;
use std::collections::HashSet;

type Value<'py> = Bound<'py, PyAny>;
type Members<'py> = Vec<(String, Value<'py>)>;

#[pyfunction]
pub fn check_package(entries: &Value<'_>, maximum: usize) -> PyResult<()> {
    let invalid = || PyValueError::new_err("слишком большой объём распакованных данных");
    if entries.len()? > 4000 {
        return Err(invalid());
    }
    let mut remaining = maximum;
    let mut names = HashSet::new();
    for entry in entries.try_iter()? {
        let entry = entry?;
        let size = entry
            .getattr("file_size")?
            .extract::<usize>()
            .map_err(|_| invalid())?;
        remaining = remaining.checked_sub(size).ok_or_else(invalid)?;
        if !names.insert(entry.getattr("filename")?.extract::<String>()?) {
            return Err(invalid());
        }
    }
    Ok(())
}

#[pyfunction]
pub fn fb2_entry<'py>(entries: &Value<'py>, maximum: usize) -> PyResult<Value<'py>> {
    let invalid = || PyValueError::new_err("ожидается один файл FB2 до 20 МиБ");
    let mut book = None;
    for entry in entries.try_iter()? {
        let entry = entry?;
        if entry
            .getattr("filename")?
            .extract::<&str>()?
            .to_ascii_lowercase()
            .ends_with(".fb2")
        {
            if book.is_some() || entry.getattr("file_size")?.gt(maximum)? {
                return Err(invalid());
            }
            book = Some(entry);
        }
    }
    book.ok_or_else(invalid)
}

#[pyfunction]
pub fn zip_entries<'py>(members: &Value<'py>, limit: usize) -> PyResult<Members<'py>> {
    let mut entries = Vec::new();
    for entry in members.try_iter()? {
        let entry = entry?;
        if !entry.call_method0("is_dir")?.is_truthy()? {
            if entries.len() >= limit {
                return Err(PyValueError::new_err("архив превышает лимит"));
            }
            let path = entry
                .getattr("filename")?
                .extract::<&str>()?
                .replace('\\', "/");
            entries.push((path, entry));
        }
    }
    Ok(entries)
}

#[pyfunction]
pub fn tar_contents<'py>(
    archive: &Value<'py>,
    limit: usize,
    maximum: usize,
    read: &Value<'py>,
) -> PyResult<Members<'py>> {
    let invalid = || PyOverflowError::new_err("архив превышает лимит");
    let mut remaining = maximum;
    let mut result = Vec::new();
    for (i, item) in archive.try_iter()?.enumerate() {
        let item = item?;
        let size = item
            .getattr("size")?
            .extract::<usize>()
            .map_err(|_| invalid())?;
        if i >= limit {
            return Err(invalid());
        }
        remaining = remaining.checked_sub(size).ok_or_else(invalid)?;
        if item.call_method0("isfile")?.is_truthy()? {
            let name = item.getattr("name")?;
            let name = name.extract::<&str>()?;
            let path = name.strip_prefix("./").unwrap_or(name);
            let data = if read.is_none() {
                let file = archive.call_method1("extractfile", (item,))?;
                let data = file.call_method0("read");
                file.call_method0("close")?;
                data?
            } else {
                read.call1((item,))?
            };
            result.push((path.to_owned(), data));
        } else if !item.call_method0("isdir")?.is_truthy()? {
            return Err(PyOverflowError::new_err(
                "архив содержит ссылки или специальные файлы",
            ));
        }
    }
    Ok(result)
}
