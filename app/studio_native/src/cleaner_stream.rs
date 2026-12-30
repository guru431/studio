//! Ответы личного подключения Cleaner и граница между удалённой сессией и локальной записью.
use crate::async_task::{Io, Task, Value};
use crate::cleaner_context::cleaner_redaction;
use crate::cleaner_data::{
    cleaner_event, cleaner_payload, cleaner_text_messages, cleaner_translation,
};
use crate::cleaner_gateway::{cleaner_events_url, cleaner_prepare_preview};
use crate::cleaner_store::{cleaner_commit_personal, cleaner_context_existing};
use crate::sqlite::Obj;
use pyo3::IntoPyObjectExt;
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyString};

type Pair<'py> = (Obj<'py>, Obj<'py>);
type Triple<'py> = (Obj<'py>, Obj<'py>, Obj<'py>);
type Context<'py> = (Option<Obj<'py>>, Option<Pair<'py>>);
type Event<'py> = (Obj<'py>, Bound<'py, PyDict>);

#[pyfunction]
pub(crate) fn cleaner_personal_start<'py>(
    db: &Obj<'py>,
    key: Triple<'py>,
    conn: &Obj<'py>,
    connections: &Obj<'py>,
    decrypt: &Obj<'py>,
) -> PyResult<Context<'py>> {
    let py = db.py();
    let token = connections.call_method1("token", (conn,))?;
    let existing = cleaner_context_existing(
        db,
        key,
        &conn.getattr("base_url")?,
        &token,
        decrypt,
        py.None().bind(py),
    )?;
    if existing.is_some() {
        return Ok((existing, None));
    }
    Ok((
        None,
        Some((connections.call_method1("snapshot", (conn,))?, token)),
    ))
}

#[pyfunction]
pub(crate) fn cleaner_personal_finish<'py>(
    db: &Obj<'py>,
    key: Triple<'py>,
    conn: &Obj<'py>,
    created: &Obj<'py>,
    source: Pair<'py>,
    make_id: &Obj<'py>,
    handlers: Triple<'py>,
) -> PyResult<Obj<'py>> {
    let remote = created.call_method1("get", ("id",))?;
    if !remote.is_instance_of::<PyString>() || !remote.call_method0("isalnum")?.is_truthy()? {
        return Err(PyValueError::new_err((
            "Cleaner вернул неверный идентификатор контекста",
            502,
        )));
    }
    let record = (make_id.call0()?.getattr("hex")?, remote.clone());
    if !cleaner_commit_personal(db, key, conn, record, source, handlers)? {
        return Err(PyValueError::new_err((
            "Запись или подключение изменились: запустите заново",
            409,
        )));
    }
    Ok(remote)
}

#[pyclass(module = "studio_native._core")]
pub(crate) struct CleanerEvents {
    #[pyo3(get)]
    url: String,
    stop: String,
    kind: Py<PyAny>,
    #[pyo3(get)]
    pub(crate) done: bool,
}

#[pymethods]
impl CleanerEvents {
    #[new]
    pub(crate) fn new<'py>(
        conn: &Obj<'py>,
        remote: &Obj<'py>,
        answer: &Obj<'py>,
    ) -> PyResult<Self> {
        let Some((id, url)) = cleaner_events_url(conn, remote, answer)? else {
            return Err(PyValueError::new_err("Cleaner вернул неверный ответ"));
        };
        Ok(Self {
            url,
            stop: format!("/chats/{remote}/answers/{id}/stop"),
            kind: PyString::new(conn.py(), "").into_any().unbind(),
            done: false,
        })
    }

    pub(crate) fn feed<'py>(
        &mut self,
        line: &Bound<'py, PyString>,
    ) -> PyResult<Option<Event<'py>>> {
        let (kind, data) = cleaner_event(self.kind.bind(line.py()), line, 24_000_000)?;
        self.kind = kind.clone().unbind();
        let Some(data) = data else { return Ok(None) };
        self.done |= kind.eq("done")?;
        Ok(Some((kind, data)))
    }

    #[getter]
    fn stop_path(&self) -> Option<&str> {
        (!self.done).then_some(self.stop.as_str())
    }
}

#[pyclass(module = "studio_native._core")]
struct CleanerTranslation {
    #[pyo3(get)]
    answer: Py<PyAny>,
    on_text: Py<PyAny>,
    refused: Py<PyAny>,
}

#[pymethods]
impl CleanerTranslation {
    #[new]
    fn new(shown: &Obj<'_>, on_text: Py<PyAny>, refused: &Obj<'_>) -> PyResult<Self> {
        if !shown.get_item("deliverable")?.is_truthy()? {
            return Err(PyErr::from_value(
                refused.call1(("Cleaner заблокировал перевод по политике данных",))?,
            ));
        }
        Ok(Self {
            answer: PyString::new(shown.py(), "").into_any().unbind(),
            on_text,
            refused: refused.clone().unbind(),
        })
    }

    fn receive<'py>(&mut self, kind: &Obj<'py>, data: &Bound<'py, PyDict>) -> PyResult<()> {
        let py = data.py();
        let (text, error) = cleaner_translation(kind, data)?;
        // A failed final event can contain the most recent partial translation.
        if let Some(text) = text {
            self.answer = text.unbind();
            self.on_text.bind(py).call1((self.answer.bind(py),))?;
        }
        if let Some(error) = error {
            return Err(PyErr::from_value(self.refused.bind(py).call1((error,))?));
        }
        Ok(())
    }
}

#[pyclass(module = "studio_native._core")]
struct CleanerRedaction {
    job: Py<PyAny>,
    deadline: f64,
    remote: String,
}

#[pymethods]
impl CleanerRedaction {
    #[new]
    fn new(result: &Obj<'_>, remote: String, now: &Obj<'_>) -> PyResult<Self> {
        let job = result.call_method1("get", ("item_id",))?.unbind();
        Ok(Self {
            job,
            deadline: now.call0()?.extract::<f64>()? + 180.,
            remote,
        })
    }

    fn advance<'py>(
        &self,
        result: &Bound<'py, PyDict>,
        now: &Obj<'py>,
    ) -> PyResult<(Option<String>, Option<Obj<'py>>)> {
        let job = self.job.bind(result.py());
        let (action, text) = cleaner_redaction(result, job, self.deadline, now)?;
        let error = match action {
            "done" => return Ok((None, text)),
            "wait" => return Ok((Some(format!("/chats/{}/items/{job}", self.remote)), None)),
            "invalid" => ("Cleaner вернул неверный идентификатор задания", 502),
            "timeout" => ("Cleaner ещё обрабатывает текст: повторите позже", 409),
            _ => (
                "Cleaner не разрешил выдачу текста: проверьте политики и распознавание",
                409,
            ),
        };
        Err(PyValueError::new_err(error))
    }
}

async fn context(io: &Io, conn: &Value, resource: &Value, item: &Value) -> PyResult<Value> {
    io.wait(|py| {
        py.import("cleaner_client")?
            .call_method1("context", (conn, resource, item))
    })
    .await
}

fn checked<T>(app: &Bound<'_, PyModule>, result: PyResult<T>) -> PyResult<T> {
    let py = app.py();
    match result {
        Err(e) if e.is_instance_of::<PyValueError>(py) => {
            let args = e
                .value(py)
                .getattr("args")?
                .cast_into::<pyo3::types::PyTuple>()?;
            Err(PyErr::from_value(app.call_method1("refused", args)?))
        }
        other => other,
    }
}

#[pyfunction]
fn cleaner_prepare(
    conn: Value,
    resource: Value,
    item: Value,
    model: Value,
    messages: Value,
    rules: Value,
    local: bool,
) -> Task {
    Task::new(move |io| async move {
        Python::attach(|py| {
            if !conn.bind(py).getattr("cleaner")?.is_truthy()?
                || !cleaner_text_messages(messages.bind(py))?
            {
                let words = "Через Cleaner можно отправить текст и распознанные документы; изображения не передаются";
                return Err(PyErr::from_value(
                    py.import("cleaner_client")?
                        .call_method1("refused", (words,))?,
                ));
            }
            Ok(())
        })?;
        let remote = context(&io, &conn, &resource, &item).await?;
        let snap = Python::attach(|py| {
            py.import("connections")?
                .call_method1("snapshot", (&conn,))
                .map(Bound::unbind)
        })?;
        let shown = io
            .wait(|py| {
                let path = if local { "local-requests" } else { "requests" };
                let path = format!("/chats/{}/{path}", remote.bind(py));
                let payload =
                    cleaner_payload(model.bind(py), messages.bind(py), rules.bind(py), local)?;
                py.import("cleaner_client")?.call_method(
                    "call",
                    (&conn, "POST", path),
                    Some(&obj!(py, "json"=>payload)),
                )
            })
            .await?;
        Python::attach(|py| {
            let app = py.import("cleaner_client")?;
            let fields = (
                item.into_bound(py),
                snap.into_bound(py),
                model.into_bound(py),
                messages.into_bound(py),
                remote.into_bound(py),
            );
            let hooks = (
                app.getattr("connections")?.getattr("snapshot")?,
                app.getattr("Preview")?,
                app.getattr("clock")?.getattr("NOW")?,
                app.getattr("TICKET_SECONDS")?.extract()?,
            );
            checked(
                &app,
                cleaner_prepare_preview(
                    conn.bind(py),
                    shown.bind(py).cast()?,
                    local,
                    fields,
                    hooks,
                ),
            )?
            .into_py_any(py)
        })
    })
}

#[pyfunction]
fn cleaner_redact(conn: Value, resource: Value, item: Value, text: Value) -> Task {
    Task::new(move |io| async move {
        let remote = context(&io, &conn, &resource, &item).await?;
        let mut reply = io
            .wait(|py| {
                let path = format!("/chats/{}/texts", remote.bind(py));
                let fields = obj!(py, "text"=>text, "wait"=>60);
                py.import("cleaner_client")?.call_method(
                    "call",
                    (&conn, "POST", path),
                    Some(&obj!(py, "json"=>fields)),
                )
            })
            .await?;
        let job = Python::attach(|py| {
            CleanerRedaction::new(
                reply.bind(py),
                remote.extract(py)?,
                &py.import("clock")?.getattr("NOW")?,
            )
        })?;
        loop {
            let (path, text) = Python::attach(|py| {
                let app = py.import("cleaner_client")?;
                let progress = job.advance(
                    reply.bind(py).cast()?,
                    &app.getattr("clock")?.getattr("NOW")?,
                );
                checked(&app, progress).map(|(path, text)| (path, text.map(Bound::unbind)))
            })?;
            let Some(path) = path else {
                return Ok(text.unwrap_or_else(|| Python::attach(|py| py.None())));
            };
            io.wait(|py| py.import("clock")?.call_method1("SLEEP", (0.5,)))
                .await?;
            reply = io
                .wait(|py| {
                    py.import("cleaner_client")?
                        .call_method1("call", (&conn, "GET", path))
                })
                .await?;
        }
    })
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(cleaner_prepare, m)?)?;
    m.add_function(wrap_pyfunction!(cleaner_redact, m)?)?;
    m.add_class::<CleanerEvents>()?;
    m.add_class::<CleanerTranslation>()?;
    m.add_class::<CleanerRedaction>()?;
    m.add_function(wrap_pyfunction!(cleaner_personal_start, m)?)?;
    m.add_function(wrap_pyfunction!(cleaner_personal_finish, m)?)?;
    Ok(())
}
