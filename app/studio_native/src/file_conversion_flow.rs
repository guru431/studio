//! Шаги преобразования вложений и ответы на запросы локального файлового MCP.
use crate::document_formats::file_merge_source;
use crate::file_outputs::TemplateMerge;
use crate::file_packages::office_zip;
use crate::project_commands::{file_conversion_target, file_preparations};
use crate::sqlite::Obj;
use crate::tool_responses::{file_rpc_input, file_rpc_result};
use pyo3::IntoPyObjectExt;
use pyo3::prelude::*;
use pyo3::types::{PyBytes, PyDict, PyList};

type List<'py> = Bound<'py, PyList>;
type Dict<'py> = Bound<'py, PyDict>;
type Job = (usize, String, String, String, Option<String>);
type Conversion<'py> = (Obj<'py>, String, String);
enum Pending {
    Source(usize, String),
    Layer(usize, String),
    Pages(Py<PyAny>),
    Tar,
}

#[pyclass(module = "studio_native._core")]
pub(super) struct FileConversion {
    #[pyo3(get)]
    action: String,
    #[pyo3(get)]
    suffix: String,
    queue: Vec<Job>,
    pending: Option<Pending>,
}

#[pymethods]
impl FileConversion {
    #[new]
    pub(super) fn new<'py>(
        action: &str,
        data: &List<'py>,
        opts: &Dict<'py>,
        pairs: &Obj<'py>,
        read_as: &Dict<'py>,
        path: &Obj<'py>,
    ) -> PyResult<Self> {
        let name = data.get_item(0)?.get_item(0)?;
        let suffix = path
            .call1((name.call_method0("lower")?,))?
            .getattr("suffix")?
            .extract::<String>()?;
        let mut queue =
            file_preparations(action, data, opts, pairs, read_as, path)?.extract::<Vec<Job>>()?;
        queue.reverse();
        if action == "unpack" && suffix == ".7z" {
            let name = name.extract::<String>()?;
            queue.push((0, name.clone(), name, suffix.clone(), Some(".tar".into())));
        }
        Ok(Self {
            action: action.to_owned(),
            suffix,
            queue,
            pending: None,
        })
    }

    pub(super) fn step<'py>(
        &mut self,
        data: &List<'py>,
        converted: &Obj<'py>,
    ) -> PyResult<Option<(Obj<'py>, String, String)>> {
        match self.pending.take() {
            Some(Pending::Layer(i, ext)) => {
                if converted.call_method0("strip")?.is_truthy()? {
                    self.pending = Some(Pending::Pages(converted.clone().unbind()));
                    return Ok(Some((
                        data.get_item(i)?.get_item(1)?,
                        ext,
                        ".images.pdf".into(),
                    )));
                }
            }
            Some(Pending::Pages(layer)) => {
                data.set_item(0, ("book.pdf", converted))?;
                if data.len() > 1 {
                    data.del_slice(1, data.len())?;
                }
                data.append(("source.txt", layer))?;
                self.action = "djvu_layer".into();
                self.suffix = ".pdf".into();
            }
            Some(Pending::Tar) => data.set_item(0, ("files.tar", converted))?,
            Some(Pending::Source(i, suffix)) => {
                data.set_item(i, (format!("source{suffix}"), converted))?;
                if i == 0 {
                    self.suffix = suffix;
                }
            }
            None => {}
        }
        while let Some((i, name, filename, ext, target)) = self.queue.pop() {
            let raw = data.get_item(i)?.get_item(1)?;
            if filename != name {
                data.set_item(i, (filename, &raw))?;
            }
            if i == 0 {
                self.suffix.clone_from(&ext);
            }
            let Some(target) = target.filter(|x| !x.is_empty()) else {
                continue;
            };
            match target.as_str() {
                "djvu_layer" => {
                    self.pending = Some(Pending::Layer(i, ext.clone()));
                    return Ok(Some((raw, ext, ".txt".into())));
                }
                "fb2" => {
                    self.pending = Some(Pending::Source(i, ".fb2".into()));
                    return Ok(Some((raw, name, target)));
                }
                ".tar" if self.action == "unpack" => self.pending = Some(Pending::Tar),
                _ => self.pending = Some(Pending::Source(i, target.clone())),
            }
            return Ok(Some((raw, ext, target)));
        }
        Ok(None)
    }

    fn process<'py>(
        &self,
        data: &List<'py>,
        opts: &Dict<'py>,
        worker: &Obj<'py>,
        operation: &Obj<'py>,
        languages: &Obj<'py>,
    ) -> PyResult<(Obj<'py>, Option<Conversion<'py>>)> {
        let result = if worker.call_method0("enabled")?.is_truthy()? {
            worker.call_method1("run", ("files", data, &self.action, opts))?
        } else {
            operation.call1((&self.action, data, opts))?
        };
        let conversion = if self.action == "searchable" || result.is_none() {
            let source = if self.action == "searchable" {
                ".pdf"
            } else {
                &self.suffix
            };
            let target = file_conversion_target(&self.action, opts, languages)?;
            Some((data.get_item(0)?.get_item(1)?, source.to_owned(), target))
        } else {
            None
        };
        Ok((result, conversion))
    }
}

#[pyfunction]
fn file_merge_documents<'py>(
    template: &Bound<'py, PyBytes>,
    source: (Obj<'py>, Obj<'py>),
    sheet: &Obj<'py>,
    pattern: &Obj<'py>,
    documents: &Obj<'py>,
    office: &Obj<'py>,
    fill: Py<PyAny>,
) -> PyResult<Bound<'py, PyBytes>> {
    let py = template.py();
    let error = documents.getattr("DocumentError")?;
    let rows = file_merge_source(source, sheet, &documents.getattr("_plain")?, office, &error)?;
    let pattern = if pattern.is_truthy()? {
        pattern.extract()?
    } else {
        String::new()
    };
    let maximum = office.getattr("MAX_EXPANDED")?.extract()?;
    let items = TemplateMerge::new(template, rows.cast()?, pattern, fill, maximum, &error)?;
    office_zip(Bound::new(py, items)?.as_any(), 1000, maximum, &error)
}

#[pyfunction]
pub(super) fn file_prepare_fb2<'py>(
    name: &Obj<'py>,
    raw: &Obj<'py>,
    worker: &Obj<'py>,
    office: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    if worker.call_method0("enabled")?.is_truthy()? {
        worker.call_method1("run", ("fb2", PyList::new(raw.py(), [(name, raw)])?))
    } else {
        office.call_method1("fb2_book", (raw,))
    }
}

#[pyfunction]
pub(super) fn file_searchable_output<'py>(
    body: &Obj<'py>,
    documents: &Obj<'py>,
    collection: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    let py = body.py();
    let text = match documents.call_method1("extract", ("scan.pdf", body)) {
        Ok(text) => text,
        Err(e)
            if e.matches(py, &documents.getattr("DocumentError")?)?
                && e.value(py).str()?.as_any().eq(documents.getattr("SCAN")?)? =>
        {
            "".into_bound_py_any(py)?
        }
        Err(e) => return Err(e),
    };
    let bytes = text.call_method0("encode")?;
    let files = PyList::new(py, [("searchable.pdf", body), ("searchable.txt", &bytes)])?;
    collection.call1((files,))
}

#[pyfunction]
pub(super) fn file_rpc_access(
    enabled: &Obj<'_>,
    origin: &str,
    expected: &str,
) -> PyResult<Option<u16>> {
    if !enabled.eq("1")? {
        return Ok(Some(404));
    }
    let origin = origin.trim_end_matches('/');
    Ok((!origin.is_empty() && origin != expected.trim_end_matches('/')).then_some(403))
}

#[pyfunction]
pub(super) fn file_rpc_request<'py>(
    raw: &Obj<'py>,
    protocol: &str,
    prompts: &Dict<'py>,
    catalog: &Obj<'py>,
    request: &Obj<'py>,
    recheck: &Obj<'py>,
    response_type: &Obj<'py>,
) -> PyResult<(Obj<'py>, Option<Obj<'py>>)> {
    let py = raw.py();
    let response = file_rpc_input(raw, protocol, prompts, catalog)?;
    if response.is_none() {
        return Ok((
            response_type.call((), Some(&obj!(py,"status_code"=>202)))?,
            None,
        ));
    }
    if response.is_instance_of::<PyDict>() {
        if response.contains("result")? {
            recheck.call1((request,))?;
        }
        return Ok((response, None));
    }
    let args = response.get_item(1)?;
    if !args.contains("name")? {
        let error = file_rpc_result(
            &response.get_item(0)?,
            &py.None().into_bound(py),
            false,
            true,
        )?;
        return Ok((error.into_any(), None));
    }
    let call = (
        response.get_item(0)?,
        args.get_item("name")?,
        args.call_method1("get", ("arguments",))?,
    )
        .into_bound_py_any(py)?;
    Ok((py.None().into_bound(py), Some(call)))
}

#[pyfunction]
pub(super) fn file_rpc_failure<'py>(
    ident: &Obj<'py>,
    error: &Obj<'py>,
) -> PyResult<Option<Dict<'py>>> {
    if matches!(
        error.getattr("status_code")?.extract::<i64>()?,
        401 | 403 | 423 | 428
    ) {
        return Ok(None);
    }
    Ok(Some(file_rpc_result(
        ident,
        &ident.py().None().into_bound(ident.py()),
        true,
        false,
    )?))
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(file_merge_documents, m)?)?;
    m.add_function(wrap_pyfunction!(file_prepare_fb2, m)?)?;
    m.add_function(wrap_pyfunction!(file_searchable_output, m)?)?;
    m.add_function(wrap_pyfunction!(file_rpc_access, m)?)?;
    m.add_function(wrap_pyfunction!(file_rpc_request, m)?)?;
    m.add_function(wrap_pyfunction!(file_rpc_failure, m)?)?;
    m.add_class::<FileConversion>()?;
    Ok(())
}
