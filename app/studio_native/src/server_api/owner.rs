//! Управление сессиями, доступом, очисткой учётки и корзиной.
use super::{Dict, db, http, now, reject, uid};
use crate::{
    account_actions::{account_exa_key, account_label, account_last_admin, account_link_count},
    account_requirements::owner_share_label,
    account_store::account_session_list,
    admin_reports::account_event_list,
    async_task::Task,
    owner_dashboard::owner_dashboard,
    owner_flow::owner_remove_data,
    owner_security::{
        owner_close_others, owner_end_session, owner_revoke_share, owner_search_key,
        owner_session_digest,
    },
    recycle_actions::{
        cleanup_due, cleanup_report, recycle_kind, recycle_page, recycle_restore_item,
    },
    recycle_batch::recycle_reactivate,
    recycle_store::{recycle_members, recycle_move_failed, recycle_usage},
    request_state::scope,
    service_records::service_setting,
    sqlite::Obj,
};
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::PyDict;

fn account(py: Python<'_>) -> PyResult<Bound<'_, PyModule>> {
    py.import("account")
}
fn trash(py: Python<'_>) -> PyResult<Bound<'_, PyModule>> {
    py.import("trash")
}
fn digest<'py>(request: &Obj<'py>) -> PyResult<Obj<'py>> {
    request.getattr("state")?.getattr("digest")
}
fn handle(py: Python<'_>) -> PyResult<Obj<'_>> {
    py.import("security_log")?.getattr("handle")
}
fn clock(py: Python<'_>) -> PyResult<Obj<'_>> {
    py.import("clock")?.getattr("NOW")
}

#[pyfunction]
fn owner_keep_admin(uid: &Obj<'_>) -> PyResult<()> {
    let py = uid.py();
    if account_last_admin(&db(py)?, uid)?.is_truthy()? {
        return reject(
            py,
            409,
            "last_admin",
            "Нужен хотя бы один активный администратор.",
        );
    }
    Ok(())
}

#[pyfunction]
fn owner_stop_disabled(uid: i64) -> Task {
    Task::new(move |io| async move {
        io.wait(|py| {
            py.import("lifecycle")?.call_method(
                "disconnect",
                (uid,),
                Some(&obj!(py,"disabled"=>true)),
            )
        })
        .await?;
        io.wait(|py| py.import("history")?.call_method1("stop_user", (uid,)))
            .await?;
        Ok(Python::attach(|py| py.None()))
    })
}

#[pyfunction]
fn owner_delete_data(uid: i64, allow_disabled: bool) -> Task {
    Task::new(move |io| async move {
        let barrier = Python::attach(|py| {
            let ops = py.import("operations")?;
            ops.call_method(
                "check",
                (uid,),
                Some(&obj!(py,"allow_disabled"=>allow_disabled)),
            )?;
            account(py)?.call_method1("keep_active_admin", (uid,))?;
            let barrier = ops.call_method1("barrier", (uid,))?;
            barrier.call_method0("__enter__")?;
            Ok::<_, PyErr>(barrier.unbind())
        })?;
        let result = io
            .wait(|py| {
                py.import("studio_native")?
                    .call_method1("execute", (owner_remove_data(uid),))
            })
            .await;
        Python::attach(|py| {
            barrier.call_method1(py, "__exit__", (py.None(), py.None(), py.None()))?;
            result
        })
    })
}

#[pyfunction]
fn owner_find_session<'py>(py: Python<'py>, uid: i64, sid: &str) -> PyResult<Obj<'py>> {
    match owner_session_digest(
        &db(py)?,
        uid,
        sid,
        &account(py)?.getattr("HANDLE")?,
        &clock(py)?,
        &handle(py)?,
    )? {
        Some(digest) => Ok(digest),
        None => reject(py, 404, "not_found", "такой сессии нет — она уже завершена"),
    }
}

#[pyfunction]
fn owner_sessions<'py>(request: &Obj<'py>) -> PyResult<Dict<'py>> {
    let py = request.py();
    account_session_list(
        &db(py)?,
        uid(request)?.extract()?,
        now(py)?.extract()?,
        &digest(request)?,
        &handle(py)?,
    )
}

#[pyfunction]
fn owner_rename_session(request: &Obj<'_>, sid: &str, body: &Obj<'_>) -> PyResult<()> {
    let py = request.py();
    let user = uid(request)?;
    let key = owner_find_session(py, user.extract()?, sid)?;
    let label = body.getattr("label")?;
    let label = if label.is_truthy()? {
        label
    } else {
        py.None().into_bound(py)
    };
    account_label(&db(py)?, &label, &key, &user)
}

#[pyfunction]
fn owner_close_session(request: &Obj<'_>, sid: &Obj<'_>) -> PyResult<()> {
    let py = request.py();
    let m = account(py)?;
    if !owner_end_session(
        request,
        sid,
        &m.getattr("_session_digest")?,
        py.import("auth")?.as_any(),
        py.import("security_log")?.as_any(),
    )? {
        return reject(py, 409, "current", "эту сессию закрывает «Выйти»");
    }
    m.getattr("log")?
        .call_method1("info", ("пользователь %d: сессия завершена", uid(request)?))?;
    Ok(())
}

#[pyfunction]
fn owner_close_other_sessions<'py>(request: &Obj<'py>) -> PyResult<Dict<'py>> {
    let py = request.py();
    let count = owner_close_others(
        request,
        py.import("auth")?.as_any(),
        &py.import("security_log")?.getattr("record")?,
    )?;
    if count > 0 {
        account(py)?.getattr("log")?.call_method1(
            "info",
            (
                "пользователь %d: завершено других сессий %d",
                uid(request)?,
                count,
            ),
        )?;
    }
    Ok(obj!(py,"ended"=>count))
}

#[pyfunction]
fn owner_label<'py>(blob: &Obj<'py>) -> PyResult<Option<Obj<'py>>> {
    let py = blob.py();
    owner_share_label(
        blob,
        &py.import("security")?.getattr("decrypt")?,
        &account(py)?.getattr("InvalidToken")?,
    )
}

#[pyfunction]
fn owner_link_count<'py>(uid: &Obj<'py>) -> PyResult<Obj<'py>> {
    let py = uid.py();
    account_link_count(&db(py)?, uid, &now(py)?, &now(py)?)
}

#[pyfunction]
fn owner_remove_share(request: &Obj<'_>, share_id: &Obj<'_>) -> PyResult<()> {
    let py = request.py();
    owner_revoke_share(
        &db(py)?,
        share_id,
        request,
        (
            py.import("security_log")?.getattr("record")?,
            py.import("chat_shares")?.getattr("_detail")?,
            py.import("auth")?.getattr("client_ip")?,
        ),
    )
}

#[pyfunction]
fn owner_security_events<'py>(request: &Obj<'py>, before: &Obj<'py>) -> PyResult<Dict<'py>> {
    let py = request.py();
    let current = handle(py)?.call1((digest(request)?,))?;
    account_event_list(
        &db(py)?,
        &uid(request)?,
        &current,
        before,
        account(py)?.getattr("EVENTS_PAGE")?.extract()?,
    )
}

#[pyfunction]
fn owner_profile_view<'py>(request: &Obj<'py>) -> PyResult<Dict<'py>> {
    let py = request.py();
    let state = request.getattr("state")?;
    let m = py.import("account_profile")?;
    let sections = py.import("sections")?;
    let cleaner = py.import("cleaner_route")?;
    owner_dashboard(
        &db(py)?,
        uid(request)?.extract()?,
        &m.getattr("ACCENTS")?,
        py.import("state")?
            .getattr("CFG")?
            .getattr("managed_https")?
            .extract()?,
        (
            state.getattr("csrf")?,
            state.getattr("digest")?,
            py.import("release")?.getattr("VERSION")?,
        ),
        (
            sections.getattr("_snapshot")?,
            sections.getattr("SERVER_ONLY")?,
            py.import("connections")?.getattr("dropped")?,
        ),
        (
            py.import("access")?.getattr("in_system_group")?,
            py.import("totp")?.getattr("status")?,
            py.import("images")?.getattr("series_limit")?,
            py.import("prompt_catalog")?.getattr("public")?,
            cleaner.getattr("web_only")?,
            cleaner.getattr("forced")?,
        ),
    )
}

#[pyfunction]
fn owner_edit_search_key(request: &Obj<'_>, body: Option<Obj<'_>>) -> PyResult<()> {
    let py = request.py();
    let m = py.import("account_profile")?;
    let user = uid(request)?;
    let message = if let Some(body) = body {
        match owner_search_key(
            &db(py)?,
            &user,
            body.getattr("key")?.extract()?,
            m.getattr("EXA_KEY_MAX")?.extract()?,
            &py.import("security")?.getattr("encrypt")?,
        ) {
            Err(e) if e.is_instance_of::<PyValueError>(py) => {
                return reject(py, 422, "exa_key", e.value(py).str()?.to_str()?);
            }
            other => other?,
        }
        "пользователь %d: ключ Exa сохранён"
    } else {
        account_exa_key(&db(py)?, py.None().bind(py), &user)?;
        "пользователь %d: ключ Exa убран"
    };
    m.getattr("log")?.call_method1("info", (message, user))?;
    Ok(())
}

#[pyfunction]
fn trash_forward(py: Python<'_>) -> PyResult<()> {
    let m = trash(py)?;
    let key = m.getattr("ROLLBACK_MCP_KEY")?;
    let conn = db(py)?;
    let row = service_setting(&conn, &key)?;
    if row.is_none() {
        return Ok(());
    }
    let tx = py
        .import("state")?
        .call_method("transaction", (), Some(&obj!(py,"nested"=>false)))?;
    let count = scope(&tx, |_| {
        recycle_reactivate(&conn, key.extract()?, &row.get_item("value")?)
    })?;
    m.getattr("log")?.call_method1(
        "info",
        ("корзина: после отката возвращено защищённых MCP %d", count),
    )?;
    Ok(())
}

#[pyfunction]
fn trash_kind<'py>(py: Python<'py>, name: &str) -> PyResult<Obj<'py>> {
    let m = trash(py)?;
    recycle_kind(
        m.getattr("KINDS")?.cast()?,
        name,
        &http(py)?,
        &m.getattr("GONE")?,
    )
}

#[pyfunction(signature=(kind,uid,item_id,live=""))]
fn trash_members<'py>(
    kind: &Obj<'py>,
    uid: i64,
    item_id: &Obj<'py>,
    live: &str,
) -> PyResult<Vec<Obj<'py>>> {
    recycle_members(&db(kind.py())?, kind, uid, item_id, live)
}

#[pyfunction]
fn trash_list<'py>(request: &Obj<'py>, details: bool) -> PyResult<Obj<'py>> {
    let py = request.py();
    let hidden = py
        .import("lock_policy")?
        .call_method1("hidden", (digest(request)?,))?;
    let m = trash(py)?;
    recycle_page(
        &db(py)?,
        uid(request)?.extract()?,
        &hidden,
        m.getattr("KINDS")?.cast()?,
        m.getattr("HEAD")?.extract()?,
        details,
        m.getattr("TRASH_SEC")?.extract()?,
    )
}

#[pyfunction]
fn trash_restore(request: &Obj<'_>, kind: &str, item_id: &Obj<'_>) -> PyResult<()> {
    let py = request.py();
    let m = trash(py)?;
    let found = trash_kind(py, kind)?;
    let count = recycle_restore_item(
        &db(py)?,
        &uid(request)?,
        kind,
        &found,
        item_id,
        (
            py.import("operations")?.getattr("check")?,
            m.getattr("_members")?,
            py.import("chat_projects")?.getattr("access")?,
            py.import("search")?.getattr("reindex_item")?,
        ),
        (http(py)?, m.getattr("GONE")?),
    )?;
    let prefix = item_id
        .extract::<&str>()?
        .chars()
        .take(8)
        .collect::<String>();
    m.getattr("log")?.call_method1(
        "info",
        ("корзина: %s %s возвращено, строк %d", kind, prefix, count),
    )?;
    Ok(())
}

#[pyfunction]
fn trash_storage<'py>(user_id: i64, hidden: &Obj<'py>) -> PyResult<Dict<'py>> {
    let py = hidden.py();
    let m = trash(py)?;
    recycle_usage(
        &db(py)?,
        user_id,
        hidden,
        m.getattr("KINDS")?.cast()?,
        m.getattr("FAILED")?.cast()?,
        (
            py.import("images")?.getattr("MCP_PHOTOS")?.extract()?,
            py.import("videos")?.getattr("MCP_VIDEOS")?.extract()?,
        ),
        (
            m.getattr("HEAD")?.extract()?,
            m.getattr("HEAVIEST")?.extract()?,
        ),
    )
}

#[pyfunction]
fn trash_move_failed(py: Python<'_>, user_id: i64, sections: Vec<String>) -> PyResult<i64> {
    let m = trash(py)?;
    let count = recycle_move_failed(
        &db(py)?,
        user_id,
        sections,
        &m.getattr("FAILED_SECTIONS")?,
        &m.getattr("FAILED")?,
        now(py)?.extract()?,
    )?;
    m.getattr("log")?.call_method1(
        "info",
        ("пользователь %d: неудачные в корзину — %d", user_id, count),
    )?;
    Ok(count)
}

#[pyfunction]
fn owner_move_failed<'py>(request: &Obj<'py>, body: &Obj<'py>) -> PyResult<Dict<'py>> {
    let py = request.py();
    let m = trash(py)?;
    let selected = body.getattr("sections")?;
    let allowed = m.getattr("FAILED_SECTIONS")?;
    for section in selected.try_iter()? {
        if !allowed.contains(section?)? {
            return reject(
                py,
                422,
                "sections",
                &format!(
                    "разделы — {}",
                    allowed
                        .call_method0("keys")?
                        .try_iter()?
                        .map(|s| s?.extract::<String>())
                        .collect::<PyResult<Vec<_>>>()?
                        .join(", ")
                ),
            );
        }
    }
    let count = m.call_method1("move_failed", (uid(request)?, selected))?;
    Ok(obj!(py,"moved"=>count))
}

#[pyfunction]
fn trash_last_purge(py: Python<'_>) -> PyResult<Option<Obj<'_>>> {
    cleanup_report(&db(py)?, &trash(py)?.getattr("PURGE_KEY")?)
}

#[pyfunction]
fn trash_due(py: Python<'_>) -> PyResult<bool> {
    let m = trash(py)?;
    cleanup_due(
        &m.call_method0("last_purge")?,
        &clock(py)?,
        m.getattr("PURGE_EVERY_SEC")?.extract()?,
    )
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    functions!(
        m,
        owner_keep_admin,
        owner_stop_disabled,
        owner_delete_data,
        owner_find_session,
        owner_sessions,
        owner_rename_session,
        owner_close_session,
        owner_close_other_sessions,
        owner_label,
        owner_link_count,
        owner_remove_share,
        owner_security_events,
        owner_profile_view,
        owner_edit_search_key,
        owner_move_failed,
        trash_forward,
        trash_kind,
        trash_members,
        trash_list,
        trash_restore,
        trash_storage,
        trash_move_failed,
        trash_last_purge,
        trash_due
    )
}
