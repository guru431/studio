//! Паузы инструментов и вопросы. Напоминания рассылаются только после
//! завершения транзакции, закрывшей просроченные карточки.
use super::db;
use crate::agent_json::json_decode;
use crate::async_task::Task;
use crate::dialog_messages::dialog_visible;
use crate::dialog_queries_live::{dialog_dispatch_reminders, dialog_expire_pending};
use crate::pending::{pending_step, question_step};
use crate::sqlite::{Obj, write_nested};
use pyo3::exceptions::{PyException, PyValueError};
use pyo3::prelude::*;
use pyo3::types::PyDict;

#[pyfunction]
pub(crate) fn chat_pending_content<'py>(
    row: &Obj<'py>,
    column: &str,
) -> PyResult<Option<Obj<'py>>> {
    let py = row.py();
    let decode = || -> PyResult<_> {
        let data = row.get_item(column)?.call_method1("encode", ("ascii",))?;
        json_decode(&py.import("security")?.call_method1("decrypt", (data,))?)
    };
    match decode() {
        Err(err)
            if err.is_instance_of::<PyValueError>(py)
                || err.is_instance(py, &py.import("chat_pending")?.getattr("InvalidToken")?) =>
        {
            Ok(None)
        }
        result => result.map(Some),
    }
}

#[pyfunction]
pub(crate) fn chat_pending_step<'py>(
    kind: &str,
    view: &Obj<'py>,
    action: Option<&str>,
    answer: &Obj<'py>,
) -> PyResult<Bound<'py, PyDict>> {
    let py = view.py();
    let app = py.import("chat_pending")?;
    let waiting = action.is_none();
    if kind == "ask" {
        let none = py.None().into_bound(py);
        if action == Some("answer") {
            return question_step(view, answer, &none, false);
        }
        let note = if waiting { "UNANSWERED" } else { "NO_ANSWER" };
        return question_step(view, &none, &app.getattr(note)?, waiting);
    }
    let words = if waiting { "NOT_RUN" } else { "REFUSED" };
    pending_step(
        view,
        waiting,
        app.getattr("MEMORY_REFUSED")?.extract()?,
        app.getattr(words)?.cast()?,
    )
}

#[pyfunction]
pub(crate) fn chat_notify_pending(user: &Obj<'_>, chat: &Obj<'_>) -> PyResult<()> {
    let py = chat.py();
    if !dialog_visible(&db(py)?, chat)?.is_none() {
        let push = py.import("push")?;
        let options = obj!(py,"title"=>push.getattr("STUDIO")?,"quiet"=>true,"kind"=>"ask");
        push.call_method(
            "notify_later",
            (
                user,
                push.getattr("DECISION_NOTICE")?,
                format!("chat/{chat}"),
                format!("chat-ask-{chat}"),
            ),
            Some(&options),
        )?;
    }
    Ok(())
}

#[pyfunction]
fn chat_remind(py: Python<'_>) -> PyResult<()> {
    let app = py.import("chat_pending")?;
    let conn = db(py)?;
    let now = py.import("clock")?.call_method0("NOW")?.extract()?;
    let ttl = app.getattr("PENDING_TTL_SEC")?.extract()?;
    write_nested(&conn, || {
        dialog_expire_pending(&conn, now, ttl, &app.getattr("_expire")?)
    })?;
    let timing = (
        now,
        app.getattr("STARTED")?.extract()?,
        app.getattr("REMIND_TIMES")?.extract()?,
    );
    dialog_dispatch_reminders(
        &conn,
        app.getattr("SENT")?.cast()?,
        timing,
        ttl,
        &app.getattr("push")?,
    )
}

#[pyfunction]
fn chat_reminder_loop() -> Task {
    Task::new(move |io| async move {
        loop {
            io.wait(|py| {
                let app = py.import("chat_pending")?;
                app.getattr("clock")?
                    .call_method1("SLEEP", (app.getattr("REMIND_TICK_SEC")?,))
            })
            .await?;
            Python::attach(|py| {
                let app = py.import("chat_pending")?;
                match app.call_method0("remind") {
                    Err(e) if e.is_instance_of::<PyException>(py) => {
                        app.getattr("log")?.call_method1(
                            "warning",
                            ("напоминания чата: сбой (%s)", e.get_type(py).name()?),
                        )?;
                        Ok(())
                    }
                    other => other.map(drop),
                }
            })?;
        }
    })
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(chat_pending_content, m)?)?;
    m.add_function(wrap_pyfunction!(chat_pending_step, m)?)?;
    m.add_function(wrap_pyfunction!(chat_notify_pending, m)?)?;
    m.add_function(wrap_pyfunction!(chat_remind, m)?)?;
    m.add_function(wrap_pyfunction!(chat_reminder_loop, m)?)?;
    Ok(())
}
