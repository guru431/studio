//! Отбор устройств и фоновая отправка. Настройки и видимость читаются
//! до постановки задачи, обе службы получают одинаковый набор пропусков.
use crate::{
    async_task::Value,
    delivery_settings::push_register,
    device_settings::notify_save_preferences,
    device_updates::{notify_live_chat, notify_unsubscribe},
    notice_delivery::notify_channels,
    owner_lists::completed_job_notice,
    sqlite::Obj,
};
use pyo3::prelude::*;
use pyo3::types::PyDict;

fn app(py: Python<'_>) -> PyResult<Bound<'_, PyModule>> {
    py.import("push")
}
fn db(py: Python<'_>) -> PyResult<Obj<'_>> {
    py.import("state")?.getattr("DB")
}

#[pyfunction]
fn notify_schedule(
    py: Python<'_>,
    uid: i64,
    body: Value,
    href: Value,
    tag: Value,
    title: Value,
    policy: (bool, Value, Value),
) -> PyResult<()> {
    let (quiet, kind, skip) = policy;
    let m = app(py)?;
    let muted = m.call_method1("muted", (uid, kind))?;
    let mut omit = skip.bind(py).call_method1("union", (muted,))?;
    if quiet {
        omit = omit.call_method1("union", (m.call_method0("on_screen")?,))?;
    }
    let delivery = notify_channels(uid, body, href, tag, title, omit.unbind());
    let runtime = py.import("asyncio")?.call_method0("get_running_loop")?;
    let task = runtime.call_method1("create_task", (m.call_method1("execute", (delivery,))?,))?;
    let tasks = m.getattr("TASKS")?;
    tasks.call_method1("add", (&task,))?;
    task.call_method1("add_done_callback", (tasks.getattr("discard")?,))?;
    Ok(())
}

#[pyfunction]
fn notify_job_finished<'py>(
    table: &str,
    item: &Obj<'py>,
    tag: &Obj<'py>,
    failed: bool,
) -> PyResult<()> {
    let py = item.py();
    let m = app(py)?;
    let notice = completed_job_notice(
        &db(py)?,
        table,
        item,
        m.getattr("clock")?.call_method0("NOW")?.extract()?,
        (tag.clone(), failed),
        m.getattr("JOB_NOTICES")?.cast()?,
        &m.getattr("unread_scans")?,
    )?;
    if let Some(fields) = notice {
        let options = obj!(py,"title"=>m.getattr("STUDIO")?,"quiet"=>true,"kind"=>"jobs");
        m.call_method("notify_later", fields, Some(&options))?;
    }
    Ok(())
}

#[pyfunction]
fn notify_chat_finished(uid: i64, chat: &Obj<'_>, message: &Obj<'_>, ok: bool) -> PyResult<()> {
    let py = chat.py();
    if notify_live_chat(&db(py)?, chat)?.is_none() {
        return Ok(());
    }
    let m = app(py)?;
    let notice = m.getattr("CHAT_NOTICES")?.get_item(usize::from(!ok))?;
    let options = obj!(py,"title"=>m.getattr("STUDIO")?,"quiet"=>true,"kind"=>"done");
    m.call_method(
        "notify_later",
        (uid, notice, format!("chat/{chat}"), message),
        Some(&options),
    )?;
    Ok(())
}

#[pyfunction]
fn push_change_subscription<'py>(request: &Obj<'py>, body: Option<&Obj<'py>>) -> PyResult<()> {
    let py = request.py();
    let m = app(py)?;
    let state = request.getattr("state")?;
    let uid = state.getattr("user")?.getattr("id")?;
    let digest = state.getattr("digest")?;
    let log = m.getattr("log")?;
    if let Some(body) = body {
        let problem = push_register(
            &db(py)?,
            uid.extract()?,
            &digest,
            body,
            (m.getattr("allowed")?, m.getattr("_keys")?),
            (
                m.getattr("vapid_key")?,
                m.getattr("ntfy")?.getattr("session_lang")?,
                m.getattr("clock")?.getattr("NOW")?,
            ),
        )?;
        if let Some(code) = problem {
            let message = if code == "endpoint" {
                "адрес не известной службы push"
            } else {
                "неверные ключи подписки"
            };
            return Err(PyErr::from_value(m.call_method1(
                "HTTPException",
                (422, obj!(py,"code"=>code,"message"=>message)),
            )?));
        }
        log.call_method1("info", ("пользователь %d: подписка push", uid))?;
    } else {
        let count = notify_unsubscribe(&db(py)?, &digest)?;
        log.call_method1(
            "info",
            ("пользователь %d: подписка push снята (%d)", uid, count),
        )?;
    }
    Ok(())
}

#[pyfunction]
fn notify_update_preferences<'py>(request: &Obj<'py>, body: &Obj<'py>) -> PyResult<Obj<'py>> {
    let py = request.py();
    let m = app(py)?;
    let state = request.getattr("state")?;
    let uid = state.getattr("user")?.getattr("id")?;
    let digest = state.getattr("digest")?;
    notify_save_preferences(&db(py)?, &digest, &uid, body)?;
    m.getattr("log")?.call_method1(
        "info",
        (
            "пользователь %d: настройка уведомлений устройства сохранена",
            &uid,
        ),
    )?;
    m.call_method1("prefs", (uid, digest))
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(notify_schedule, m)?)?;
    m.add_function(wrap_pyfunction!(notify_job_finished, m)?)?;
    m.add_function(wrap_pyfunction!(notify_chat_finished, m)?)?;
    m.add_function(wrap_pyfunction!(push_change_subscription, m)?)?;
    m.add_function(wrap_pyfunction!(notify_update_preferences, m)?)?;
    Ok(())
}
