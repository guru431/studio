//! Загрузка фото из формы и загрузки проекта, встроенные изображения, проверка версии пакета моста.
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PyTuple};
type Value<'py> = Bound<'py, PyAny>;
type Dict<'py> = Bound<'py, PyDict>;
type Tuple<'py> = Bound<'py, PyTuple>;
use crate::agent_json::json_decode;
use crate::multipart::photo_fields;
use crate::version_data::{agent_zip_release, android_manifest};
use pyo3::exceptions::PyValueError;
use pyo3::types::PyBytes;

#[pyfunction]
#[allow(clippy::too_many_arguments)]
fn photo_form<'py>(
    raw: &Value<'py>,
    content_type: &Value<'py>,
    with_mask: bool,
    max_upload: usize,
    decode: &Value<'py>,
    error: &Value<'py>,
    missing: &str,
    brush: &str,
) -> PyResult<Tuple<'py>> {
    let py = raw.py();
    let extras = || with_mask.then(|| PyDict::new(py));
    let mut extra = extras();
    let params = obj!(py,"extra_files"=>&extra,"max_upload"=>max_upload);
    let (form, source) = match decode.call((raw, content_type), Some(&params)) {
        Ok(form) => (form, false),
        Err(e) if e.value(py).is_instance(error)? && e.value(py).str()?.eq(missing) => {
            // Повторная попытка использует новую карту: первая могла уже прочитать маску.
            extra = extras();
            let fields = obj!(py,"extra_files"=>&extra,"file_fields"=>("source_media_id",));
            match decode.call((raw, content_type), Some(&fields)) {
                Ok(form) => (form, true),
                Err(second) if second.value(py).is_instance(error)? => {
                    if let Some(files) = extra.as_ref() {
                        if files.contains("mask")? {
                            return Err(PyErr::from_value(error.call1((brush, 422))?));
                        }
                    }
                    return Err(e);
                }
                Err(other) => return Err(other),
            }
        }
        Err(other) => return Err(other),
    };
    let fields = form.get_item(0)?.cast_into::<PyDict>()?;
    let payload = form.get_item(1)?;
    let bytes = if source {
        Some(payload.cast::<PyBytes>()?.as_bytes())
    } else {
        None
    };
    if let Err(e) = photo_fields(&fields, bytes) {
        if e.is_instance_of::<PyValueError>(py) {
            return Err(PyErr::from_value(error.call1((e.value(py).str()?,))?));
        }
        return Err(e);
    }
    let mask = match extra {
        Some(files) => files.get_item("mask")?,
        None => None,
    };
    (fields, (!source).then_some(payload), mask).into_pyobject(py)
}

#[pyfunction]
pub(super) fn preview_web_kind(path: &str) -> Option<&'static str> {
    let ext = path.rsplit_once('.')?.1;
    if ext.eq_ignore_ascii_case("html") || ext.eq_ignore_ascii_case("htm") {
        Some("html")
    } else if ext.eq_ignore_ascii_case("svg") {
        Some("svg")
    } else {
        None
    }
}

#[pyfunction]
pub(super) fn preview_raster(mime: &str, data: &Value<'_>) -> PyResult<String> {
    Ok(format!(
        r#"<img alt="Визуализация" style="max-width:100%;height:auto" src="data:{mime};base64,{}">"#,
        data.get_item("data")?.extract::<&str>()?
    ))
}

#[pyclass]
pub(super) struct PreviewImages {
    remaining: u64,
    single: u64,
    #[pyo3(get)]
    pub(super) items: Py<PyList>,
}

#[pymethods]
impl PreviewImages {
    #[new]
    pub(super) fn new(py: Python<'_>, total: u64, single: u64) -> Self {
        Self {
            remaining: total,
            single,
            items: PyList::empty(py).unbind(),
        }
    }

    #[getter]
    pub(super) fn limit(&self) -> u64 {
        self.single.min(self.remaining)
    }

    pub(super) fn append(
        &mut self,
        urls: &Value<'_>,
        data: &Value<'_>,
        mime: &str,
        size: i64,
    ) -> PyResult<bool> {
        if size < 0 || size as u64 > self.limit() {
            return Err(PyValueError::new_err("size"));
        }
        let value = data.get_item("data")?;
        let source = format!("data:{mime};base64,{}", value.extract::<&str>()?);
        self.items.bind(urls.py()).append((urls, source))?;
        self.remaining -= size as u64;
        Ok(self.remaining > 0)
    }
}

#[pyfunction]
pub(super) fn package_info<'py>(
    archive: &Value<'py>,
    digest: &str,
    size: u64,
) -> PyResult<Dict<'py>> {
    let wrapped = "studio-agent/studio_agent/__init__.py";
    let name = if archive.call_method0("namelist")?.contains(wrapped)? {
        wrapped
    } else {
        "studio_agent/__init__.py"
    };
    let info = archive.call_method1("getinfo", (name,))?;
    if info.getattr("file_size")?.gt(4096)? {
        return Err(PyValueError::new_err("version"));
    }
    let source = archive.call_method1("read", (info,))?;
    agent_zip_release(archive.py(), source.extract()?, digest, size)
}

#[pyfunction]
fn package_manifest<'py>(text: &Value<'py>, size: u64) -> PyResult<Option<Value<'py>>> {
    let data = json_decode(text)?;
    Ok(android_manifest(&data, size).then_some(data))
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(photo_form, m)?)?;
    m.add_function(wrap_pyfunction!(preview_web_kind, m)?)?;
    m.add_function(wrap_pyfunction!(preview_raster, m)?)?;
    m.add_class::<PreviewImages>()?;
    m.add_function(wrap_pyfunction!(package_info, m)?)?;
    m.add_function(wrap_pyfunction!(package_manifest, m)?)?;
    Ok(())
}
