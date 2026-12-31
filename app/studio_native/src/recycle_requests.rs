//! Подтверждение удаления и учёт хранилища. Состав группы до
//! подтверждения ограничивает повторную выборку после проверки пароля.
use crate::{
    account_changes::account_export_selection,
    async_task::{Task, Value},
    owner_lists::account_history_preview,
    owner_security::{owner_history_result, owner_storage},
    recycle_actions::{recycle_after_confirmation, recycle_complete, recycle_confirmed_group},
    recycle_batch::{recycle_delete_group, recycle_empty, recycle_expire},
    sqlite::Obj,
};
use pyo3::prelude::*;
use pyo3::types::PyDict;

fn db(py: Python<'_>) -> PyResult<Obj<'_>> {
    py.import("state")?.getattr("DB")
}
fn owner<'py>(request: &Obj<'py>) -> PyResult<Obj<'py>> {
    request.getattr("state")?.getattr("user")?.getattr("id")
}
fn execute(py: Python<'_>, task: Task) -> PyResult<Obj<'_>> {
    py.import("studio_native")?.call_method1("execute", (task,))
}

fn confirm<'py>(
    py: Python<'py>,
    request: &Value,
    id: i64,
    body: Option<Value>,
    reason: &str,
) -> PyResult<Obj<'py>> {
    let password = match body {
        Some(input) => input.getattr(py, "password")?,
        None => "".into_pyobject(py)?.into_any().unbind(),
    };
    let digest = request.bind(py).getattr("state")?.getattr("digest")?;
    py.import("auth")?.call_method(
        "confirm_password",
        (id, password, reason),
        Some(&obj!(py,"digest"=>digest)),
    )
}

#[pyfunction]
fn recycle_remove_request(request: Value, name: String, item: Value, body: Option<Value>) -> Task {
    Task::new(move |io| async move {
        let (uid, kind, confirmed) = Python::attach(|py| -> PyResult<_> {
            let trash = py.import("trash")?;
            let uid = owner(request.bind(py))?.extract()?;
            let kind = trash.call_method1("_kind", (&name,))?;
            let members = recycle_confirmed_group(
                &kind,
                uid,
                item.bind(py),
                &trash.getattr("_members")?,
                &trash.getattr("HTTPException")?,
                &trash.getattr("GONE")?,
            )?;
            Ok((uid, kind.unbind(), members.unbind()))
        })?;
        io.wait(|py| confirm(py, &request, uid, body, "удаление записи корзины"))
            .await?;
        let (batch, n) = Python::attach(|py| -> PyResult<_> {
            let trash = py.import("trash")?;
            let ids = recycle_after_confirmation(
                kind.bind(py),
                uid,
                item.bind(py),
                confirmed.bind(py),
                &trash.getattr("operations")?.getattr("check")?,
                &trash.getattr("_members")?,
            )?;
            let n = ids.len();
            Ok((
                recycle_delete_group(&db(py)?, kind, name.clone(), uid, ids.unbind())?,
                n,
            ))
        })?;
        io.wait(|py| execute(py, batch)).await?;
        Python::attach(|py| {
            let short = item
                .bind(py)
                .get_item(pyo3::types::PySlice::new(py, 0, 8, 1))?;
            py.import("trash")?.getattr("log")?.call_method1(
                "info",
                ("корзина: %s %s удалено навсегда, строк %d", name, short, n),
            )?;
            Ok(py.None())
        })
    })
}

#[pyfunction]
fn recycle_empty_request(request: Value, body: Value) -> Task {
    Task::new(move |io| async move {
        let uid = Python::attach(|py| owner(request.bind(py))?.extract::<i64>())?;
        io.wait(|py| confirm(py, &request, uid, Some(body), "очистка корзины"))
            .await?;
        let result = io
            .wait(|py| {
                let trash = py.import("trash")?;
                trash.getattr("auth")?.call_method1("recheck", (request,))?;
                let check = trash.getattr("operations")?.getattr("check")?;
                check.call1((uid,))?;
                let task = recycle_empty(
                    db(py)?.unbind(),
                    trash.getattr("KINDS")?.cast()?,
                    uid,
                    check.unbind(),
                    trash.getattr("HTTPException")?.unbind(),
                )?;
                execute(py, task)
            })
            .await?;
        Python::attach(|py| {
            let summary = result.bind(py);
            py.import("trash")?.getattr("log")?.call_method1(
                "info",
                (
                    "пользователь %d: корзина очищена — %d, осталось %d",
                    uid,
                    summary.get_item("purged")?,
                    summary.call_method1("get", ("left", 0))?,
                ),
            )?;
            Ok(result)
        })
    })
}

#[pyfunction]
fn recycle_daily_cleanup() -> Task {
    Task::new(move |io| async move {
        let (edge, batch) = Python::attach(|py| -> PyResult<_> {
            let trash = py.import("trash")?;
            let edge = trash
                .getattr("clock")?
                .call_method0("NOW")?
                .sub(trash.getattr("TRASH_SEC")?)?;
            let batch = recycle_expire(
                db(py)?.unbind(),
                trash.getattr("KINDS")?.cast()?,
                edge.extract()?,
                trash.getattr("translate")?.unbind(),
                trash.getattr("log")?.unbind(),
            )?;
            Ok((edge.unbind(), batch))
        })?;
        let done = io.wait(|py| execute(py, batch)).await?;
        Python::attach(|py| {
            let trash = py.import("trash")?;
            let total = recycle_complete(
                &db(py)?,
                edge.bind(py),
                done.extract(py)?,
                &py.import("chat_project_files")?.getattr("purge_expired")?,
                &trash.getattr("clock")?.getattr("NOW")?,
                &trash.getattr("PURGE_KEY")?,
            )?;
            if total > 0 {
                trash
                    .getattr("log")?
                    .call_method1("info", ("корзина: удалено по сроку — %d", total))?;
            }
            Ok(total.into_pyobject(py)?.into_any().unbind())
        })
    })
}

#[pyfunction]
fn owner_storage_report(request: Value) -> Task {
    Task::new(move |io| async move {
        let (uid, result) = Python::attach(|py| -> PyResult<_> {
            let m = py.import("account_profile")?;
            let uid = owner(request.bind(py))?;
            let state = request.getattr(py, "state")?;
            let view = owner_storage(
                &db(py)?,
                &uid,
                &state.bind(py).getattr("digest")?,
                &m.getattr("media")?,
                &m.getattr("cleaner_client")?.getattr("stalled")?,
                &m.getattr("lock_policy")?.getattr("hidden")?,
                &m.getattr("trash")?.getattr("storage")?,
            )?;
            Ok((uid.unbind(), view.unbind()))
        })?;
        let files = io
            .wait(|py| py.import("my_files")?.call_method1("storage", (uid,)))
            .await?;
        Python::attach(|py| result.bind(py).set_item("mcp_files", files))?;
        Ok(result.into_any())
    })
}

#[pyfunction]
fn owner_preview_history(request: Value, selection: Option<String>) -> Task {
    Task::new(move |io| async move {
        let uid = Python::attach(|py| owner(request.bind(py))?.extract())?;
        let jobs = io
            .wait(|py| {
                py.import("media_workbench")?
                    .call_method1("list_jobs", (request,))
            })
            .await?;
        Python::attach(|py| {
            let takeout = py.import("takeout")?;
            let selected = account_export_selection(
                py,
                takeout.getattr("SECTIONS")?.extract()?,
                selection.as_deref(),
            )?
            .into_pyobject(py)?;
            let view = account_history_preview(
                &db(py)?,
                uid,
                &jobs.bind(py).get_item("items")?,
                &selected,
                &takeout.getattr("export_summary")?,
            )?;
            Ok(view.into_any().unbind())
        })
    })
}

#[pyfunction]
fn owner_delete_history(request: Value, body: Value) -> Task {
    Task::new(move |io| async move {
        let uid = Python::attach(|py| owner(request.bind(py))?.extract())?;
        io.wait(|py| confirm(py, &request, uid, Some(body), "удаление истории"))
            .await?;
        let files = io
            .wait(|py| {
                let check = py.import("auth")?.getattr("recheck")?;
                let authorize = py
                    .import("functools")?
                    .call_method1("partial", (check, &request))?;
                py.import("history")?.call_method(
                    "delete_all",
                    (owner(request.bind(py))?,),
                    Some(&obj!(py,"authorize"=>authorize)),
                )
            })
            .await?;
        Python::attach(|py| {
            Ok(
                owner_history_result(&db(py)?, &owner(request.bind(py))?, files.bind(py))?
                    .into_any()
                    .unbind(),
            )
        })
    })
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(recycle_remove_request, m)?)?;
    m.add_function(wrap_pyfunction!(recycle_empty_request, m)?)?;
    m.add_function(wrap_pyfunction!(recycle_daily_cleanup, m)?)?;
    m.add_function(wrap_pyfunction!(owner_storage_report, m)?)?;
    m.add_function(wrap_pyfunction!(owner_preview_history, m)?)?;
    m.add_function(wrap_pyfunction!(owner_delete_history, m)?)?;
    Ok(())
}
