//! Очередь вложений хода. Согласие и права проверяются перед чтением, после
//! установления сессии и непосредственно перед каждой отправкой.
use super::{Four, McpUploadBudget, mcp_sync_plan};
use crate::async_task::{Io, Task, Value};
use crate::source_exchange::mcp_upload_target;
use pyo3::IntoPyObjectExt;
use pyo3::exceptions::{PyFileNotFoundError, PyOSError};
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PySlice};

struct Target {
    sid: Value,
    stamp: Value,
    upload: Value,
    transfer: Value,
    named: bool,
    report: Value,
    files: Value,
}

impl Target {
    fn source<'py>(&self, py: Python<'py>, task: &Value) -> Four<'py> {
        (
            task.bind(py).clone(),
            self.sid.bind(py).clone(),
            self.stamp.bind(py).clone(),
            self.upload.bind(py).clone(),
        )
    }

    async fn send(
        &self,
        io: &Io,
        task: &Value,
        session: &Value,
        file: &Value,
        data: &Value,
    ) -> PyResult<Option<Value>> {
        io.wait(|py| session.bind(py).call_method0("ensure"))
            .await?;
        let options = Python::attach(|py| {
            let allowed = py.import("mcp_files")?.getattr("_allowed")?;
            let partial = py.import("functools")?.getattr("partial")?;
            let arg = obj!(py, "file" => file);
            let upload = partial.call(
                (&allowed, task, &self.sid, &self.stamp, &self.upload),
                Some(&arg),
            )?;
            if !upload.call0()?.is_truthy()? {
                self.report.call_method1(py, "skip", (file, "changed"))?;
                return Ok::<_, PyErr>(None);
            }
            let transfer = partial.call(
                (
                    allowed,
                    task,
                    &self.sid,
                    &self.stamp,
                    &self.upload,
                    &self.transfer,
                ),
                Some(&arg),
            )?;
            Ok(Some(obj!(py, "transfer"=>&self.transfer, "allow_upload"=>upload, "allow_transfer"=>transfer).unbind()))
        })?;
        let Some(options) = options else {
            return Ok(None);
        };
        io.wait(|py| {
            let name = if self.named {
                Some(file.bind(py).get_item("name")?)
            } else {
                None
            };
            let mime = file.bind(py).get_item("mime")?;
            py.import("mcp_sections")?.call_method(
                "upload_artifact",
                (session, data, mime, name),
                Some(options.bind(py)),
            )
        })
        .await
        .map(Some)
    }

    async fn sync(
        &self,
        io: &Io,
        task: &Value,
        session: &Value,
        budget: &mut McpUploadBudget,
        steps: &Py<PyList>,
    ) -> PyResult<()> {
        while let Some(file) = Python::attach(|py| {
            let db = py.import("state")?.getattr("DB")?;
            let allowed = py.import("mcp_files")?.getattr("_allowed")?;
            budget
                .next_file(
                    &db,
                    self.report.bind(py),
                    self.files.bind(py),
                    self.source(py, task),
                    &allowed,
                )
                .map(|file| file.map(Bound::unbind))
        })? {
            let read = io
                .wait(|py| {
                    let app = py.import("mcp_files")?;
                    let path = app.getattr("media")?.call_method1(
                        "path",
                        (
                            task.getattr(py, "user_id")?,
                            file.bind(py).get_item("media_id")?,
                        ),
                    )?;
                    let reader = app.getattr("core")?.getattr("dialog_file_read")?;
                    app.getattr("asyncio")?
                        .call_method1("to_thread", (reader, path, py.None()))
                })
                .await;
            let data = Python::attach(|py| {
                let app = py.import("mcp_files")?;
                match read {
                    Err(e)
                        if e.is_instance_of::<PyFileNotFoundError>(py)
                            || e.matches(py, &app.getattr("HTTPException")?)? =>
                    {
                        self.report.call_method1(py, "skip", (&file, "missing"))?;
                        Ok(None)
                    }
                    Err(e) if e.is_instance_of::<PyOSError>(py) => {
                        let words = app.getattr("chat")?.getattr("STORAGE")?;
                        steps.bind(py).append(self.report.call_method1(
                            py,
                            "failed",
                            (&file, words),
                        )?)?;
                        Ok(None)
                    }
                    other => other.map(Some),
                }
            })?;
            let Some(data) = data else { continue };
            let result = self.send(io, task, session, &file, &data).await;
            Python::attach(|py| match result {
                Ok(Some(reply)) => {
                    let db = py.import("state")?.getattr("DB")?;
                    budget.saved(
                        &db,
                        self.report.bind(py),
                        self.source(py, task),
                        file.bind(py),
                        data.bind(py).len()? as u64,
                        reply.bind(py),
                    )
                }
                Ok(None) => Ok(()),
                Err(err)
                    if err.matches(py, &py.import("mcp_files")?.getattr("HTTPException")?)? =>
                {
                    let message = err.value(py).getattr("detail")?.get_item("message")?;
                    steps.bind(py).append(self.report.call_method1(
                        py,
                        "failed",
                        (&file, message),
                    )?)
                }
                Err(err) => Err(err),
            })?;
        }
        Ok(())
    }
}

#[pyfunction]
pub(crate) fn mcp_sync(
    task: Value,
    servers: Value,
    lookups: Four<'_>,
    limits: (f64, u64, f64),
) -> PyResult<Task> {
    let py = lookups.0.py();
    let db = py.import("state")?.getattr("DB")?;
    let plan = mcp_sync_plan(&db, task.bind(py), servers.bind(py), lookups)?;
    let notes = PyList::empty(py).unbind();
    let steps = PyList::empty(py).unbind();
    let Some((targets, (files, row, consent))) = plan else {
        return Ok(Task::new(move |_| async move {
            Python::attach(|py| (notes, steps).into_py_any(py))
        }));
    };
    let mut budget = McpUploadBudget::new(
        py.import("clock")?.getattr("NOW")?,
        limits.0,
        limits.1,
        limits.2,
    )?;
    let targets = targets.extract::<Vec<(Value, Value, Value, u64)>>()?;
    let (files, row, consent) = (
        files.cast_into::<PyList>()?.unbind(),
        row.unbind(),
        consent.cast_into::<PyDict>()?.unbind(),
    );
    Ok(Task::new(move |io| async move {
        for (item, session, found, limit) in targets {
            let target = Python::attach(|py| {
                let app = py.import("mcp_files")?;
                let sections = app.getattr("mcp_sections")?;
                let labels = app.getattr("_UPLOAD_LABELS")?.cast_into::<PyDict>()?;
                let clean = app.getattr("chat_system")?.getattr("clean")?;
                let checks = (
                    app.getattr("mcp_sources")?.getattr("stamp")?,
                    app.getattr("upload_tool")?,
                    app.getattr("access")?.getattr("tool_allowed")?,
                    app.getattr("protected_policy")?,
                );
                let handlers = (
                    sections.getattr("artifact_transfer")?,
                    app.getattr("_blocked")?,
                    clean.clone(),
                    sections.getattr("accepts_name")?,
                );
                let inputs = (
                    files.bind(py).clone(),
                    row.bind(py).clone(),
                    consent.bind(py).clone(),
                );
                let output = (
                    notes.bind(py).clone(),
                    steps.bind(py).clone(),
                    labels.clone(),
                );
                let uid = task.bind(py).getattr("user_id")?;
                let item = item.bind(py);
                let Some((stamp, upload, eligible, transfer, named)) = mcp_upload_target(
                    &uid,
                    item,
                    found.bind(py),
                    inputs,
                    output,
                    checks,
                    handlers,
                )?
                else {
                    return Ok::<_, PyErr>(None);
                };
                let report = app.getattr("core")?.call_method1(
                    "McpFileNotes",
                    (item.get_item("name")?, limit, clean, labels),
                )?;
                Ok(Some(Target {
                    sid: item.get_item("id")?.unbind(),
                    stamp: stamp.unbind(),
                    upload: upload.unbind(),
                    transfer: transfer.unbind(),
                    named,
                    report: report.unbind(),
                    files: eligible.try_iter()?.into_any().unbind(),
                }))
            })?;
            let Some(target) = target else { continue };
            target
                .sync(&io, &task, &session, &mut budget, &steps)
                .await?;
            Python::attach(|py| {
                notes
                    .bind(py)
                    .append(target.report.call_method0(py, "finish")?)?;
                let chat = task
                    .bind(py)
                    .getattr("chat_id")?
                    .get_item(PySlice::new(py, 0, 8, 1))?;
                let given = target.report.getattr(py, "given")?;
                py.import("mcp_files")?.getattr("log")?.call_method1(
                    "info",
                    ("чат %s: MCP %d — файлов %d", chat, target.sid, given),
                )?;
                Ok::<_, PyErr>(())
            })?;
        }
        Python::attach(|py| (notes, steps).into_py_any(py))
    }))
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(mcp_sync, m)?)
}
