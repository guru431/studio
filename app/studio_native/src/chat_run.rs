//! Жизненный цикл потока ответа. После отмены или ошибки пишем итог,
//! освобождаем только свою запись в STREAMS и завершаем очередь SSE.
use crate::async_task::{Io, Task, Value};
use crate::chat_execution::log;
use crate::dialog_delivery::{turn_cancelled, turn_dispatch_result};
use crate::dialog_event_rules::dialog_gateway_message;
use crate::sqlite::Obj;
use crate::stream_delivery::stream_notes;
use pyo3::IntoPyObjectExt;
use pyo3::exceptions::PyException;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PySlice, PyTuple};

type Reply = PyResult<Value>;

/// Каталоги и файлы доступны до первого запроса к модели. Через Cleaner
/// инструменты чата не передают файлы на MCP даже при согласии пользователя.
async fn discover(io: &Io, task: &Value, tools: &Value) -> PyResult<()> {
    io.wait(|py| tools.bind(py).call_method0("discover"))
        .await?;
    let routed = Python::attach(|py| -> PyResult<bool> {
        let task = task.bind(py);
        let tools = tools.bind(py);
        task.setattr(
            "tools",
            tools.call_method1("adopt_search", (task.getattr("tools")?,))?,
        )?;
        let empty = PyTuple::empty(py);
        stream_notes(
            task,
            &tools.getattr("failed")?,
            &tools.getattr("notes")?,
            empty.as_any(),
        )?;
        let conn = task.getattr("conn")?;
        Ok(!conn.is_none() && conn.getattr("routed")?.is_truthy()?)
    })?;
    let sync = if routed {
        None
    } else {
        Some(
            io.wait(|py| {
                py.import("mcp_files")?
                    .call_method1("sync", (task, tools.getattr(py, "found")?))
            })
            .await?,
        )
    };
    Python::attach(|py| {
        let task = task.bind(py);
        let empty = PyTuple::empty(py);
        let notes = if let Some(sync) = sync {
            let item = sync.bind(py);
            stream_notes(task, empty.as_any(), empty.as_any(), &item.get_item(1)?)?;
            item.get_item(0)?
        } else {
            PyList::empty(py).into_any()
        };
        let rules = py
            .import("chat_system")?
            .call_method1("mcp_block", (tools.getattr(py, "instructions")?, notes))?;
        task.setattr("mcp_rules", rules)
    })
}

#[pyfunction]
pub(crate) fn chat_read_answer(task: Value) -> Task {
    Task::new(move |io| async move {
        let (tools, blocked, cleaner) = Python::attach(|py| -> PyResult<_> {
            let task = task.bind(py);
            let uid = task.getattr("user_id")?;
            let chat = task.getattr("chat_id")?;
            let conn = task.getattr("conn")?;
            let options = obj!(py, "explicit"=>task.getattr("mcp_explicit")?, "conn"=>&conn, "model"=>task.getattr("model")?);
            let tools = py.import("mcp_client")?.call_method(
                "Tools",
                (&uid, &chat, task.getattr("mcp_ids")?),
                Some(&options),
            )?;
            task.setattr("mcp", &tools)?;
            let policy = py.import("protected_policy")?;
            let protected = policy.call_method1("dialog", (&uid, &chat))?.is_truthy()?;
            task.setattr("protected", protected)?;
            if protected {
                if !conn.is_none()
                    && !policy
                        .call_method1("api_model_trusted", (&conn,))?
                        .is_truthy()?
                {
                    return Ok((
                        tools.unbind(),
                        Some(py.import("chat_limits")?.getattr("PROTECTED_OUT")?.unbind()),
                        false,
                    ));
                }
                task.setattr("tools", PyList::empty(py))?;
            }
            Ok((
                tools.unbind(),
                None,
                !conn.is_none() && conn.getattr("cleaner")?.is_truthy()?,
            ))
        })?;
        if let Some(error) = blocked {
            return Ok(error);
        }
        let answer = async {
            if !cleaner {
                discover(&io, &task, &tools).await?;
            }
            io.wait(|py| task.bind(py).call_method0("_read_model"))
                .await
        }
        .await;
        // Закрытие сессий обязательно и при CancelledError.
        io.wait(|py| {
            let task = task.bind(py);
            if !task.getattr("mcp_model_sid")?.is_none() {
                task.call_method1("_recovery", (py.None(),))?;
            }
            tools.bind(py).call_method0("close")
        })
        .await?;
        Python::attach(|py| match answer {
            Err(err) if err.is_instance(py, &py.import("fastapi")?.getattr("HTTPException")?) => {
                dialog_gateway_message(&err.value(py).getattr("detail")?)?.into_py_any(py)
            }
            other => other,
        })
    })
}

async fn read(io: &Io, task: &Value) -> Reply {
    let prepare = Python::attach(|py| -> PyResult<_> {
        let task = task.bind(py);
        Ok(if task.getattr("scans")?.is_truthy()? {
            Some("_await_scans")
        } else if task.getattr("search")?.is_truthy()? {
            Some("_context")
        } else {
            None
        })
    })?;
    if let Some(method) = prepare {
        let words = io.wait(|py| task.bind(py).call_method0(method)).await?;
        if !Python::attach(|py| words.is_none(py)) {
            return Ok(words);
        }
    }
    io.wait(|py| task.bind(py).call_method0("_read")).await
}

struct End {
    status: &'static str,
    error: Value,
    thought: Value,
    seconds: Value,
    metrics: Py<PyDict>,
}

fn service_error(py: Python<'_>, error: &PyErr) -> Reply {
    format!("сбой службы: {}", error.get_type(py).name()?).into_py_any(py)
}

impl End {
    fn new(task: &Obj<'_>, reply: Reply) -> PyResult<Self> {
        let py = task.py();
        let (status, error) = match reply {
            Ok(words) => (if words.is_none(py) { "done" } else { "error" }, words),
            Err(err) if err.is_instance(py, &py.import("asyncio")?.getattr("CancelledError")?) => {
                let (status, words) = turn_cancelled(
                    task.getattr("shutdown")?.is_truthy()?,
                    task.getattr("gave_up")?.is_truthy()?,
                    py.import("chat_limits")?.getattr("GAVE_UP")?,
                );
                (status, words.map_or_else(|| py.None(), Bound::unbind))
            }
            Err(err) if err.is_instance_of::<PyException>(py) => {
                ("error", service_error(py, &err)?)
            }
            Err(err) => return Err(err),
        };
        task.setattr("card_wait", py.None())?;
        let (thought, seconds) = task.call_method0("thought_out")?.extract()?;
        let metrics = task.call_method0("metrics")?.cast_into()?.unbind();
        Ok(Self {
            status,
            error,
            thought,
            seconds,
            metrics,
        })
    }

    fn fields<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyDict>> {
        let fields = self.metrics.bind(py).copy()?;
        fields.set_item("error", &self.error)?;
        Ok(fields)
    }

    async fn save(&mut self, io: &Io, task: &Value) -> PyResult<()> {
        let result = io
            .wait(|py| {
                let task = task.bind(py);
                let mut content = task.getattr("content")?;
                if task.getattr("shutdown")?.is_truthy()? {
                    content = content.add(py.import("chat_limits")?.getattr("INTERRUPTED")?)?;
                }
                let args = (
                    task.getattr("user_id")?,
                    task.getattr("message_id")?,
                    task.getattr("chat_id")?,
                    content,
                    self.status,
                    &self.thought,
                    &self.seconds,
                );
                py.import("chat_records")?.call_method(
                    "_finish_answer",
                    args,
                    Some(&self.fields(py)?),
                )
            })
            .await;
        Python::attach(|py| {
            let task = task.bind(py);
            let finished = match result {
                Ok(value) => value.into_bound(py),
                // Не удалось записать вложение. Сохраняем хотя бы текст и ошибку.
                Err(err)
                    if err.is_instance(py, &py.import("fastapi")?.getattr("HTTPException")?) =>
                {
                    let detail = err.value(py).getattr("detail")?;
                    let storage = py.import("chat_limits")?.getattr("STORAGE")?;
                    self.error = if let Ok(data) = detail.cast::<PyDict>() {
                        data.get_item("message")?.unwrap_or(storage)
                    } else {
                        storage
                    }
                    .unbind();
                    self.status = "error";
                    let args = (
                        task.getattr("message_id")?,
                        task.getattr("chat_id")?,
                        task.getattr("content")?,
                        self.status,
                        &self.thought,
                        &self.seconds,
                    );
                    py.import("chat_records")?.call_method(
                        "_finish",
                        args,
                        Some(&self.fields(py)?),
                    )?
                }
                Err(err) => return Err(err),
            };
            if finished.is_truthy()?
                && self.status != "stopped"
                && !task.getattr("shutdown")?.is_truthy()?
                && !task.getattr("paused")?.is_truthy()?
            {
                py.import("chat_context")?
                    .call_method1("_answered", (task, self.status))?;
            }
            Ok(())
        })
    }

    fn deliver(mut self, task: &Obj<'_>, saved: PyResult<()>) -> Reply {
        let py = task.py();
        let limits = py.import("chat_limits")?;
        let streams = limits.getattr("STREAMS")?;
        let mid = task.getattr("message_id")?;
        if streams.call_method1("get", (&mid,))?.is(task) {
            streams.del_item(&mid)?;
        }
        if let Err(err) = saved {
            if !err.is_instance_of::<PyException>(py) {
                return Err(err);
            }
            self.status = "error";
            self.error = service_error(py, &err)?;
            let prefix = PySlice::new(py, 0, 8, 1);
            limits.getattr("log")?.call_method1(
                "warning",
                (
                    "чат %s: ответ %s — итог не записан (%s)",
                    task.getattr("chat_id")?.get_item(&prefix)?,
                    mid.get_item(prefix)?,
                    err.get_type(py).name()?,
                ),
            )?;
        }
        log(
            task,
            &limits,
            "чат %s: ответ %s — %s",
            Some(self.status.into_bound_py_any(py)?),
        )?;
        let event = turn_dispatch_result(
            self.status,
            self.error.bind(py),
            self.seconds.bind(py),
            self.metrics.bind(py),
        )?;
        task.call_method1("put", event)?;
        Ok(py.None())
    }
}

#[pyfunction]
pub(crate) fn chat_run_stream(task: Value) -> Task {
    Task::new(move |io| async move {
        let pings = Python::attach(|py| {
            py.import("asyncio")?
                .call_method1("create_task", (task.bind(py).call_method0("_pings")?,))
                .map(Bound::unbind)
        })?;
        let answer = read(&io, &task).await;
        let mut end = Python::attach(|py| {
            pings.call_method0(py, "cancel")?;
            End::new(task.bind(py), answer)
        })?;
        let saved = end.save(&io, &task).await;
        Python::attach(|py| end.deliver(task.bind(py), saved))
    })
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(chat_read_answer, m)?)?;
    m.add_function(wrap_pyfunction!(chat_run_stream, m)?)?;
    Ok(())
}
