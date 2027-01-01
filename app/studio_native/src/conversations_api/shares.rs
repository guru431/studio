//! Публичные ссылки. Доступ владельца и получателя проверяется отдельно.
use super::{Dict, db, or_none, uid};
use crate::dialog_access_rules::{
    dialog_agent_owner, dialog_share_detail, dialog_share_notice, dialog_share_open,
    dialog_share_owner,
};
use crate::dialog_links::{
    dialog_expire_links, dialog_link_card, dialog_owned_link, dialog_published, dialog_shared_media,
};
use crate::sqlite::Obj;
use pyo3::prelude::*;
use pyo3::types::PyDict;

#[pyfunction]
fn chat_share_owner(request: &Obj<'_>, section: &Obj<'_>) -> PyResult<()> {
    let app = request.py().import("chat_shares")?;
    dialog_share_owner(
        request,
        section,
        &app.getattr("auth")?,
        &app.getattr("lock_policy")?.getattr("locked")?,
        &app.getattr("operations")?.getattr("check")?,
        &app.getattr("_refuse")?,
    )
}

#[pyfunction]
fn chat_expire_links(py: Python<'_>) -> PyResult<()> {
    dialog_expire_links(&db(py)?, &py.import("clock")?.call_method0("NOW")?)
}

#[pyfunction]
fn chat_share_computer(request: &Obj<'_>, aid: &Obj<'_>) -> PyResult<()> {
    let app = request.py().import("chat_shares")?;
    dialog_agent_owner(
        request,
        aid,
        &app.getattr("claude_code")?.getattr("own_agent")?,
        &app.getattr("_refuse")?,
    )
}

#[allow(clippy::too_many_arguments)]
#[pyfunction]
#[pyo3(signature=(request,*,chat_id=None,agent_id=None,project=None,session_id=None,engine=None,item_kind=None,item_id=None))]
fn chat_owned_link<'py>(
    request: &Obj<'py>,
    chat_id: Option<Obj<'py>>,
    agent_id: Option<Obj<'py>>,
    project: Option<Obj<'py>>,
    session_id: Option<Obj<'py>>,
    engine: Option<Obj<'py>>,
    item_kind: Option<Obj<'py>>,
    item_id: Option<Obj<'py>>,
) -> PyResult<Obj<'py>> {
    let py = request.py();
    let source = (
        or_none(py, chat_id),
        or_none(py, agent_id),
        or_none(py, project),
        or_none(py, session_id),
        or_none(py, engine),
        or_none(py, item_kind),
        or_none(py, item_id),
    );
    dialog_owned_link(
        &db(py)?,
        uid(request)?.extract()?,
        source,
        &py.import("clock")?.call_method0("NOW")?,
    )
}

#[pyfunction]
fn chat_share_detail<'py>(agent_id: &Obj<'py>, item_kind: &Obj<'py>) -> PyResult<Obj<'py>> {
    dialog_share_detail(
        agent_id,
        item_kind,
        &agent_id.py().import("chat_shares")?.getattr("SECTIONS")?,
    )
}

#[pyfunction]
fn chat_published<'py>(row: &Obj<'py>) -> PyResult<Obj<'py>> {
    dialog_published(row, &row.py().import("security")?.getattr("decrypt")?)
}

#[pyfunction]
fn chat_share_url(request: &Obj<'_>, token: &str) -> PyResult<String> {
    let py = request.py();
    let mut origin = py
        .import("auth")?
        .call_method1("request_origin", (request,))?;
    if !origin.is_truthy()? {
        origin = py.import("site_https")?.call_method0("origin")?;
    }
    if !origin.is_truthy()? {
        origin = py
            .import("state")?
            .getattr("CFG")?
            .getattr("origin")?
            .call_method1("rstrip", ("/",))?;
    }
    Ok(format!("{origin}/share#{token}"))
}

#[pyfunction]
fn chat_link_card<'py>(row: &Obj<'py>, request: &Obj<'py>) -> PyResult<Dict<'py>> {
    let app = row.py().import("chat_shares")?;
    dialog_link_card(
        row,
        request,
        &app.getattr("security")?.getattr("decrypt")?,
        &app.getattr("InvalidToken")?,
        &app.getattr("share_url")?,
        &app.getattr("_inventory")?,
    )
}

#[pyfunction]
fn chat_share_journal<'py>(request: &Obj<'py>, kind: &Obj<'py>, source: &Obj<'py>) -> PyResult<()> {
    let py = request.py();
    let app = py.import("chat_shares")?;
    let detail = chat_share_detail(
        &source.call_method1("get", ("agent_id",))?,
        &source.call_method1("get", ("item_kind",))?,
    )?;
    let fields = obj!(py, "detail"=>detail, "digest"=>request.getattr("state")?.getattr("digest")?,
        "ip"=>app.getattr("auth")?.call_method1("client_ip",(request,))?);
    app.getattr("security_log")?
        .call_method("record", (uid(request)?, kind), Some(&fields))?;
    Ok(())
}

#[pyfunction]
fn chat_share_readable(data: &Obj<'_>) -> PyResult<()> {
    let app = data.py().import("chat_shares")?;
    if let Some(notice) = dialog_share_notice(
        data,
        &app.getattr("OTHER_FOLDER")?,
        &app.getattr("UNREADABLE")?,
    )? {
        if notice.is_truthy()? {
            return Err(PyErr::from_value(
                app.call_method1("_refuse", (409, "history_unavailable", notice))?,
            ));
        }
    }
    Ok(())
}

#[pyfunction]
fn chat_shared_media<'py>(uid: i64, media_id: &Obj<'py>) -> PyResult<Option<Dict<'py>>> {
    dialog_shared_media(&db(media_id.py())?, uid, media_id)
}

#[pyfunction]
fn chat_share_open<'py>(row: &Obj<'py>, pin: &Obj<'py>) -> PyResult<Option<Obj<'py>>> {
    let app = row.py().import("chat_shares")?;
    dialog_share_open(
        row,
        pin,
        &app.getattr("security")?.getattr("verify_password")?,
        &app.getattr("_published")?,
        &app.getattr("InvalidToken")?,
        &app.getattr("_refuse")?,
    )
}

#[pyfunction]
fn chat_verify_visitor<'py>(request: &Obj<'py>, access: &Obj<'py>) -> PyResult<Obj<'py>> {
    let py = request.py();
    let app = py.import("chat_shares")?;
    app.call_method1("_same_origin", (request,))?;
    app.call_method1("_visitor", (access,))?;
    let options = obj!(py,"status_code"=>204,"headers"=>app.getattr("PUBLIC_HEADERS")?);
    app.call_method("Response", (), Some(&options))
}
pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(chat_share_owner, m)?)?;
    m.add_function(wrap_pyfunction!(chat_expire_links, m)?)?;
    m.add_function(wrap_pyfunction!(chat_share_computer, m)?)?;
    m.add_function(wrap_pyfunction!(chat_owned_link, m)?)?;
    m.add_function(wrap_pyfunction!(chat_share_detail, m)?)?;
    m.add_function(wrap_pyfunction!(chat_published, m)?)?;
    m.add_function(wrap_pyfunction!(chat_share_url, m)?)?;
    m.add_function(wrap_pyfunction!(chat_link_card, m)?)?;
    m.add_function(wrap_pyfunction!(chat_share_journal, m)?)?;
    m.add_function(wrap_pyfunction!(chat_share_readable, m)?)?;
    m.add_function(wrap_pyfunction!(chat_shared_media, m)?)?;
    m.add_function(wrap_pyfunction!(chat_share_open, m)?)?;
    m.add_function(wrap_pyfunction!(chat_verify_visitor, m)?)?;
    Ok(())
}
