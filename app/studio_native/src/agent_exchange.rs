//! Кадры сервера «Агентов». Сокетом, сроками и отменой в цикле событий управляет сервер.
use crate::agent_turns::agent_turn_request;
use crate::relay::{cli_part, valid_id};
use crate::turn_wire::{turn_choice, turn_support};
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyBool, PyDict, PyString, PyTuple};
use sha2::{Digest, Sha256};
type Value<'py> = Bound<'py, PyAny>;
type Dict<'py> = Bound<'py, PyDict>;
type Delivery<'py> = (Value<'py>, &'static str, usize);
type Plan<'py> = (Value<'py>, Dict<'py>);

#[pyfunction]
pub(super) fn cli_delivery<'py>(
    frame: &Dict<'py>,
    pending: &Dict<'py>,
    discarding: &Dict<'py>,
    free: i64,
    limits: (usize, usize, usize, usize),
    start: &Value<'py>,
) -> PyResult<Option<Delivery<'py>>> {
    let Some((rid, action, first, complete)) = cli_part(frame, pending, discarding, free, limits)?
    else {
        return Ok(None);
    };
    if action != "accept" {
        if action != "invalid" {
            if let Some(request) = pending.get_item(&rid)? {
                request.getattr("task")?.call_method0("cancel")?;
            }
        }
        return Ok(Some((rid, action, 0)));
    }
    let request = if let Some(first) = first {
        let request = start.call1((&rid, first))?;
        pending.set_item(&rid, &request)?;
        request
    } else {
        pending.as_any().get_item(&rid)?
    };
    let chunk = frame.as_any().get_item("body")?;
    let size = chunk.len()?;
    for (name, amount) in [("parts", 1), ("size", size)] {
        request.setattr(name, request.getattr(name)?.add(amount)?)?;
    }
    request.setattr("complete", complete)?;
    request
        .getattr("queue")?
        .call_method1("put_nowait", ((chunk, complete),))?;
    Ok(Some((rid, action, size)))
}

#[pyfunction]
pub(super) fn cli_response<'py>(rid: &Value<'py>, fields: &Dict<'py>) -> PyResult<Dict<'py>> {
    let out = obj!(rid.py(),"t"=>"studio_api","id"=>rid);
    out.update(fields.as_mapping())?;
    Ok(out)
}

/// Признак сессии студии для моста: из него не получить ни дайджест, ни токен сессии.
#[pyfunction]
pub(super) fn agent_session_tag(digest: &str) -> String {
    let hash = Sha256::new()
        .chain_update(b"studio-code\0")
        .chain_update(digest.as_bytes())
        .finalize();
    crate::digests::hex(hash.into())[..32].to_owned()
}

#[pyfunction]
pub(super) fn agent_device_name(row: &Value<'_>, digest: &str) -> PyResult<String> {
    let kind = if !row.is_none() && row.get_item("mobile")?.is_truthy()? {
        "телефон"
    } else {
        "браузер"
    };
    Ok(format!("{kind} {}", &agent_session_tag(digest)[..6]))
}

#[pyfunction]
pub(super) fn agent_request_frame<'py>(
    rid: &Value<'py>,
    op: &Value<'py>,
    session: &Value<'py>,
    args: &Dict<'py>,
) -> PyResult<Dict<'py>> {
    let out = obj!(rid.py(),"t"=>"req","id"=>rid,"op"=>op,"session"=>session);
    out.update(args.as_mapping())?;
    Ok(out)
}

#[pyfunction]
pub(super) fn agent_reply_data<'py>(frame: &Dict<'py>) -> PyResult<Option<Dict<'py>>> {
    if !frame
        .get_item("ok")?
        .is_some_and(|v| v.is(PyBool::new(frame.py(), true)))
    {
        return Ok(None);
    }
    Ok(Some(
        frame
            .get_item("data")?
            .and_then(|v| v.cast_into::<PyDict>().ok())
            .unwrap_or_else(|| PyDict::new(frame.py())),
    ))
}

#[pyfunction]
pub(super) fn agent_pending<'py>(
    pending: &Dict<'py>,
    rid: &Value<'py>,
) -> PyResult<Option<Value<'py>>> {
    if rid.is_instance_of::<PyString>() {
        if let Some(future) = pending.get_item(rid)? {
            if !future.is_none() && !future.call_method0("done")?.is_truthy()? {
                return Ok(Some(future));
            }
        }
    }
    Ok(None)
}

#[pyfunction]
pub(super) fn phone_scope<'py>(
    aid: &Value<'py>,
    item: &Dict<'py>,
) -> PyResult<Option<Bound<'py, PyTuple>>> {
    let Some(turn) = item.get_item("turn")?.filter(valid_id) else {
        return Ok(None);
    };
    let scope = (
        aid,
        item.as_any().get_item("project")?,
        item.as_any().get_item("chat")?,
    );
    (turn, scope).into_pyobject(item.py()).map(Some)
}

#[pyfunction]
pub(super) fn agent_text_valid(body: &Value<'_>, limit: usize) -> PyResult<bool> {
    let text = body.getattr("text")?;
    Ok(text.len()? <= limit
        && (text.call_method0("strip")?.is_truthy()?
            || body.getattr("images")?.is_truthy()?
            || body.getattr("attachments")?.is_truthy()?))
}

#[pyfunction]
pub(super) fn agent_rights(
    access: &Value<'_>,
    engine: &Value<'_>,
    allowed: &Value<'_>,
    features: &Value<'_>,
) -> PyResult<(bool, bool)> {
    if access.is_none() {
        return Ok((false, false));
    }
    if !allowed.get_item(engine)?.contains(access)? {
        return Err(PyValueError::new_err(
            "такого режима доступа нет у помощника",
        ));
    }
    Ok((
        access.eq("danger-full-access")?,
        features.contains(engine)? && !access.eq("default")?,
    ))
}

#[pyfunction]
pub(super) fn agent_turn_plan<'py>(
    op: &str,
    body: &Value<'py>,
    settings: &Dict<'py>,
    hello: &Value<'py>,
    scope: &Bound<'py, PyTuple>,
    files: (Value<'py>, Value<'py>),
    studio_catalog: &Value<'py>,
) -> PyResult<Plan<'py>> {
    let py = body.py();
    let (images, attachments) = files;
    if !hello.is_none() {
        if let Some(reason) = turn_support(
            hello,
            !body.getattr("access")?.is_none(),
            &images,
            &attachments,
        )? {
            return Err(PyValueError::new_err(("unsupported", reason)));
        }
        let engine = scope.as_any().get_item(-1)?;
        let catalog = if engine.eq("studio")? {
            studio_catalog.call0()?
        } else if engine.eq("claude")? {
            hello.clone()
        } else {
            hello.call_method1("get", (engine, PyDict::new(py)))?
        };
        if let Some(issue) =
            turn_choice(&catalog, &body.getattr("model")?, &body.getattr("effort")?)?
        {
            return Err(PyValueError::new_err((issue, "")));
        }
    }
    let mut key = body.getattr("request_id")?;
    if !key.is_none() {
        let mut values = scope.iter().collect::<Vec<_>>();
        values.push(key);
        key = PyTuple::new(py, values)?.into_any();
    }
    let args = agent_turn_request(op, body, settings, hello, &key, &images, &attachments).map_err(
        |e| {
            if e.is_instance_of::<PyValueError>(py) {
                PyValueError::new_err(("invalid", e.value(py).to_string()))
            } else {
                e
            }
        },
    )?;
    Ok((key, args))
}

#[pyfunction]
pub(super) fn agent_shared_args(
    args: &Dict<'_>,
    scope: &Value<'_>,
    project: &Value<'_>,
    op: &str,
    viewer: bool,
    read_ops: &Value<'_>,
) -> PyResult<()> {
    if project.is_none() {
        if !matches!(op, "projects" | "activity") {
            return Err(PyValueError::new_err("project"));
        }
        args.set_item("shared_projects", scope)?;
    } else {
        args.set_item("shared_projects", vec![project])?;
    }
    if viewer {
        if !read_ops.contains(op)?
            || args
                .get_item("additional_directories")?
                .is_some_and(|v| v.is_truthy().unwrap_or(true))
        {
            return Err(PyValueError::new_err("viewer"));
        }
        args.set_item("shared_readonly", true)?;
    }
    Ok(())
}

#[pyfunction]
pub(super) fn agent_notice(aid: i64, project: &str, chat: &str) -> (String, String) {
    (
        format!("code/{aid}/{project}/{chat}"),
        format!("code-{chat}"),
    )
}

#[pyfunction]
pub(super) fn agent_notice_owner<'py>(
    initiators: &Dict<'py>,
    aid: &Value<'py>,
    owner: &Value<'py>,
    project: &Value<'py>,
    chat: &Value<'py>,
    projects: &Value<'py>,
) -> PyResult<Option<Value<'py>>> {
    if let Some(started) = initiators.get_item((aid, project, chat))? {
        let member = started.getattr("user_id")?;
        if !member.is_none() {
            return Ok(projects
                .call1((&member, aid))?
                .contains(project)?
                .then_some(member));
        }
    }
    Ok(Some(owner.clone()))
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(cli_delivery, m)?)?;
    m.add_function(wrap_pyfunction!(cli_response, m)?)?;
    m.add_function(wrap_pyfunction!(agent_session_tag, m)?)?;
    m.add_function(wrap_pyfunction!(agent_device_name, m)?)?;
    m.add_function(wrap_pyfunction!(agent_request_frame, m)?)?;
    m.add_function(wrap_pyfunction!(agent_reply_data, m)?)?;
    m.add_function(wrap_pyfunction!(agent_pending, m)?)?;
    m.add_function(wrap_pyfunction!(phone_scope, m)?)?;
    m.add_function(wrap_pyfunction!(agent_text_valid, m)?)?;
    m.add_function(wrap_pyfunction!(agent_rights, m)?)?;
    m.add_function(wrap_pyfunction!(agent_turn_plan, m)?)?;
    m.add_function(wrap_pyfunction!(agent_shared_args, m)?)?;
    m.add_function(wrap_pyfunction!(agent_notice, m)?)?;
    m.add_function(wrap_pyfunction!(agent_notice_owner, m)?)?;
    Ok(())
}
