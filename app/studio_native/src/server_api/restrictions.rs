//! Поколение незавершённых записей и закрытые разделы текущего запроса.
use super::{db, now, reject, uid};
use crate::{
    account_requirements::{session_hidden_sections, session_lock_policy, session_media_locked},
    async_task::{Task, Value},
    creation_epoch::CreationEpoch,
    device_updates::screen_session,
    history_queries::{hidden_records, lock_expired},
    owner_lists::scan_source_sections,
    owner_records::restricted_media_rows,
    request_state::{creation_capture, creation_check, creation_epoch},
    screen_store::{screen_media_sections, screen_stream},
    session_rules::session_blocks,
    sqlite::Obj,
};
use pyo3::prelude::*;
use pyo3::types::{PySet, PyTuple};
use std::collections::HashSet;

#[pyfunction]
fn request_epoch(py: Python<'_>, user_id: i64) -> PyResult<Bound<'_, CreationEpoch>> {
    creation_epoch(
        &py.import("operations")?.getattr("_EPOCHS")?,
        &db(py)?,
        user_id,
    )
}

#[pyfunction]
fn request_snapshot(
    py: Python<'_>,
    user_id: i64,
) -> PyResult<(Bound<'_, CreationEpoch>, u64, bool)> {
    Ok(CreationEpoch::snapshot(request_epoch(py, user_id)?))
}

#[pyfunction]
fn request_capture(py: Python<'_>, user_id: i64) -> PyResult<Obj<'_>> {
    let m = py.import("operations")?;
    creation_capture(
        &m.getattr("_EPOCHS")?,
        &db(py)?,
        user_id,
        &m.getattr("_CURRENT")?.call_method0("get")?,
    )
}

#[pyfunction(signature=(user_id,*,allow_disabled=false))]
fn request_check_creation(py: Python<'_>, user_id: i64, allow_disabled: bool) -> PyResult<()> {
    let m = py.import("operations")?;
    match creation_check(
        &m.getattr("_EPOCHS")?,
        &db(py)?,
        user_id,
        &m.getattr("_CURRENT")?.call_method0("get")?,
        allow_disabled,
    )? {
        Some("login") => reject(py, 401, "login", "нужен вход"),
        Some(_) => reject(
            py,
            409,
            "history_changed",
            "история очищена или очищается — повторите действие",
        ),
        None => Ok(()),
    }
}

#[pyfunction]
fn request_restore<'py>(captured: &Obj<'py>) -> PyResult<Obj<'py>> {
    let m = captured.py().import("operations")?;
    m.getattr("core")?
        .call_method1("CreationBinding", (m.getattr("_CURRENT")?, captured))
}

#[pyfunction]
fn request_bind(py: Python<'_>, user_id: i64) -> PyResult<Obj<'_>> {
    request_restore(request_snapshot(py, user_id)?.into_pyobject(py)?.as_any())
}

// Контекст принадлежит задаче asyncio. Сбрасываем токены в той же задаче
// при выходе, в том числе при отмене или синхронном отказе обработчика.
#[pyfunction]
fn request_in_session(request: Value, call_next: Value) -> Task {
    Task::new(move |io| async move {
        let mut tokens = Vec::with_capacity(3);
        let response = io
            .wait(|py| {
                let req = request.bind(py);
                let owner = uid(req)?;
                let policy = py.import("lock_policy")?;
                let hidden =
                    policy.call_method1("hidden", (req.getattr("state")?.getattr("digest")?,))?;
                let closed = py
                    .import("builtins")?
                    .call_method1("frozenset", (hidden,))?;
                let current = py.import("operations")?.getattr("_CURRENT")?;
                let epoch = request_snapshot(py, owner.extract()?)?
                    .into_pyobject(py)?
                    .into_any();
                for (var, value) in [
                    (policy.getattr("RESTRICTED")?, closed),
                    (policy.getattr("RESTRICTED_UID")?, owner),
                    (current, epoch),
                ] {
                    let token = var.call_method1("set", (value,))?;
                    tokens.push((var.unbind(), token.unbind()));
                }
                call_next.bind(py).call1((req,))
            })
            .await;
        Python::attach(|py| {
            let mut outcome = response;
            for (var, token) in tokens.into_iter().rev() {
                if let Err(e) = var.call_method1(py, "reset", (token,)) {
                    outcome = Err(e)
                }
            }
            outcome
        })
    })
}

fn grace(py: Python<'_>) -> PyResult<f64> {
    py.import("lock_policy")?
        .getattr("HEARTBEAT_GRACE")?
        .extract()
}

#[pyfunction]
fn lock_session_row<'py>(digest: &Obj<'py>) -> PyResult<Obj<'py>> {
    screen_session(&db(digest.py())?, digest)
}

#[pyfunction(signature=(row,now=None))]
fn lock_session_expired(row: &Obj<'_>, now: Option<f64>) -> PyResult<bool> {
    let py = row.py();
    let time = match now {
        Some(t) => t,
        None => super::now(py)?.extract()?,
    };
    lock_expired(row, time, grace(py)?)
}

#[pyfunction(signature=(digest,section=None))]
fn lock_session_closed(digest: &Obj<'_>, section: Option<Value>) -> PyResult<bool> {
    let py = digest.py();
    session_lock_policy(
        &lock_session_row(digest)?,
        section.unwrap_or_else(|| py.None()).bind(py),
        now(py)?.extract()?,
        grace(py)?,
    )
}

#[pyfunction]
fn lock_hidden_sections(digest: &Obj<'_>) -> PyResult<HashSet<String>> {
    let py = digest.py();
    session_hidden_sections(
        &lock_session_row(digest)?,
        now(py)?.extract()?,
        grace(py)?,
        &py.import("lock_policy")?.getattr("SECTIONS")?,
    )
}

#[pyfunction]
fn lock_scan_sections<'py>(uid: i64, sid: &Obj<'py>) -> PyResult<Bound<'py, PySet>> {
    scan_source_sections(&db(sid.py())?, uid, sid)
}

#[pyfunction]
fn lock_hidden_scans<'py>(uid: i64, closed: &Obj<'py>) -> PyResult<(String, Bound<'py, PyTuple>)> {
    hidden_records(uid, closed, false)
}

#[pyfunction]
fn lock_hidden_translations<'py>(
    uid: i64,
    closed: &Obj<'py>,
) -> PyResult<(String, Bound<'py, PyTuple>)> {
    hidden_records(uid, closed, true)
}

#[pyfunction]
fn lock_media_sections<'py>(uid: &Obj<'py>, media_id: &Obj<'py>) -> PyResult<Bound<'py, PySet>> {
    let py = uid.py();
    screen_media_sections(
        &db(py)?,
        uid,
        media_id,
        py.import("lock_policy")?.getattr("MEDIA_SOURCES")?.cast()?,
    )
}

fn visibility<'py>(policy: &Bound<'py, PyModule>) -> PyResult<(Obj<'py>, Obj<'py>)> {
    Ok((
        policy.getattr("RESTRICTED")?.call_method0("get")?,
        policy.getattr("RESTRICTED_UID")?.call_method0("get")?,
    ))
}

#[pyfunction]
fn lock_require_media(uid: &Obj<'_>, media_id: &Obj<'_>) -> PyResult<()> {
    let py = uid.py();
    let policy = py.import("lock_policy")?;
    let (closed, viewer) = visibility(&policy)?;
    if session_media_locked(
        uid,
        media_id,
        &closed,
        &viewer,
        &policy.getattr("media_sections")?,
    )? {
        return reject(py, 423, "screen_locked", "студия заперта");
    }
    Ok(())
}

#[pyfunction]
fn lock_restricted_media<'py>(assets: &Obj<'py>) -> PyResult<Bound<'py, PySet>> {
    let py = assets.py();
    let policy = py.import("lock_policy")?;
    let (closed, viewer) = visibility(&policy)?;
    restricted_media_rows(
        &db(py)?,
        assets,
        &closed,
        &viewer,
        policy.getattr("MEDIA_SOURCES")?.cast()?,
    )
}

#[pyfunction(signature=(digest,uid,sections=None,*,chat_id=None))]
fn lock_stream_live(
    digest: &Obj<'_>,
    uid: &Obj<'_>,
    sections: Option<Value>,
    chat_id: Option<Value>,
) -> PyResult<bool> {
    let py = digest.py();
    screen_stream(
        &db(py)?,
        &lock_session_row(digest)?,
        uid,
        now(py)?.extract()?,
        grace(py)?,
        sections.unwrap_or_else(|| py.None()).bind(py),
        chat_id.unwrap_or_else(|| py.None()).bind(py),
    )
}

#[pyfunction]
fn lock_blocks_request(request: &Obj<'_>, uid: &Obj<'_>, digest: &Obj<'_>) -> PyResult<bool> {
    let m = request.py().import("lock_policy")?;
    session_blocks(
        request,
        uid,
        digest,
        &lock_session_row(digest)?,
        &m.getattr("expired")?,
        (
            m.getattr("SECTIONS")?,
            m.getattr("CROSS_SECTION_ROUTES")?,
            m.getattr("OPEN_GET")?,
            m.getattr("OPEN_POST")?,
        ),
        (
            m.getattr("scan_sections")?,
            m.getattr("media_sections")?,
            m.getattr("hidden")?,
        ),
    )
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    functions!(
        m,
        request_epoch,
        request_snapshot,
        request_capture,
        request_check_creation,
        request_restore,
        request_bind,
        request_in_session,
        lock_session_row,
        lock_session_expired,
        lock_session_closed,
        lock_hidden_sections,
        lock_scan_sections,
        lock_hidden_scans,
        lock_hidden_translations,
        lock_media_sections,
        lock_require_media,
        lock_restricted_media,
        lock_stream_live,
        lock_blocks_request
    )
}
