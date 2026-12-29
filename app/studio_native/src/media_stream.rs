//! Планы записи и удаления, диапазоны ответа и второй проход по открытому файлу ZIP.
use pyo3::exceptions::PyOSError;
use pyo3::prelude::*;
use pyo3::types::{PyList, PyTuple};

type Value<'py> = Bound<'py, PyAny>;

#[pyclass]
pub(super) struct MediaBlocks {
    read: Py<PyAny>,
    left: u64,
    chunk: usize,
    strict: bool,
}

#[pymethods]
impl MediaBlocks {
    #[new]
    pub(super) fn new(
        stream: &Value<'_>,
        length: u64,
        chunk: usize,
        strict: bool,
    ) -> PyResult<Self> {
        Ok(Self {
            read: stream.getattr("read")?.unbind(),
            left: length,
            chunk,
            strict,
        })
    }

    fn __iter__(slf: PyRef<'_, Self>) -> PyRef<'_, Self> {
        slf
    }

    pub(super) fn __next__<'py>(&mut self, py: Python<'py>) -> PyResult<Option<Value<'py>>> {
        if self.left == 0 {
            return Ok(None);
        }
        let block = self
            .read
            .bind(py)
            .call1((self.left.min(self.chunk as u64),))?;
        let size = block.len()? as u64;
        if size == 0 {
            self.left = 0;
            if self.strict {
                return Err(PyOSError::new_err("файл стал короче"));
            }
            return Ok(None);
        }
        self.left = self.left.saturating_sub(size);
        Ok(Some(block))
    }
}

pub(super) fn thumbnail_name(ident: &str) -> String {
    format!("{ident}.thumb.webp")
}

fn media_thumbnail_path<'py>(full: &Value<'py>, ident: &str) -> PyResult<Value<'py>> {
    full.call_method1("with_name", (thumbnail_name(ident),))
}

#[pyfunction]
fn media_file<'py>(
    directory: &Value<'py>,
    row: &Value<'py>,
    preview: bool,
) -> PyResult<Value<'py>> {
    let full = directory.call_method1("joinpath", (row.get_item("rel_path")?,))?;
    if preview && row.get_item("has_thumb")?.is_truthy()? {
        media_thumbnail_path(&full, row.get_item("id")?.extract()?)
    } else {
        Ok(full)
    }
}

#[pyfunction]
pub(super) fn media_temporary<'py>(target: &Value<'py>) -> PyResult<Value<'py>> {
    let name = target.getattr("name")?;
    target.call_method1("with_name", (format!(".{name}.tmp"),))
}

#[pyfunction]
pub(super) fn media_parts<'py>(
    full: &Value<'py>,
    ident: &str,
    data: &Value<'py>,
    small: &Value<'py>,
) -> PyResult<Bound<'py, PyList>> {
    let parts = PyList::empty(full.py());
    parts.append((media_temporary(full)?, full, data))?;
    if !small.is_none() {
        let target = media_thumbnail_path(full, ident)?;
        parts.append((media_temporary(&target)?, target, small))?;
    }
    Ok(parts)
}

#[pyfunction]
pub(super) fn media_cleanup_paths<'py>(
    directory: &Value<'py>,
    ident: &str,
    rel_path: &Value<'py>,
) -> PyResult<(Value<'py>, Value<'py>, Value<'py>, Value<'py>)> {
    let full = directory.call_method1("joinpath", (rel_path,))?;
    let preview = media_thumbnail_path(&full, ident)?;
    let tmp = media_temporary(&full)?;
    let small = media_temporary(&preview)?;
    Ok((full, preview, tmp, small))
}

#[pyfunction]
fn media_remove_batch<'py>(rows: &Value<'py>, remove: &Value<'py>) -> PyResult<Bound<'py, PyList>> {
    let py = rows.py();
    let failed = PyList::empty(py);
    for row in rows.try_iter()? {
        let row = row?;
        let id = row.get_item(0)?;
        let path = row.get_item(1)?;
        if let Err(e) = remove.call1((&id, &path)) {
            if !e.is_instance_of::<PyOSError>(py) {
                return Err(e);
            }
            failed.append((id, path))?;
        }
    }
    Ok(failed)
}

#[pyfunction]
pub(super) fn media_purge_query<'py>(
    uid: &Value<'py>,
) -> PyResult<(&'static str, Bound<'py, PyTuple>)> {
    if uid.is_none() {
        Ok((
            "SELECT media_id, rel_path FROM purge ",
            PyTuple::empty(uid.py()),
        ))
    } else {
        Ok((
            "SELECT media_id, rel_path FROM purge WHERE user_id = ?",
            PyTuple::new(uid.py(), [uid])?,
        ))
    }
}

#[pyfunction]
pub(super) fn media_usage_query<'py>(
    uid: Value<'py>,
    docx: Value<'py>,
) -> (&'static str, (Value<'py>, Value<'py>)) {
    (
        concat!(
            "SELECT CASE WHEN mime LIKE 'image/%' THEN 'image' WHEN mime LIKE 'video/%' THEN 'video'",
            " WHEN mime LIKE 'audio/%' THEN 'audio'",
            " WHEN mime LIKE 'text/%' OR mime IN ('application/pdf', 'application/json', ?) THEN 'document'",
            " ELSE 'other' END AS kind, COUNT(*) AS files, SUM(size) AS bytes FROM media WHERE user_id = ?",
            " GROUP BY kind"
        ),
        (docx, uid),
    )
}

#[pyfunction]
pub(super) fn media_delivery_mime(
    row: &Value<'_>,
    name: &str,
    attachment: bool,
) -> PyResult<String> {
    if attachment {
        Ok("application/octet-stream".to_owned())
    } else if name.ends_with(".thumb.webp") {
        Ok("image/webp".to_owned())
    } else {
        row.get_item("mime")?.extract()
    }
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(media_file, m)?)?;
    m.add_function(wrap_pyfunction!(media_temporary, m)?)?;
    m.add_function(wrap_pyfunction!(media_parts, m)?)?;
    m.add_function(wrap_pyfunction!(media_cleanup_paths, m)?)?;
    m.add_function(wrap_pyfunction!(media_remove_batch, m)?)?;
    m.add_function(wrap_pyfunction!(media_purge_query, m)?)?;
    m.add_function(wrap_pyfunction!(media_usage_query, m)?)?;
    m.add_function(wrap_pyfunction!(media_delivery_mime, m)?)?;
    m.add_class::<MediaBlocks>()?;
    Ok(())
}
