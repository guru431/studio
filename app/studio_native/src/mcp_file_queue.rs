//! Бюджет передачи файлов диалога и последовательное сохранение результатов MCP.
use crate::dialog_state::dialog_current;
use crate::mcp_activity::mcp_file_reference;
use crate::mcp_attachments::mcp_file_targets;
use crate::mcp_delivery::copied_results;
use crate::source_exchange::{mcp_reuse_upload, mcp_save_upload};
use crate::sqlite::{Obj, write};
use crate::text::trim;
use crate::uploads::audio_type;
use pyo3::exceptions::PyConnectionError;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyInt, PyList};

type List<'py> = Bound<'py, PyList>;
type Four<'py> = (Obj<'py>, Obj<'py>, Obj<'py>, Obj<'py>);
type Plan<'py> = (List<'py>, (Obj<'py>, Obj<'py>, Obj<'py>));
type Triple<'py> = (Obj<'py>, Obj<'py>, Obj<'py>);

#[path = "mcp_sync.rs"]
mod sync;
pub(super) use sync::mcp_sync;

#[pyfunction]
pub(crate) fn mcp_publish_copy<'py>(
    db: &Obj<'py>,
    task: &Obj<'py>,
    step: &Obj<'py>,
    saved: &Obj<'py>,
    name: &Obj<'py>,
    actions: Triple<'py>,
) -> PyResult<()> {
    let (check, source, save) = actions;
    let uid = task.getattr("user_id")?;
    check.call1((&uid,))?;
    if source.call1((task, step))?.is_none() {
        return Err(PyConnectionError::new_err("MCP access changed"));
    }
    let chat = task.getattr("chat_id")?;
    write(db, false, || {
        let options = obj!(db.py(),"server_id"=>step.get_item("sid")?);
        save.call(
            (uid, &chat, PyList::new(db.py(), [(name, saved)])?),
            Some(&options),
        )?;
        mcp_file_reference(db, &chat, saved)
    })
}

#[pyfunction]
pub(super) fn mcp_media_fields<'py>(
    headers: &Obj<'py>,
    maximum: usize,
    extensions: &Bound<'py, PyDict>,
    transforms: (Obj<'py>, Obj<'py>),
    errors: (Obj<'py>, Obj<'py>),
) -> PyResult<(String, String)> {
    let (unquote, normalize) = transforms;
    let value = headers.call_method1("get", ("x-studio-name", ""))?;
    let decoded = normalize.call1((unquote.call1((value,))?,))?;
    let mut name: String = trim(decoded.extract()?)
        .chars()
        .filter(|&c| c != '\0')
        .take(maximum)
        .collect();
    if name.is_empty() {
        name.push_str("файл");
    }
    let content_type = headers.call_method1("get", ("content-type", ""))?;
    let Some(mime) = audio_type(content_type.extract()?, &name, extensions)? else {
        let detail = obj!(headers.py(),"code"=>"format","message"=>errors.1);
        return Err(PyErr::from_value(errors.0.call1((415, detail))?));
    };
    Ok((name, mime))
}

#[pyfunction]
pub(crate) fn mcp_media_budget<'py>(
    headers: &Obj<'py>,
    limit: &Obj<'py>,
    errors: (Obj<'py>, Obj<'py>, Obj<'py>),
) -> PyResult<Bound<'py, PyDict>> {
    let py = headers.py();
    let (exception, unavailable, big) = errors;
    if limit.is_none() {
        let detail = obj!(py,"code"=>"mcp_files","message"=>unavailable);
        return Err(PyErr::from_value(exception.call1((409, detail))?));
    }
    let message = big.call_method1("format", ((limit.extract::<u64>()? >> 20).max(1),))?;
    let detail = obj!(py,"code"=>"too_big","message"=>message);
    let length = headers
        .call_method1("get", ("content-length", ""))?
        .call_method0("strip")?;
    if length.call_method0("isdigit")?.is_truthy()?
        && py.get_type::<PyInt>().call1((length,))?.gt(limit)?
    {
        return Err(PyErr::from_value(exception.call1((413, detail))?));
    }
    Ok(detail)
}

#[pyfunction]
fn mcp_sync_plan<'py>(
    db: &Obj<'py>,
    task: &Obj<'py>,
    servers: &Obj<'py>,
    lookups: Four<'py>,
) -> PyResult<Option<Plan<'py>>> {
    let (limit, routed, candidates, consent) = lookups;
    let targets = mcp_file_targets(servers, &limit)?;
    if targets.is_empty() {
        return Ok(None);
    }
    let uid = task.getattr("user_id")?;
    let row = dialog_current(db, &task.getattr("chat_id")?, &uid)?;
    if row.is_none()
        || routed
            .call1((uid, row.get_item("connection_id")?))?
            .is_truthy()?
    {
        return Ok(None);
    }
    let files = candidates.call1((task,))?;
    if !files.is_truthy()? {
        return Ok(None);
    }
    let permissions = consent.call1((&row,))?;
    Ok(Some((targets, (files, row, permissions))))
}

// Один бюджет у всех серверов хода. Не вычисляем очередь вперёд: после каждого
// ожидания могут поменяться права, истечь срок или появиться сохранённая копия.
#[pyclass]
struct McpUploadBudget {
    now: Py<PyAny>,
    started: f64,
    ttl: f64,
    bytes: u64,
    seconds: f64,
    sent: u64,
}

#[pymethods]
impl McpUploadBudget {
    #[new]
    fn new(now: Obj<'_>, ttl: f64, bytes: u64, seconds: f64) -> PyResult<Self> {
        let started = now.call0()?.extract()?;
        Ok(Self {
            now: now.unbind(),
            started,
            ttl,
            bytes,
            seconds,
            sent: 0,
        })
    }

    fn next_file<'py>(
        &self,
        db: &Obj<'py>,
        report: &Obj<'py>,
        files: &Obj<'py>,
        source: Four<'py>,
        allowed: &Obj<'py>,
    ) -> PyResult<Option<Obj<'py>>> {
        let (task, sid, stamp, upload) = source;
        let py = db.py();
        let now = self.now.bind(py);
        for file in files.try_iter()? {
            let file = file?;
            if mcp_reuse_upload(db, report, &file, &sid, &stamp, (now.clone(), self.ttl))?
                || !report
                    .call_method1(
                        "can_send",
                        (
                            &file,
                            self.sent,
                            self.started,
                            now,
                            self.bytes,
                            self.seconds,
                        ),
                    )?
                    .is_truthy()?
            {
                continue;
            }
            if allowed
                .call(
                    (&task, &sid, &stamp, &upload),
                    Some(&obj!(py,"file"=>&file)),
                )?
                .is_truthy()?
            {
                return Ok(Some(file));
            }
            report.call_method1("skip", (file, "changed"))?;
        }
        Ok(None)
    }

    fn saved<'py>(
        &mut self,
        db: &Obj<'py>,
        report: &Obj<'py>,
        source: Four<'py>,
        file: &Obj<'py>,
        size: u64,
        done: &Obj<'py>,
    ) -> PyResult<()> {
        let (_, sid, stamp, _) = source;
        self.sent = self.sent.saturating_add(size);
        mcp_save_upload(
            db,
            report,
            file,
            &sid,
            &stamp,
            &self.now.bind(db.py()).call0()?,
            done,
        )
    }
}

#[pyclass]
pub(crate) struct McpResultCopies {
    saved: Py<PyDict>,
    files: Py<PyList>,
    position: usize,
}

#[pymethods]
impl McpResultCopies {
    #[staticmethod]
    pub(crate) fn plan<'py>(
        task: &Obj<'py>,
        step: &Obj<'py>,
        lookup: &Obj<'py>,
        invalid: &Obj<'py>,
        warning: &Obj<'py>,
        now: &Obj<'py>,
        seconds: f64,
    ) -> PyResult<Option<(Obj<'py>, f64, Self)>> {
        let py = task.py();
        if task.getattr("protected")?.is_truthy()? {
            return Ok(None);
        }
        let files = step.call_method1("get", ("files",))?;
        if !files.is_truthy()? {
            return Ok(None);
        }
        let server = match lookup.call1((task, step)) {
            Ok(value) => value,
            Err(error) if error.matches(py, invalid)? => py.None().into_bound(py),
            Err(error) => return Err(error),
        };
        if server.is_none() {
            step.set_item("artifact_store_warning", warning)?;
            return Ok(None);
        }
        let saved = copied_results(
            task.getattr("steps")?.cast()?,
            &step.get_item("sid")?,
            &step.get_item("stamp")?,
        )?;
        let mut deadline = task.getattr("deadline")?.extract::<f64>()?;
        if !task.getattr("part")?.is_none() {
            deadline = deadline.min(task.getattr("part_deadline")?.extract()?);
        }
        let timeout = seconds.min((deadline - now.call0()?.extract::<f64>()?).max(0.));
        let copies = Self {
            saved: saved.unbind(),
            files: files.cast_into::<PyList>()?.unbind(),
            position: 0,
        };
        Ok(Some((server, timeout, copies)))
    }

    fn __iter__(slf: PyRef<'_, Self>) -> PyRef<'_, Self> {
        slf
    }

    pub(crate) fn __next__<'py>(
        &mut self,
        py: Python<'py>,
    ) -> PyResult<Option<(Obj<'py>, Obj<'py>)>> {
        let files = self.files.bind(py);
        while self.position < files.len() {
            let entry = files.get_item(self.position)?;
            self.position += 1;
            let id = entry.call_method1("get", ("aid",))?;
            let key = if id.is_truthy()? {
                id
            } else {
                entry.call_method1("get", ("path",))?
            };
            if let Some(media) = self.saved.bind(py).get_item(&key)? {
                entry.set_item("local_media", media)?;
            } else {
                return Ok(Some((key, entry)));
            }
        }
        Ok(None)
    }

    pub(crate) fn saved(&self, key: &Obj<'_>, entry: &Obj<'_>) -> PyResult<()> {
        self.saved
            .bind(entry.py())
            .set_item(key, entry.get_item("local_media")?)
    }
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    sync::register(m)?;
    m.add_function(wrap_pyfunction!(mcp_publish_copy, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_media_fields, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_media_budget, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_sync_plan, m)?)?;
    m.add_class::<McpUploadBudget>()?;
    m.add_class::<McpResultCopies>()?;
    Ok(())
}
