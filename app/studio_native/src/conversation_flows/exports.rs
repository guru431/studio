//! Подготовка выгрузки выбранного фрагмента, полного снимка или архива.
//! Агентская история в режиме выделения проверяется запросом одной записи.
//! Убранные права учитываются и при повторной проверке после сборки файла.
use crate::async_task::{Task, Value};
use crate::dialog_assets::{dialog_archive_plan, dialog_usage};
use crate::dialog_event_rules::dialog_export_error;
use crate::dialog_uploads::dialog_export_file;
use crate::sqlite::Obj;
use pyo3::IntoPyObjectExt;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PyTuple};

fn export_error(py: Python<'_>, error: PyErr) -> PyResult<PyErr> {
    let http = py.import("fastapi")?.getattr("HTTPException")?;
    if error.is_instance(py, &http) {
        if let Some(detail) = dialog_export_error(&error.value(py).getattr("detail")?)? {
            return Ok(PyErr::from_value(http.call1((413, detail))?));
        }
    }
    Ok(error)
}

fn snapshot<'py>(uid: &Obj<'py>, chat: &Obj<'py>) -> PyResult<Obj<'py>> {
    let py = uid.py();
    match py
        .import("chat_shares")?
        .call_method1("regular_snapshot", (uid, chat))
    {
        Ok(pair) => pair.get_item(0),
        Err(error) => Err(export_error(py, error)?),
    }
}

#[pyfunction]
pub(crate) fn chat_export_prepare(
    chat: Value,
    agent: Option<(Value, Value)>,
    body: Value,
    request: Value,
    check: Value,
) -> Task {
    Task::new(move |io| async move {
        let selection =
            Python::attach(|py| body.bind(py).getattr("selection").map(|v| !v.is_none()))?;
        let (section, snapshot) = if let Some((aid, pid)) = agent {
            let title = Python::attach(|py| -> PyResult<_> {
                let code = py.import("claude_code")?;
                code.call_method1("own_agent", (&request, &aid))?;
                code.call_method1("check_pid", (&pid,))?;
                code.call_method1("check_chat", (&chat,))?;
                body.getattr(py, "title")
            })?;
            let result = if selection {
                io.wait(|py| check.bind(py).call0()).await?;
                Python::attach(|py| -> PyResult<_> {
                    Ok(obj!(py,"title"=>title,"messages"=>PyList::empty(py))
                        .into_any()
                        .unbind())
                })?
            } else {
                let result = io
                    .wait(|py| {
                        py.import("chat_shares")?
                            .call_method1("agent_snapshot", (&request, aid, pid, chat, title))
                    })
                    .await;
                match result {
                    Ok(snapshot) => snapshot,
                    Err(error) => return Python::attach(|py| Err(export_error(py, error)?)),
                }
            };
            ("code", result)
        } else {
            let result = Python::attach(|py| {
                let uid = request
                    .bind(py)
                    .getattr("state")?
                    .getattr("user")?
                    .getattr("id")?;
                if !selection {
                    return snapshot(&uid, chat.bind(py)).map(Bound::unbind);
                }
                let api = py.import("chat")?;
                let row = api.call_method1(
                    "unprotected",
                    (api.call_method1("_chat_row", (uid, chat))?,),
                )?;
                let mut title = row.get_item("title")?;
                if !title.is_truthy()? {
                    title = py
                        .import("chat_exports")?
                        .call_method1("word", ("Чат", body.getattr(py, "lang")?))?;
                }
                Ok(obj!(py,"title"=>title,"messages"=>PyList::empty(py))
                    .into_any()
                    .unbind())
            })?;
            ("chat", result)
        };
        io.wait(|py| {
            py.import("chat_exports")?
                .call_method1("_file", (snapshot, body, request, section, check))
        })
        .await
    })
}

#[pyfunction]
fn chat_render_pdf(text: Value, selection: bool) -> Task {
    Task::new(move |io| async move {
        let (cancel, task) = Python::attach(|py| -> PyResult<_> {
            let app = py.import("chat_exports")?;
            let asyncio = py.import("asyncio")?;
            let cancel = py.import("threading")?.call_method0("Event")?;
            let context = app.getattr("_CANCEL_PDF")?;
            let token = context.call_method1("set", (&cancel,))?;
            let task = (|| {
                let options = PyDict::new(py);
                if selection {
                    options.set_item("selection", true)?;
                }
                let job = asyncio.call_method(
                    "to_thread",
                    (app.getattr("render_pdf")?, text),
                    Some(&options),
                )?;
                asyncio.call_method1("create_task", (job,))
            })();
            context.call_method1("reset", (token,))?;
            Ok((cancel.unbind(), task?.unbind()))
        })?;
        let result = io
            .wait(|py| py.import("asyncio")?.call_method1("shield", (&task,)))
            .await;
        if let Err(error) = &result {
            let cancelled = Python::attach(|py| -> PyResult<_> {
                Ok(error.is_instance(py, &py.import("asyncio")?.getattr("CancelledError")?))
            })?;
            if cancelled {
                // Не освобождаем место до остановки конвертера. Сигнал и
                // исходная отмена не зависят от результата фонового процесса.
                io.wait(|py| {
                    cancel.call_method0(py, "set")?;
                    py.import("asyncio")?.call_method1("shield", (task,))
                })
                .await?;
            }
        }
        result
    })
}

#[pyfunction]
fn resolve<'py>(uid: &Obj<'py>, mid: &Obj<'py>) -> PyResult<Option<Obj<'py>>> {
    let py = uid.py();
    let row = dialog_export_file(&py.import("state")?.getattr("DB")?, mid, uid)?;
    if row.is_none() {
        return Ok(None);
    }
    py.import("protected_policy")?
        .call_method1("require_media", (uid, false, mid))?;
    py.get_type::<PyTuple>().call1((row,)).map(Some)
}

#[pyfunction]
fn chat_archive_prepare<'py>(
    uid: &Obj<'py>,
    chat: &Obj<'py>,
    lang: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    let py = uid.py();
    let app = py.import("chat_exports")?;
    let snapshot = snapshot(uid, chat)?;
    let text = app
        .call_method1("markdown", (&snapshot, lang))?
        .call_method1("encode", ("utf-8",))?;
    let resolver = py
        .import("functools")?
        .call_method1("partial", (wrap_pyfunction!(resolve, py)?, uid))?;
    let plan = dialog_archive_plan(
        &py.import("state")?.getattr("DB")?,
        chat,
        uid,
        &text,
        app.getattr("ARCHIVE_MAX")?.extract()?,
        &py.import("protected_policy")?.getattr("require_media")?,
        &resolver,
    )?;
    let Some((local, results)) = plan else {
        return Err(PyErr::from_value(app.call_method1(
            "HTTPException",
            (413, app.getattr("ARCHIVE_BIG")?),
        )?));
    };
    (snapshot.get_item("title")?, text, local, results).into_bound_py_any(py)
}

#[pyfunction]
fn chat_usage_period<'py>(
    uid: &Obj<'py>,
    days: i64,
    by: &str,
    budget: bool,
) -> PyResult<Bound<'py, PyDict>> {
    let py = uid.py();
    let zone = py.import("media")?.call_method1("user_zone", (uid,))?;
    let now = py.import("clock")?.call_method0("NOW")?;
    let datetime = py.import("datetime")?;
    let timestamp = datetime.getattr("datetime")?;
    let today = timestamp
        .call_method1("fromtimestamp", (&now, &zone))?
        .call_method0("date")?;
    let midnight = datetime.getattr("time")?.getattr("min")?;
    // Календарные границы в поясе владельца, включая дни со сменой смещения.
    let day = |offset: i64| {
        let date = today.add(datetime.call_method1("timedelta", (offset,))?)?;
        timestamp
            .call_method1("combine", (date, &midnight, &zone))?
            .call_method0("timestamp")
    };
    let start = day(1 - days)?;
    let interval = if budget {
        Some((day(0)?, day(1)?))
    } else {
        None
    };
    let project = py.import("chat_projects")?;
    let visibility = (
        project.getattr("PROJECTS")?.extract()?,
        project.getattr("VISIBLE")?.extract()?,
    );
    dialog_usage(
        &py.import("state")?.getattr("DB")?,
        uid,
        by,
        &zone,
        (now, start),
        visibility,
        interval,
    )
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(chat_export_prepare, m)?)?;
    m.add_function(wrap_pyfunction!(chat_render_pdf, m)?)?;
    m.add_function(wrap_pyfunction!(chat_archive_prepare, m)?)?;
    m.add_function(wrap_pyfunction!(chat_usage_period, m)?)?;
    Ok(())
}
