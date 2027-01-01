//! Рабочие записи, уведомления и выбор времени обзора в часовом поясе владельца.
use super::{Dict, Obj, Task, Value, db};
use crate::agent_json::{json_decode, json_encode};
use crate::directory_replies::reference_timespan;
use crate::directory_requests::reference_period;
use crate::work_items::WorkRecords;
use crate::work_schedule::{work_next_time, work_reminders};
use crate::work_sources::work_topic;
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList};

#[pyfunction]
fn work_encode<'py>(data: &Obj<'py>) -> PyResult<Obj<'py>> {
    let encoded = json_encode(
        data,
        false,
        true,
        false,
        Some((",".to_owned(), ":".to_owned())),
        None,
    )?;
    data.py()
        .import("security")?
        .call_method1("encrypt", (encoded,))
}

#[pyfunction]
fn work_decode<'py>(blob: &Obj<'py>) -> PyResult<Obj<'py>> {
    let py = blob.py();
    let app = py.import("work_notes")?;
    let decoded = py
        .import("security")?
        .call_method1("decrypt", (blob,))
        .and_then(|v| json_decode(&v));
    match decoded {
        Err(err)
            if err.is_instance_of::<PyValueError>(py)
                || err.matches(py, &app.getattr("InvalidToken")?)? =>
        {
            let detail = obj!(py, "code"=>"unreadable", "message"=>"не удалось прочитать запись");
            Err(PyErr::from_value(
                app.call_method1("HTTPException", (409, detail))?,
            ))
        }
        result => result,
    }
}

#[pyfunction]
fn work_local_now<'py>(uid: &Obj<'py>) -> PyResult<Obj<'py>> {
    let py = uid.py();
    let now = py.import("clock")?.call_method0("NOW")?;
    let zone = py.import("media")?.call_method1("user_zone", (uid,))?;
    py.import("datetime")?
        .getattr("datetime")?
        .call_method1("fromtimestamp", (now, zone))
}

#[pyfunction]
#[pyo3(signature=(uid,ident=None))]
fn work_notify(uid: &Obj<'_>, ident: Option<&str>) -> PyResult<()> {
    let py = uid.py();
    let push = py.import("push")?;
    let mut target = "chat?new=1&work=1".to_owned();
    let item = ident.filter(|id| !id.is_empty());
    if let Some(item) = item {
        target.push_str("&item=");
        target.push_str(item);
    }
    let text = obj!(py, "ru"=>"Проверьте рабочие записи", "en"=>"Check your work notes");
    let tag = format!("work-{}", item.unwrap_or("notes"));
    let options = obj!(py,"title"=>push.getattr("STUDIO")?);
    push.call_method("notify_later", (uid, text, target, tag), Some(&options))?;
    Ok(())
}

#[pyfunction]
fn work_store(py: Python<'_>, uid: i64) -> PyResult<WorkRecords> {
    let app = py.import("work_notes")?;
    Ok(WorkRecords::new(
        db(py)?.unbind(),
        uid,
        py.import("clock")?.getattr("NOW")?.unbind(),
        app.getattr("decode")?.unbind(),
        app.getattr("HTTPException")?.unbind(),
    ))
}

#[pyfunction]
fn work_catalogue<'py>(uid: &Obj<'py>) -> PyResult<Dict<'py>> {
    let py = uid.py();
    let app = py.import("work_notes")?;
    let items = app
        .call_method1("store", (uid,))?
        .call_method0("catalogue")?;
    let today = app
        .call_method1("local_now", (uid,))?
        .call_method0("date")?
        .call_method0("isoformat")?;
    Ok(obj!(py,"items"=>items, "today"=>today))
}

#[pyfunction]
fn work_schedule<'py>(uid: &Obj<'py>, hour: &Obj<'py>) -> PyResult<Obj<'py>> {
    let news = uid.py().import("work_news")?;
    news.call_method0("allowed")?;
    news.call_method1("next_time", (uid, hour))
}

#[pyfunction]
#[pyo3(signature=(uid,body,ident=None,event=None))]
fn work_save<'py>(
    uid: &Obj<'py>,
    body: &Obj<'py>,
    ident: Option<&str>,
    event: Option<(String, String)>,
) -> PyResult<Dict<'py>> {
    let py = uid.py();
    let app = py.import("work_notes")?;
    let store = app
        .call_method1("store", (uid,))?
        .cast_into::<WorkRecords>()?;
    store.borrow().save(
        body,
        py.import("chat_projects")?.as_any(),
        &py.import("knowledge_records")?.getattr("document")?,
        &app.getattr("schedule")?,
        &app.getattr("encode")?,
        &py.import("operations")?.getattr("check")?,
        &app.getattr("notify")?,
        ident,
        event,
    )
}

#[pyfunction]
fn web_allowed(py: Python<'_>) -> PyResult<bool> {
    py.import("cleaner_route")?
        .call_method1("web_allowed", (py.None(),))?
        .is_truthy()
}

#[pyfunction]
fn work_require_web(py: Python<'_>) -> PyResult<()> {
    if !web_allowed(py)? {
        let detail = obj!(py, "code"=>"cleaner", "message"=>py.import("cleaner_route")?.getattr("WEB_ONLY")?);
        return Err(PyErr::from_value(
            py.import("work_news")?
                .call_method1("HTTPException", (409, detail))?,
        ));
    }
    Ok(())
}

#[pyfunction]
#[pyo3(signature=(uid,hour,*,tomorrow=false))]
fn work_next_review<'py>(uid: &Obj<'py>, hour: u8, tomorrow: bool) -> PyResult<Obj<'py>> {
    let now = uid
        .py()
        .import("work_notes")?
        .call_method1("local_now", (uid,))?;
    work_next_time(&now, hour, tomorrow)
}

#[pyfunction]
fn work_search_topic(query: Value) -> Task {
    Task::new(move |io| async move {
        io.wait(|py| {
            py.import("work_news")?.call_method0("allowed")?;
            let args = json_encode(
                obj!(py,"query"=>query).as_any(),
                true,
                true,
                false,
                None,
                None,
            )?;
            let settings = obj!(py,"web_on"=>wrap_pyfunction!(web_allowed,py)?);
            py.import("web")?.call_method(
                "call",
                ("web_search", args, py.None(), PyList::new(py, ["search"])?),
                Some(&settings),
            )
        })
        .await
    })
}

#[pyfunction]
fn work_topic_stories(topic: String) -> Task {
    Task::new(move |io| async move {
        let result = io
            .wait(|py| {
                py.import("work_news")?
                    .call_method1("search_topic", (&topic,))
            })
            .await?;
        Python::attach(|py| {
            use pyo3::IntoPyObjectExt;
            work_topic(result.bind(py), &topic)?.into_py_any(py)
        })
    })
}

#[pyfunction]
fn work_send_reminders(py: Python<'_>) -> PyResult<()> {
    let app = py.import("work_notes")?;
    work_reminders(
        &db(py)?,
        &app.getattr("local_now")?,
        &app.getattr("decode")?,
        &py.import("operations")?.getattr("check")?,
        &app.getattr("notify")?,
        &py.import("work_news")?.getattr("HTTPException")?,
    )
}

#[pyfunction]
fn reference_require_period(q: &Obj<'_>) -> PyResult<()> {
    if !reference_period(&q.getattr("start")?, &q.getattr("end")?)? {
        q.py()
            .import("reference_tools")?
            .call_method1("error", ("Укажите период до года",))?;
    }
    Ok(())
}

#[pyfunction]
fn today<'py>(uid: &Obj<'py>) -> PyResult<Obj<'py>> {
    work_local_now(uid)?.call_method0("date")
}

#[pyfunction]
fn reference_set_period(action: &str, q: &Obj<'_>, uid: &Obj<'_>) -> PyResult<()> {
    let py = uid.py();
    let date = py
        .import("functools")?
        .call_method1("partial", (wrap_pyfunction!(today, py)?, uid))?;
    match reference_timespan(action, q, &date) {
        Err(err) if err.is_instance_of::<PyValueError>(py) => {
            py.import("reference_tools")?
                .call_method1("error", (err.value(py).str()?,))?;
            Ok(())
        }
        result => result,
    }
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(work_encode, m)?)?;
    m.add_function(wrap_pyfunction!(work_decode, m)?)?;
    m.add_function(wrap_pyfunction!(work_local_now, m)?)?;
    m.add_function(wrap_pyfunction!(work_notify, m)?)?;
    m.add_function(wrap_pyfunction!(work_store, m)?)?;
    m.add_function(wrap_pyfunction!(work_catalogue, m)?)?;
    m.add_function(wrap_pyfunction!(work_schedule, m)?)?;
    m.add_function(wrap_pyfunction!(work_save, m)?)?;
    m.add_function(wrap_pyfunction!(work_require_web, m)?)?;
    m.add_function(wrap_pyfunction!(work_next_review, m)?)?;
    m.add_function(wrap_pyfunction!(work_search_topic, m)?)?;
    m.add_function(wrap_pyfunction!(work_topic_stories, m)?)?;
    m.add_function(wrap_pyfunction!(work_send_reminders, m)?)?;
    m.add_function(wrap_pyfunction!(reference_require_period, m)?)?;
    m.add_function(wrap_pyfunction!(reference_set_period, m)?)
}
