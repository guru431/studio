//! Повторная проверка перед отправкой, согласие на инструмент и получение результата MCP.
use crate::agent_json::{json_decode, json_encode};
use crate::download_tickets::section_ticket;
use crate::mcp_exchange::mcp_reached_query;
use crate::mcp_registry::mcp_catalog_rule;
use crate::mcp_session::{mcp_review, mcp_signature, mcp_without_specs};
use crate::sqlite::{Db, Obj};
use crate::tool_policy::mcp_source_current;
use pyo3::IntoPyObjectExt;
use pyo3::exceptions::{PyTypeError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PySet};

type Dict<'py> = Bound<'py, PyDict>;
type Pair<'py> = (Obj<'py>, Obj<'py>);

#[pyfunction]
pub(super) fn mcp_confirm_contract<'py>(
    db: &Obj<'py>,
    calls: &Dict<'py>,
    name: &Obj<'py>,
) -> PyResult<Option<String>> {
    let Some(call) = calls.get_item(name)? else {
        return Ok(None);
    };
    let sid = call.get_item(0)?.getattr("sid")?;
    let spec = call.get_item(3)?.cast_into::<PyDict>()?;
    let (mode, approved, _) = mcp_catalog_rule(db, &sid)?;
    if mcp_review(&spec, &mode, &approved)? == "confirm" {
        mcp_signature(&spec).map(Some)
    } else {
        Ok(None)
    }
}

#[pyfunction]
pub(super) fn mcp_confirmation_hint<'py>(
    task: &Obj<'py>,
    name: &Obj<'py>,
    sources: &Obj<'py>,
    message: &Obj<'py>,
) -> PyResult<Option<Obj<'py>>> {
    let calls = task.getattr("calls")?;
    let Some(call) = calls.cast::<PyDict>()?.get_item(name)? else {
        return Ok(None);
    };
    let session = call.get_item(0)?;
    let rule = if session.getattr("owner_id")?.is_none() {
        sources
            .call_method1("policy", (session.getattr("sid")?,))?
            .call_method1("get", (call.get_item(1)?,))?
    } else {
        task.py().None().into_bound(task.py())
    };
    let hint = sources.call_method1("effective", (call.get_item(3)?, rule))?;
    if task
        .call_method1("catalog_confirmation", (name,))?
        .is_truthy()?
    {
        hint.set_item(
            "confirm",
            obj!(task.py(),"message"=>message,"when"=>PyList::empty(task.py())),
        )?;
    }
    Ok(Some(hint))
}

#[pyfunction]
pub(super) fn mcp_reached_private<'py>(
    db: &Obj<'py>,
    reached: &Bound<'py, PySet>,
    protected: &Obj<'py>,
) -> PyResult<bool> {
    if !reached
        .call_method1("isdisjoint", (protected,))?
        .is_truthy()?
    {
        return Ok(true);
    }
    let Some((sql, args)) = mcp_reached_query(reached)? else {
        return Ok(false);
    };
    Ok(!db.one(&sql, args)?.is_none())
}

#[pyfunction]
pub(super) fn mcp_adopt_search<'py>(task: &Obj<'py>, kinds: &Obj<'py>) -> PyResult<Obj<'py>> {
    let name = task.getattr("web_search_name")?;
    if name.is_none() {
        return Ok(kinds.clone());
    }
    let names = (name,).into_bound_py_any(task.py())?;
    task.setattr(
        "specs",
        mcp_without_specs(task.getattr("specs")?.cast()?, &names)?,
    )?;
    if kinds.contains("search")? {
        return Ok(kinds.clone());
    }
    let out = PyList::new(task.py(), ["search"])?;
    out.call_method1("extend", (kinds,))?;
    Ok(out.into_any())
}

#[pyfunction]
pub(super) fn mcp_media_source_check<'py>(
    uid: i64,
    section: &Obj<'py>,
    source: &Dict<'py>,
    item: &Obj<'py>,
    checks: (Obj<'py>, Obj<'py>, Obj<'py>, Obj<'py>),
) -> PyResult<Option<&'static str>> {
    let (tools, allowed, stamp, has_url) = checks;
    let sid = source.as_any().get_item("server_id")?;
    let name = source.as_any().get_item("tool")?;
    if !item.get_item("enabled")?.is_truthy()?
        || !tools.call1((section,))?.contains(&name)?
        || !allowed.call1((uid, sid, name))?.is_truthy()?
        || !mcp_source_current(item, source, &stamp)?
    {
        return Ok(Some("changed"));
    }
    if item.get_item("protected")?.is_truthy()?
        && has_url
            .call1((source.as_any().get_item("arguments")?,))?
            .is_truthy()?
    {
        return Ok(Some("url"));
    }
    Ok(None)
}

#[pyfunction]
pub(super) fn mcp_pin_source<'py>(
    source: &Dict<'py>,
    item: &Obj<'py>,
    stamp: &Obj<'py>,
    maximum: usize,
) -> PyResult<Option<Dict<'py>>> {
    let packed = match json_encode(source, true, false, false, None, None) {
        Ok(value) => value,
        Err(err)
            if err.is_instance_of::<PyValueError>(source.py())
                || err.is_instance_of::<pyo3::exceptions::PyRecursionError>(source.py()) =>
        {
            return Ok(None);
        }
        Err(err) => return Err(err),
    };
    if packed.len()? > maximum {
        return Ok(None);
    }
    let out = source.copy()?;
    out.set_item("stamp", stamp.call1((item.get_item("secret_enc")?,))?)?;
    out.set_item("protected", item.get_item("protected")?.is_truthy()?)?;
    Ok(Some(out))
}

#[pyfunction]
pub(super) fn mcp_repeat_target<'py>(
    uid: i64,
    table: &Obj<'py>,
    id: &Obj<'py>,
    target: &Obj<'py>,
    media: &Obj<'py>,
    policy: &Obj<'py>,
    row: &Obj<'py>,
) -> PyResult<bool> {
    let mut private = policy
        .call_method1("record", (table, uid, id))?
        .is_truthy()?;
    if !private {
        for mid in media.try_iter()? {
            let mid = mid?;
            if mid.is_truthy()?
                && policy
                    .call_method1("media_is_protected", (uid, mid))?
                    .is_truthy()?
            {
                private = true;
                break;
            }
        }
    }
    if !private {
        return Ok(true);
    }
    if !target.is_truthy()?
        || !row
            .call1((uid, target.get_item("server_id")?))?
            .get_item("protected")?
            .is_truthy()?
    {
        return Ok(false);
    }
    target.set_item("protected", true)?;
    Ok(true)
}

#[pyfunction]
pub(super) fn mcp_create_ticket<'py>(
    session: &Obj<'py>,
    section: &Obj<'py>,
    kind: &Obj<'py>,
    payload: &Obj<'py>,
    security: Pair<'py>,
    now: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    let (encrypt, digest) = security;
    let stamp = digest.call1((session.getattr("stamp")?.call_method0("decode")?,))?;
    let fields = PyList::new(
        session.py(),
        [
            session.getattr("uid")?,
            session.getattr("sid")?,
            stamp,
            section.clone(),
            kind.clone(),
            now.call0()?,
        ],
    )?;
    fields.call_method1("extend", (payload,))?;
    let packed = json_encode(&fields, false, true, false, None, None)?;
    encrypt.call1((packed,))?.call_method0("decode")
}

#[pyfunction]
fn mcp_read_ticket<'py>(
    uid: &Obj<'py>,
    section: &Obj<'py>,
    encoded: &Obj<'py>,
    kind: &Obj<'py>,
    clock: Pair<'py>,
    security: Pair<'py>,
    row: &Obj<'py>,
) -> PyResult<Pair<'py>> {
    if encoded.len()? > 1024 {
        return Err(PyValueError::new_err(()));
    }
    let (decrypt, digest) = security;
    let raw = decrypt.call1((encoded.call_method0("encode")?,))?;
    let fields = json_decode(&raw)?;
    let (now, ttl) = clock;
    let (sid, stamp, payload) = section_ticket(&fields, uid, section, kind, &now.call0()?, &ttl)?;
    let item = row.call1((uid, sid))?;
    if !item.get_item("enabled")?.is_truthy()?
        || !stamp.eq(digest.call1((item.get_item("secret_enc")?.call_method0("decode")?,))?)?
    {
        return Err(PyValueError::new_err(()));
    }
    Ok((item, payload))
}

#[pyfunction]
pub(super) fn mcp_redeem_ticket<'py>(
    request: &Obj<'py>,
    section: &Obj<'py>,
    encoded: &Obj<'py>,
    kind: &Obj<'py>,
    clock: Pair<'py>,
    security: (Obj<'py>, Obj<'py>, Obj<'py>),
    mcp: &Obj<'py>,
) -> PyResult<Pair<'py>> {
    let py = request.py();
    let uid = request.getattr("state")?.getattr("user")?.getattr("id")?;
    let (decrypt, digest, invalid) = security;
    let (item, payload) = match mcp_read_ticket(
        &uid,
        section,
        encoded,
        kind,
        clock,
        (decrypt, digest),
        &mcp.getattr("row")?,
    ) {
        Err(e)
            if e.matches(py, &invalid)?
                || e.is_instance_of::<PyTypeError>(py)
                || e.is_instance_of::<PyValueError>(py) =>
        {
            return Err(PyErr::from_value(mcp.call_method1(
                "refused",
                ("Результат MCP недоступен", "not_found", 404),
            )?));
        }
        result => result?,
    };
    // Учитываем изменения правил Cleaner после выдачи билета.
    mcp.call_method1("require_destination", (item.get_item("url")?,))?;
    let session = mcp.call_method("Session", (item,), Some(&obj!(py, "uid"=>uid)))?;
    Ok((session, payload))
}

#[pyfunction]
pub(super) fn mcp_model_settings_row<'py>(
    request: &Obj<'py>,
    sid: &Obj<'py>,
    shared: bool,
    require_admin: &Obj<'py>,
    row: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    let py = request.py();
    let owner = if shared {
        require_admin.call1((request,))?;
        py.None().into_bound(py)
    } else {
        request.getattr("state")?.getattr("user")?.getattr("id")?
    };
    row.call((owner, sid), Some(&obj!(py, "own"=>true)))
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(mcp_redeem_ticket, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_model_settings_row, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_confirm_contract, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_confirmation_hint, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_reached_private, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_adopt_search, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_media_source_check, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_pin_source, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_repeat_target, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_create_ticket, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_read_ticket, m)?)?;
    Ok(())
}
