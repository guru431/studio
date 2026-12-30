//! Политика очереди документов, загрузка, распознавание и сборка PDF для скачивания.
use crate::pages::{scan_attachment, scan_plan};
use crate::scan_jobs::{document_integer, scan_layer_lines};
use crate::scan_pipeline::scan_page_ref;
use crate::scan_review::scan_wait;
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyBytes, PyDict, PyList, PyString};

type Value<'py> = Bound<'py, PyAny>;
type List<'py> = Bound<'py, PyList>;
type Dict<'py> = Bound<'py, PyDict>;
type ScanPlan<'py> = (Option<String>, Option<List<'py>>);

#[pyfunction]
fn scan_document_plan<'py>(
    scanned: Vec<(Bound<'py, PyString>, bool)>,
    maximum: usize,
    limit: usize,
    errors: (&str, &str),
    error: &Value<'py>,
) -> PyResult<ScanPlan<'py>> {
    let plan = match scan_plan(error.py(), scanned, maximum) {
        Err(err) if err.is_instance_of::<PyValueError>(error.py()) => {
            let message = format!(
                "больше {maximum} страниц-сканов — распознайте его частями в разделе «Сканы»"
            );
            return Err(PyErr::from_value(error.call1((message,))?));
        }
        result => result?,
    };
    if let Some(text) = &plan.0 {
        if text.is_empty() {
            return Err(PyErr::from_value(error.call1((errors.0,))?));
        }
        if text.chars().count() > limit {
            return Err(PyErr::from_value(error.call1((errors.1,))?));
        }
    }
    Ok(plan)
}

#[pyfunction]
pub(super) fn scan_excerpt(rows: &Value<'_>, marks: bool, limit: usize) -> PyResult<String> {
    let mut formatted = String::new();
    let digits = limit.to_string();
    for (i, c) in digits.chars().enumerate() {
        if i > 0 && (digits.len() - i) % 3 == 0 {
            formatted.push(' ')
        }
        formatted.push(c);
    }
    let cut = format!("\n\n[текст скана обрезан: длиннее {formatted} знаков]");
    scan_attachment(rows, marks, limit, &cut)
}

#[pyfunction]
pub(super) fn scan_header(
    headers: &Value<'_>,
    key: &str,
    error: &Value<'_>,
) -> PyResult<Option<u64>> {
    if !headers.contains(key)? {
        return Ok(None);
    }
    let page = key.ends_with("-page");
    if let Some(n) = document_integer(headers.get_item(key)?.extract()?, if page { 9 } else { 18 })
    {
        return Ok(Some(n));
    }
    let (code, message) = if page {
        ("pages", "Проверьте номера и диапазоны страниц PDF")
    } else {
        ("connection", "подключение недоступно")
    };
    Err(PyErr::from_value(error.call1((
        422,
        obj!(error.py(),"code"=>code,"message"=>message),
    ))?))
}

#[pyfunction]
pub(super) fn document_model<'py>(headers: &Value<'py>) -> PyResult<Value<'py>> {
    if headers.contains("x-studio-model-encoded")? {
        let value = headers.get_item("x-studio-model-encoded")?;
        headers
            .py()
            .import("urllib.parse")?
            .call_method1("unquote", (value,))
    } else {
        headers.call_method1("get", ("x-studio-model",))
    }
}

#[pyfunction]
fn scan_file_pages<'py>(
    kind: &str,
    files: &List<'py>,
    selection: &Value<'py>,
    page_count: &Value<'py>,
    check_photo: &Value<'py>,
    error: &Value<'py>,
    messages: (&str, &str),
) -> PyResult<(Value<'py>, Vec<String>)> {
    file_pages(
        kind,
        files,
        |count| selection.call1((count,)),
        page_count,
        check_photo,
        error,
        messages,
    )
}

pub(super) fn file_pages<'py>(
    kind: &str,
    files: &List<'py>,
    selection: impl FnOnce(Value<'py>) -> PyResult<Value<'py>>,
    page_count: &Value<'py>,
    check_photo: &Value<'py>,
    error: &Value<'py>,
    messages: (&str, &str),
) -> PyResult<(Value<'py>, Vec<String>)> {
    let py = files.py();
    let (format, broken) = messages;
    if kind == "pdf" {
        if files.len() != 1 {
            return Err(PyErr::from_value(error.call1((format, 415))?));
        }
        let count = page_count.call1((files.get_item(0)?.get_item(1)?,))?;
        if count.eq(0)? {
            return Err(PyErr::from_value(error.call1((broken,))?));
        }
        return Ok((selection(count)?, vec![]));
    }
    let mut formats = Vec::new();
    for file in files.iter() {
        let data = file.get_item(1)?;
        match check_photo.call1((data,)) {
            Err(e)
                if e.value(py).is_instance(error)? && e.value(py).getattr("status")?.eq(415)? =>
            {
                return Err(PyErr::from_value(error.call1((format, 415))?));
            }
            result => formats.push(result?.extract()?),
        }
    }
    let numbers = py
        .import("builtins")?
        .call_method1("range", (1, files.len() + 1))?;
    Ok((numbers, formats))
}

#[pyfunction]
pub(super) fn scan_tiff_files<'py>(
    files: &List<'py>,
    converted: &Value<'py>,
    pages: &Value<'py>,
    error: &Value<'py>,
    messages: (&str, &str),
) -> PyResult<(Value<'py>, Vec<&'static str>)> {
    if converted.eq("pixels")? {
        return Err(PyErr::from_value(error.call1((messages.0, 413))?));
    }
    if converted.eq("size")? {
        return Err(PyErr::from_value(error.call1((messages.1, 413))?));
    }
    files.set_slice(0, files.len(), converted)?;
    Ok((pages.clone(), vec!["PNG"; pages.len()?]))
}

/// Лист исходного PDF, отдельная фотография или пустой лист на месте пропавшей страницы.
#[pyclass(module = "studio_native._core", get_all, set_all)]
struct ScanLayerPage {
    index: Option<i64>,
    image: Option<Py<PyBytes>>,
    lines: Py<PyList>,
    size: Option<(f64, f64)>,
}

#[pymethods]
impl ScanLayerPage {
    #[new]
    #[pyo3(signature=(index=None, image=None, lines=None, size=None))]
    fn new(
        py: Python<'_>,
        index: Option<i64>,
        image: Option<Py<PyBytes>>,
        lines: Option<Py<PyList>>,
        size: Option<(f64, f64)>,
    ) -> Self {
        Self {
            index,
            image,
            lines: lines.unwrap_or_else(|| PyList::empty(py).unbind()),
            size,
        }
    }

    #[staticmethod]
    fn from_scan(
        page: &Value<'_>,
        source: bool,
        flow: (f64, f64, f64, f64),
    ) -> PyResult<(Self, bool)> {
        let (index, photo) = scan_page_ref(page, source)?;
        let lines = if index.is_some() || photo {
            scan_layer_lines(page, flow)?
        } else {
            PyList::empty(page.py())
        };
        Ok((
            Self::new(page.py(), index, None, Some(lines.unbind()), None),
            photo,
        ))
    }
}

#[pyfunction]
fn scan_render_page<'py>(
    page: &Value<'py>,
    source: bool,
    flow: (f64, f64, f64, f64),
) -> PyResult<(Dict<'py>, bool)> {
    let (rendered, photo) = ScanLayerPage::from_scan(page, source, flow)?;
    Ok((
        obj!(page.py(),"index"=>rendered.index,"lines"=>rendered.lines),
        photo,
    ))
}

#[pyfunction]
pub(super) fn document_queue_limit(
    waiting: usize,
    limit: usize,
    translation: bool,
    error: &Value<'_>,
) -> PyResult<()> {
    if waiting >= limit {
        let message = if translation {
            format!("в очереди уже {limit} переводов — дождитесь их или остановите")
        } else {
            format!("в очереди уже {limit} документов — дождитесь их или отмените")
        };
        return Err(PyErr::from_value(error.call1((
            409,
            obj!(error.py(),"code"=>"busy","message"=>message),
        ))?));
    }
    Ok(())
}

#[pyfunction]
pub(super) fn scan_terminal(
    row: &Value<'_>,
    terminal: &Value<'_>,
    error: &Value<'_>,
) -> PyResult<()> {
    let (status, code, message) = if row.is_none() {
        (404, "gone", "такого документа нет")
    } else if !terminal.contains(row.get_item("state")?)? {
        (409, "running", "документ ещё распознаётся")
    } else {
        return Ok(());
    };
    Err(PyErr::from_value(error.call1((
        status,
        obj!(error.py(),"code"=>code,"message"=>message),
    ))?))
}

#[pyfunction]
pub(super) fn scan_editable(page: &Value<'_>, error: &Value<'_>) -> PyResult<()> {
    let (status, code, message) = if page.is_none() {
        (404, "gone", "такой страницы нет")
    } else if !matches!(page.get_item("state")?.extract::<&str>()?, "done" | "layer") {
        (409, "page", "править можно только страницу с текстом")
    } else {
        return Ok(());
    };
    Err(PyErr::from_value(error.call1((
        status,
        obj!(error.py(),"code"=>code,"message"=>message),
    ))?))
}

#[pyfunction]
pub(super) fn document_pause<'py>(
    job: &Value<'py>,
    waited: Option<(f64, f64)>,
    now: f64,
    held: bool,
    maximum: u64,
) -> PyResult<(Value<'py>, (f64, f64))> {
    let times = scan_wait(waited, now, held, maximum)?;
    let previous = job.getattr("stage")?;
    job.setattr("stage", "жду карту")?;
    job.setattr("stage_at", times.0)?;
    Ok((previous, times))
}

type Pending<'py> = (&'static str, (String, Value<'py>));
#[pyfunction]
pub(super) fn document_cancel<'py>(
    id: &Value<'py>,
    job: &Value<'py>,
    state: &str,
    message: &str,
    translations: bool,
) -> PyResult<Option<Pending<'py>>> {
    if state != "working" || job.is_none() {
        return Ok(None);
    }
    job.setattr("cancel", true)?;
    let sql = if translations {
        "UPDATE translations SET state = 'cancelling', detail = ? WHERE id = ?"
    } else {
        "UPDATE scans SET state = 'cancelling', detail = ? WHERE id = ?"
    };
    Ok(Some((sql, (message.to_owned(), id.clone()))))
}

#[pyfunction]
pub(super) fn document_pending_tasks<'py>(
    runners: &Dict<'py>,
    others: &Value<'py>,
) -> PyResult<Vec<Value<'py>>> {
    let mut pending = Vec::new();
    for task in runners.values().iter().map(Ok).chain(others.try_iter()?) {
        let task = task?;
        if !task.call_method0("done")?.is_truthy()? {
            pending.push(task)
        }
    }
    Ok(pending)
}

#[pyfunction]
pub(super) fn scan_runners_idle(
    runners: &Dict<'_>,
    uid: i64,
    settling: &Value<'_>,
) -> PyResult<bool> {
    if let Some(task) = runners.get_item(uid)? {
        if !task.is_none() && !task.call_method0("done")?.is_truthy()? {
            return Ok(false);
        }
    }
    for task in settling.try_iter()? {
        if !task?.call_method0("done")?.is_truthy()? {
            return Ok(false);
        }
    }
    Ok(true)
}

#[pyfunction]
pub(super) fn scan_leased(leased: &Dict<'_>, uid: i64) -> PyResult<bool> {
    for (_, conn) in leased.iter() {
        if conn.getattr("owner_id")?.eq(uid)? {
            return Ok(true);
        }
    }
    Ok(false)
}

#[pyfunction]
pub(super) fn scan_release_answer<'py>(
    response: &Value<'py>,
    conn: &Value<'py>,
    leases: &Dict<'py>,
    message: &Value<'py>,
    failure: &Value<'py>,
) -> PyResult<Dict<'py>> {
    let py = response.py();
    let status = response.getattr("status_code")?;
    if status.eq(200)? {
        leases.call_method1("pop", (conn.getattr("base_url")?, py.None()))?;
        return Ok(obj!(py,"state"=>"released","message"=>"освобождена"));
    }
    if status.eq(409)? {
        let value = message.call1((response,))?;
        let text = if value.is_truthy()? {
            value
        } else {
            PyString::new(py, "занята распознаванием").into_any()
        };
        return Ok(obj!(py,"state"=>"busy","message"=>text));
    }
    Ok(obj!(py,"state"=>"error","message"=>failure.call1((response,conn))?))
}

// Повтор допустим только после 409 и только если за паузу не начался новый
// документ. При временной недоступности снимок подключения остаётся в LEASED.
#[pyclass(module = "studio_native._core")]
pub(super) struct ScanRelease {
    retries: usize,
    first: bool,
    #[pyo3(get)]
    pub(super) settled: bool,
}

#[pymethods]
impl ScanRelease {
    #[new]
    pub(super) fn new(conn: &Value<'_>, retries: usize) -> PyResult<Self> {
        Ok(Self {
            retries,
            first: true,
            settled: !conn.getattr("kind")?.eq("srvllm")?,
        })
    }

    pub(super) fn pending(&self, busy: &Value<'_>) -> PyResult<bool> {
        Ok(!self.settled && (self.first || busy.is_none() || !busy.call0()?.is_truthy()?))
    }

    pub(super) fn retry(
        &mut self,
        result: &Value<'_>,
        refused: &Value<'_>,
        log: &Value<'_>,
    ) -> PyResult<bool> {
        if result.is_instance_of::<pyo3::exceptions::PyException>() {
            log.call_method1(
                "warning",
                (
                    "распознавание: release не прошёл (%s)",
                    result.get_type().getattr("__name__")?,
                ),
            )?;
            self.settled = result.is_instance(refused)?;
            return Ok(false);
        }
        let status = result.getattr("status_code")?;
        if status.eq(200)? {
            log.call_method1("info", ("распознавание: карта освобождена",))?;
            self.settled = true;
        } else if status.eq(409)? && self.retries > 0 {
            self.first = false;
            self.retries -= 1;
            return Ok(true);
        } else {
            log.call_method1("warning", ("распознавание: release ответил %s", status))?;
        }
        Ok(false)
    }
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_class::<ScanRelease>()?;
    m.add_class::<ScanLayerPage>()?;
    m.add_function(wrap_pyfunction!(scan_document_plan, m)?)?;
    m.add_function(wrap_pyfunction!(scan_excerpt, m)?)?;
    m.add_function(wrap_pyfunction!(scan_header, m)?)?;
    m.add_function(wrap_pyfunction!(document_model, m)?)?;
    m.add_function(wrap_pyfunction!(scan_file_pages, m)?)?;
    m.add_function(wrap_pyfunction!(scan_tiff_files, m)?)?;
    m.add_function(wrap_pyfunction!(scan_render_page, m)?)?;
    m.add_function(wrap_pyfunction!(document_queue_limit, m)?)?;
    m.add_function(wrap_pyfunction!(scan_terminal, m)?)?;
    m.add_function(wrap_pyfunction!(scan_editable, m)?)?;
    m.add_function(wrap_pyfunction!(document_pause, m)?)?;
    m.add_function(wrap_pyfunction!(document_cancel, m)?)?;
    m.add_function(wrap_pyfunction!(document_pending_tasks, m)?)?;
    m.add_function(wrap_pyfunction!(scan_runners_idle, m)?)?;
    m.add_function(wrap_pyfunction!(scan_leased, m)?)?;
    m.add_function(wrap_pyfunction!(scan_release_answer, m)?)?;
    Ok(())
}
