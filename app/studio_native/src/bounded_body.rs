//! Потоки с жёстким пределом, обработка форм и запросы медиатеки.
use crate::async_task::{Io, Task};
use crate::history_queries::marks;
use crate::multipart::history_fit;
use crate::uploads::thumbnail_size;
use pyo3::prelude::*;
use pyo3::types::PyBytes;
use pyo3::types::{PyDict, PyList};
type Value<'py> = Bound<'py, PyAny>;
type List<'py> = Bound<'py, PyList>;
type Dict<'py> = Bound<'py, PyDict>;

// Для обычного тела из одного bytes возвращаем тот же неизменяемый объект.
// При превышении лимита буфер не расширяется даже на один блок.
#[pyclass]
pub(super) struct BoundedBody {
    limit: usize,
    first: Option<Py<PyBytes>>,
    rest: Vec<u8>,
}

#[pymethods]
impl BoundedBody {
    #[new]
    pub(super) fn new(limit: usize) -> Self {
        Self {
            limit,
            first: None,
            rest: Vec::new(),
        }
    }

    pub(super) fn append(&mut self, chunk: &Value<'_>) -> PyResult<bool> {
        let py = chunk.py();
        let held = self
            .first
            .as_ref()
            .map_or(0, |v| v.bind(py).as_bytes().len());
        let remaining = self.limit - held - self.rest.len();
        let data = if chunk.is_exact_instance_of::<PyBytes>() {
            chunk.clone().cast_into::<PyBytes>()?
        } else {
            if chunk.len()? > remaining {
                return Ok(false);
            }
            py.get_type::<PyBytes>()
                .call1((chunk,))?
                .cast_into::<PyBytes>()?
        };
        let bytes = data.as_bytes();
        if bytes.len() > remaining {
            return Ok(false);
        }
        if self.first.is_none() {
            if !bytes.is_empty() {
                self.first = Some(data.unbind());
            }
        } else {
            self.rest
                .try_reserve(bytes.len())
                .map_err(|_| pyo3::exceptions::PyMemoryError::new_err(()))?;
            self.rest.extend_from_slice(bytes);
        }
        Ok(true)
    }

    pub(super) fn take<'py>(&mut self, py: Python<'py>) -> PyResult<Bound<'py, PyBytes>> {
        let Some(first) = self.first.take() else {
            return Ok(PyBytes::new(py, b""));
        };
        let first = first.into_bound(py);
        if self.rest.is_empty() {
            return Ok(first);
        }
        let start = first.as_bytes();
        let rest = std::mem::take(&mut self.rest);
        PyBytes::new_with(py, start.len() + rest.len(), |out| {
            out[..start.len()].copy_from_slice(start);
            out[start.len()..].copy_from_slice(&rest);
            Ok(())
        })
    }
}

#[pyfunction]
pub(super) fn read_limited(stream: &Value<'_>, limit: usize) -> PyResult<Task> {
    let iter = stream
        .py()
        .import("builtins")?
        .call_method1("aiter", (stream,))?
        .unbind();
    Ok(Task::new(move |io| collect_body(io, iter, limit)))
}

pub(super) async fn collect_body(io: Io, iter: Py<PyAny>, limit: usize) -> PyResult<Py<PyAny>> {
    let mut body = BoundedBody::new(limit);
    while let Some(chunk) = io.next(&iter).await? {
        if !Python::attach(|py| body.append(chunk.bind(py)))? {
            return Ok(Python::attach(|py| py.None()));
        }
    }
    Python::attach(|py| Ok(body.take(py)?.into_any().unbind()))
}

#[pyfunction]
fn mime_entry<'py>(part: &Value<'py>) -> PyResult<Option<Value<'py>>> {
    let py = part.py();
    let key = part.call_method(
        "get_param",
        ("name",),
        Some(&obj!(py,"header"=>"content-disposition")),
    )?;
    let data = part.call_method("get_payload", (), Some(&obj!(py,"decode"=>true)))?;
    if part.getattr("defects")?.is_truthy()?
        || !key.is_truthy()?
        || !data.is_instance_of::<PyBytes>()
    {
        return Ok(None);
    }
    let mime = if key.eq("audio")? && part.call_method1("get", ("content-type",))?.is_truthy()? {
        part.call_method0("get_content_type")?
    } else {
        pyo3::types::PyString::new(py, "").into_any()
    };
    Ok(Some(
        (key, data, part.call_method0("get_filename")?, mime)
            .into_pyobject(py)?
            .into_any(),
    ))
}

#[pyfunction]
pub(super) fn picture_history<'py>(
    picture: &Value<'py>,
    maximum: u64,
    history: u64,
    transpose: &Value<'py>,
) -> PyResult<Option<Value<'py>>> {
    let size = picture.getattr("size")?.extract::<(u32, u32)>()?;
    let format = picture.getattr("format")?;
    if !history_fit(format.extract()?, size, maximum, history) {
        return Ok(None);
    }
    // Рамка симметрична. Уменьшаем до поворота по EXIF.
    picture.call_method1("thumbnail", (thumbnail_size(size.0, size.1),))?;
    Ok(Some(
        transpose
            .call1((picture,))?
            .call_method1("convert", ("RGB",))?,
    ))
}

#[pyfunction]
pub(super) fn picture_encoded<'py>(
    image: &Value<'py>,
    kind: &str,
    options: &Dict<'py>,
) -> PyResult<Value<'py>> {
    let output = image.py().import("io")?.call_method0("BytesIO")?;
    image.call_method("save", (&output, kind), Some(options))?;
    output.call_method0("getvalue")
}

#[pyfunction]
pub(super) fn media_references(references: &Dict<'_>) -> PyResult<(String, String)> {
    let mut owned = Vec::new();
    let mut held = Vec::new();
    for (table, cols) in references {
        let table = table.extract::<&str>()?;
        let columns = cols.extract::<Vec<String>>()?;
        if table == "chat_share_files" {
            owned.push(
                "SELECT 1 FROM chat_share_files f JOIN chat_shares s ON s.id = f.share_id \
                        WHERE s.user_id = ? AND f.media_id = ?"
                    .to_owned(),
            );
        } else {
            owned.push(format!(
                "SELECT 1 FROM {table} WHERE user_id = ? AND ? IN ({})",
                columns.join(", ")
            ));
        }
        for column in columns {
            held.push(format!("SELECT {column} AS ref FROM {table}"));
        }
    }
    // NULL в подзапросе NOT IN исключил бы все строки.
    Ok((
        owned.join(" UNION ALL ") + " LIMIT 1",
        format!(
            "SELECT id, user_id, rel_path FROM media WHERE created < ? AND id NOT IN \
        (SELECT ref FROM ({}) WHERE ref IS NOT NULL) ORDER BY created LIMIT ?",
            held.join(" UNION ")
        ),
    ))
}

#[pyfunction]
pub(super) fn media_selected<'py>(uid: i64, ids: &Value<'py>) -> PyResult<(String, List<'py>)> {
    let params = PyList::new(ids.py(), [uid])?;
    params.call_method1("extend", (ids,))?;
    Ok((
        format!(
            "SELECT id, rel_path, download_name, created FROM media WHERE user_id = ? AND id IN ({})",
            marks(params.len() - 1, ",")
        ),
        params,
    ))
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(read_limited, m)?)?;
    m.add_function(wrap_pyfunction!(mime_entry, m)?)?;
    m.add_function(wrap_pyfunction!(picture_history, m)?)?;
    m.add_function(wrap_pyfunction!(picture_encoded, m)?)?;
    m.add_function(wrap_pyfunction!(media_references, m)?)?;
    m.add_function(wrap_pyfunction!(media_selected, m)?)?;
    m.add_class::<BoundedBody>()?;
    Ok(())
}
