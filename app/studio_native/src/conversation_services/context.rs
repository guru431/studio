//! Расчёт контекста с учётом получателя, вложений и доступных инструментов.
//! Оценка не запускает индексацию знаний и не отправляет сообщения модели.
use super::db;
use crate::async_task::{Task, Value};
use crate::chat_submission::rejected;
use crate::dialog_messages::dialog_recover_streams;
use crate::dialog_preferences::dialog_model_admit;
use crate::dialog_queries_live::{dialog_estimate_context, dialog_estimate_uploads};
use crate::dialog_turns::turn_history_policy;
use crate::sqlite::Obj;
use crate::turn_start::turn_web_consent;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PyString};

#[pyfunction]
pub(crate) fn chat_estimate(user: Value, row: Value, body: Value) -> Task {
    Task::new(move |io| async move {
        let (conn, model, atts) = Python::attach(|py| -> PyResult<_> {
            let item = row.bind(py);
            let conn = py
                .import("chat_records")?
                .call_method1("_chat_connection", (&user, item.get_item("connection_id")?))?;
            let model = item.get_item("model")?;
            let model = if model.is_truthy()? {
                model
            } else {
                PyString::new(py, "").into_any()
            };
            // Уже отправленное или удалённое вложение поля ввода пропускаем.
            let atts = dialog_estimate_uploads(
                &db(py)?,
                user.bind(py),
                &body.bind(py).getattr("attachment_ids")?,
            )?;
            Ok((conn.unbind(), model.unbind(), atts.unbind()))
        })?;
        let mut limit = if Python::attach(|py| conn.is_none(py)) {
            Python::attach(|py| py.None())
        } else {
            io.wait(|py| {
                py.import("chat_context")?
                    .call_method1("model_window", (&conn, &model))
            })
            .await?
        };
        let sid = Python::attach(|py| row.bind(py).get_item("mcp_model_sid").map(Bound::unbind))?;
        if !Python::attach(|py| sid.is_none(py)) {
            limit = io
                .wait(|py| {
                    py.import("mcp_sections")?
                        .call_method1("chat_model_window", (&user, sid, &model))
                })
                .await?;
        }
        let (rate, tools) = Python::attach(|py| -> PyResult<_> {
            let conn = conn.bind(py);
            let rate = py
                .import("chat_core")?
                .call_method1("ratio", (conn, &model))?
                .extract()?;
            let tools = !conn.is_none()
                && conn.getattr("proxied")?.is_truthy()?
                && !conn.getattr("cleaner")?.is_truthy()?;
            Ok((rate, tools))
        })?;
        let specs = if tools {
            io.wait(|py| {
                let args = (&user, &row, &conn, &model, body.getattr(py, "text")?, &atts);
                py.import("chat_context")?.call_method1("_turn_specs", args)
            })
            .await?
        } else {
            Python::attach(|py| PyList::empty(py).into_any().unbind())
        };
        Python::attach(|py| {
            let app = py.import("chat_summary")?;
            let core = app.getattr("chat_core")?;
            let snapshot = (
                user.into_bound(py),
                row.into_bound(py),
                body.into_bound(py),
                atts.into_bound(py),
            );
            let target = (conn.into_bound(py), model.into_bound(py));
            let settings = (
                app.getattr("profiles")?.getattr("DEFAULT_MAX_IMAGES")?,
                app.getattr("chat_limits")?.getattr("EXCERPT_GUESS")?,
            );
            let modules = (
                core.clone(),
                app.getattr("chat_context")?,
                app.getattr("knowledge")?,
                app.getattr("chat_skills")?,
            );
            let handlers = (
                app.getattr("chat_system")?.getattr("base")?,
                core.getattr("_role")?,
                core.getattr("_max_images")?,
            );
            let window = (limit.into_bound(py), rate, specs.into_bound(py));
            Ok(
                dialog_estimate_context(snapshot, target, window, settings, modules, handlers)?
                    .into_any()
                    .unbind(),
            )
        })
    })
}

#[pyfunction]
fn chat_check_history(tool: &Obj<'_>, history: &Bound<'_, PyDict>) -> PyResult<()> {
    let py = tool.py();
    let accepts = py
        .import("mcp_sections")?
        .call_method1("chat_attachments", (tool,))?
        .extract()?;
    let client = py.import("mcp_client")?;
    match turn_history_policy(history, accepts)? {
        Some("attachments") => Err(PyErr::from_value(client.call_method1(
            "refused",
            ("Этот инструмент MCP не принимает вложения диалога",),
        )?)),
        Some("cleaner") => Err(PyErr::from_value(client.call_method1(
            "refused",
            (
                "Вложения, защищённые Cleaner, нельзя передавать через MCP",
                "cleaner_forced",
            ),
        )?)),
        _ => Ok(()),
    }
}

#[pyfunction]
pub(crate) fn chat_check_web<'py>(
    chat: &Obj<'py>,
    row: &Obj<'py>,
    confirmed: bool,
    now: &Obj<'py>,
    kinds: &Obj<'py>,
    ids: &Obj<'py>,
) -> PyResult<()> {
    let py = chat.py();
    let app = py.import("chat_records")?;
    let tools = (kinds.clone(), ids.clone());
    if !turn_web_consent(
        &db(py)?,
        chat,
        row,
        confirmed,
        now,
        tools,
        &app.getattr("_needs_web_consent")?,
    )? {
        let message = if ids.is_truthy()? {
            "Запросы из расшифровки могут уйти на MCP-серверы — подтвердите"
        } else {
            "Запросы, составленные из расшифровки, могут уйти во внешний поиск — подтвердите"
        };
        return Err(rejected(&app, 409, "external_web", message)?);
    }
    Ok(())
}

#[pyfunction]
pub(crate) fn chat_admit_target<'py>(
    user: &Obj<'py>,
    conn: &Obj<'py>,
    model: &Obj<'py>,
    ids: &Obj<'py>,
) -> PyResult<()> {
    let py = user.py();
    let app = py.import("chat_records")?;
    let handlers = (
        app.getattr("connections")?.getattr("dropped")?,
        app.getattr("mcp_client")?,
        app.getattr("cleaner_route")?.getattr("refuse_forced")?,
        app.getattr("_chat_pair")?,
    );
    if !dialog_model_admit(user, conn, model, ids, handlers)? {
        return Err(rejected(
            &app,
            409,
            "server",
            app.getattr("sections")?.call_method1("unlisted", (conn,))?,
        )?);
    }
    Ok(())
}

#[pyfunction]
fn chat_recover_answers(py: Python<'_>) -> PyResult<()> {
    let app = py.import("chat_records")?;
    let count = dialog_recover_streams(&db(py)?, &app.getattr("INTERRUPTED")?)?;
    if count != 0 {
        app.getattr("log")?
            .call_method1("warning", ("чат: %d ответов прервано перезапуском", count))?;
    }
    Ok(())
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(chat_estimate, m)?)?;
    m.add_function(wrap_pyfunction!(chat_check_history, m)?)?;
    m.add_function(wrap_pyfunction!(chat_check_web, m)?)?;
    m.add_function(wrap_pyfunction!(chat_admit_target, m)?)?;
    m.add_function(wrap_pyfunction!(chat_recover_answers, m)?)?;
    Ok(())
}
