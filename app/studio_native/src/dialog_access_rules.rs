//! Проверки публикации, защита личных файлов и выбор подключения диалога.
use crate::sqlite::Obj;
use pyo3::IntoPyObjectExt;
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::PyDict;

#[pyfunction]
pub(super) fn dialog_share_owner(
    request: &Obj<'_>,
    section: &Obj<'_>,
    auth: &Obj<'_>,
    locked: &Obj<'_>,
    check: &Obj<'_>,
    refused: &Obj<'_>,
) -> PyResult<()> {
    let cookie = request
        .getattr("cookies")?
        .call_method1("get", (auth.getattr("COOKIE")?,))?;
    let live = auth.call_method("_live", (cookie,), Some(&obj!(request.py(),"renew"=>false)))?;
    if live.is_none()
        || locked
            .call1((request.getattr("state")?.getattr("digest")?, section))?
            .is_truthy()?
    {
        return Err(PyErr::from_value(refused.call1((
            409,
            "closed",
            "сеанс Студии закрыт",
        ))?));
    }
    check.call1((request.getattr("state")?.getattr("user")?.getattr("id")?,))?;
    Ok(())
}

#[pyfunction]
pub(super) fn dialog_agent_owner(
    request: &Obj<'_>,
    aid: &Obj<'_>,
    own: &Obj<'_>,
    refused: &Obj<'_>,
) -> PyResult<()> {
    let owner = own.call1((request, aid))?.get_item("user_id")?;
    if !owner.eq(request.getattr("state")?.getattr("user")?.getattr("id")?)? {
        return Err(PyErr::from_value(refused.call1((
            403,
            "owner_only",
            "ссылкой на чат проекта делится только владелец компьютера",
        ))?));
    }
    Ok(())
}

#[pyfunction]
pub(super) fn dialog_share_detail<'py>(
    agent: &Obj<'py>,
    kind: &Obj<'py>,
    sections: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    if agent.is_truthy()? {
        "code".into_bound_py_any(agent.py())
    } else {
        sections.call_method1("get", (kind, "chat"))
    }
}

#[pyfunction]
pub(super) fn dialog_share_notice<'py>(
    data: &Obj<'py>,
    other: &Obj<'py>,
    unavailable: &Obj<'py>,
) -> PyResult<Option<Obj<'py>>> {
    let Ok(data) = data.cast::<PyDict>() else {
        return Ok(None);
    };
    let Some(notice) = data.get_item("notice")? else {
        return Ok(None);
    };
    if notice.eq("cwd_mismatch")? {
        return Ok(Some(other.clone()));
    }
    Ok(notice
        .eq("unsupported_format")?
        .then(|| unavailable.clone()))
}

#[pyfunction]
fn dialog_share_days<'py>(days: &Obj<'py>, choices: &Obj<'py>) -> PyResult<Obj<'py>> {
    if !days.is_none() && !choices.contains(days)? {
        return Err(PyValueError::new_err(
            "срок ссылки — 1, 7, 30 дней или бессрочно",
        ));
    }
    Ok(days.clone())
}

#[pyfunction]
pub(super) fn dialog_share_open<'py>(
    row: &Obj<'py>,
    pin: &Obj<'py>,
    verify: &Obj<'py>,
    published: &Obj<'py>,
    invalid: &Obj<'py>,
    refused: &Obj<'py>,
) -> PyResult<Option<Obj<'py>>> {
    let py = row.py();
    if !verify
        .call1((pin, row.get_item("pin_hash")?))?
        .is_truthy()?
    {
        return Ok(None);
    }
    match published.call1((row,)) {
        Ok(value) => Ok(Some(value)),
        Err(e) if e.matches(py, invalid)? || e.is_instance_of::<PyValueError>(py) => {
            Err(PyErr::from_value(refused.call1((
                404,
                "share_gone",
                "ссылка недоступна — попросите владельца создать новую",
            ))?))
        }
        Err(e) => Err(e),
    }
}

#[pyfunction]
pub(super) fn dialog_visible_connection<'py>(
    uid: &Obj<'py>,
    ident: &Obj<'py>,
    get: &Obj<'py>,
    denied: &Obj<'py>,
) -> PyResult<Option<Obj<'py>>> {
    if ident.is_none() {
        return Ok(None);
    }
    match get.call1((uid, ident)) {
        Ok(conn) => Ok(Some(conn)),
        Err(e) if e.matches(uid.py(), denied)? => Ok(None),
        Err(e) => Err(e),
    }
}

#[pyfunction]
pub(super) fn dialog_project_visible(
    uid: &Obj<'_>,
    mid: &Obj<'_>,
    policy: &Obj<'_>,
) -> PyResult<bool> {
    let subject = policy.getattr("RESTRICTED_UID")?.call_method0("get")?;
    if !subject.is_none() && !subject.eq(uid)? {
        return Ok(true);
    }
    let closed = policy.getattr("RESTRICTED")?.call_method0("get")?;
    Ok(!closed.is_truthy()?
        || !policy
            .call_method1("media_sections", (uid, mid))?
            .call_method1("__and__", (closed,))?
            .is_truthy()?)
}

#[pyfunction]
fn dialog_archive_asset<'py>(
    uid: &Obj<'py>,
    assets: &Obj<'py>,
    row: &Obj<'py>,
    mid: &Obj<'py>,
    strict: bool,
    checks: (Obj<'py>, Obj<'py>, Obj<'py>, Obj<'py>),
) -> PyResult<Option<Obj<'py>>> {
    let (require, readable, asset, error) = checks;
    if dialog_archive_allowed(uid, row, mid, strict, &require, &readable, &error)? {
        return Ok(Some(asset.call1((assets, row, mid))?));
    }
    Ok(None)
}

pub(super) fn dialog_archive_allowed(
    uid: &Obj<'_>,
    row: &Obj<'_>,
    mid: &Obj<'_>,
    strict: bool,
    require: &Obj<'_>,
    readable: &Obj<'_>,
    error: &Obj<'_>,
) -> PyResult<bool> {
    let owner = row.get_item("user_id")?;
    require.call1((&owner, mid))?;
    if readable.call1((uid, owner, mid))?.is_truthy()? {
        return Ok(true);
    }
    if strict {
        return Err(PyErr::from_value(error.call1((
            404,
            "gone",
            "файл или папка не найдены",
        ))?));
    }
    Ok(false)
}

#[pyfunction]
pub(super) fn dialog_project_deletable(
    uid: &Obj<'_>,
    row: &Obj<'_>,
    readable: &Obj<'_>,
    require: &Obj<'_>,
) -> PyResult<bool> {
    let mid = row.get_item("media_id")?;
    if mid.is_truthy()?
        && !readable
            .call1((uid, row.get_item("user_id")?, &mid))?
            .is_truthy()?
    {
        require.call1((row.get_item("user_id")?, mid))?;
        return Ok(false);
    }
    Ok(true)
}

#[pyfunction]
pub(super) fn knowledge_disabled_source(
    src: &Obj<'_>,
    shared: &Obj<'_>,
    blocked: &Obj<'_>,
) -> PyResult<bool> {
    if src.is_none() {
        return Ok(false);
    }
    let conn = shared.call1((src.get_item("connection_id")?,))?;
    Ok(!conn.is_none() && blocked.call1((conn,))?.is_truthy()?)
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(dialog_share_owner, m)?)?;
    m.add_function(wrap_pyfunction!(dialog_agent_owner, m)?)?;
    m.add_function(wrap_pyfunction!(dialog_share_detail, m)?)?;
    m.add_function(wrap_pyfunction!(dialog_share_notice, m)?)?;
    m.add_function(wrap_pyfunction!(dialog_share_days, m)?)?;
    m.add_function(wrap_pyfunction!(dialog_share_open, m)?)?;
    m.add_function(wrap_pyfunction!(dialog_visible_connection, m)?)?;
    m.add_function(wrap_pyfunction!(dialog_project_visible, m)?)?;
    m.add_function(wrap_pyfunction!(dialog_archive_asset, m)?)?;
    m.add_function(wrap_pyfunction!(dialog_project_deletable, m)?)?;
    m.add_function(wrap_pyfunction!(knowledge_disabled_source, m)?)?;

    Ok(())
}
