//! Ответы личного подключения Cleaner и граница между удалённой сессией и локальной записью.
use crate::cleaner_context::cleaner_redaction;
use crate::cleaner_data::{cleaner_event, cleaner_translation};
use crate::cleaner_gateway::cleaner_events_url;
use crate::cleaner_store::{cleaner_commit_personal, cleaner_context_existing};
use crate::sqlite::Obj;
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyString};

type Pair<'py> = (Obj<'py>, Obj<'py>);
type Triple<'py> = (Obj<'py>, Obj<'py>, Obj<'py>);
type Context<'py> = (Option<Obj<'py>>, Option<Pair<'py>>);
type Event<'py> = (Obj<'py>, Bound<'py, PyDict>);

#[pyfunction]
fn cleaner_personal_start<'py>(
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
fn cleaner_personal_finish<'py>(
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
struct CleanerEvents {
    #[pyo3(get)]
    url: String,
    stop: String,
    kind: Py<PyAny>,
    #[pyo3(get)]
    done: bool,
}

#[pymethods]
impl CleanerEvents {
    #[new]
    fn new<'py>(conn: &Obj<'py>, remote: &Obj<'py>, answer: &Obj<'py>) -> PyResult<Self> {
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

    fn feed<'py>(&mut self, line: &Bound<'py, PyString>) -> PyResult<Option<Event<'py>>> {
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

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_class::<CleanerEvents>()?;
    m.add_class::<CleanerTranslation>()?;
    m.add_class::<CleanerRedaction>()?;
    m.add_function(wrap_pyfunction!(cleaner_personal_start, m)?)?;
    m.add_function(wrap_pyfunction!(cleaner_personal_finish, m)?)?;
    Ok(())
}
