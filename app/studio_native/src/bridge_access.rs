//! Записи устройств, параметры обращения к мосту и первая выдача потока сессии.
use crate::{
    agent_dispatch::{bridge_engine, bridge_options},
    agent_feed::device_events,
    bridge_requests::{agent_request_start, agent_session_valid},
    device_catalog::device_event_filter,
    event_feed::{bridge_sse, without_overlay},
    record_access::event_page,
    sqlite::{Db, Obj},
};
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyTuple};
type Dict<'py> = Bound<'py, PyDict>;
type Tuple<'py> = Bound<'py, PyTuple>;
type Controls<'py> = (Obj<'py>, Obj<'py>, Obj<'py>, Obj<'py>);

#[pyfunction]
pub(super) fn bridge_device<'py>(
    db: &Obj<'py>,
    header: &str,
    action: &str,
    digest: &Obj<'py>,
) -> PyResult<Option<Obj<'py>>> {
    let Some(key) = header.strip_prefix("Bearer ").filter(|key| !key.is_empty()) else {
        return Ok(None);
    };
    let sql = match action {
        "active" => {
            if key.chars().count() > 256 {
                return Ok(None);
            }
            "SELECT a.id, a.user_id, a.platform, a.key_hash FROM agents a JOIN users u ON u.id = a.user_id \
             WHERE a.key_hash = ? AND NOT u.disabled"
        }
        // Отключённому владельцу код закрытия выбирает знакомство канала. Отвязка по ключу доступна и ему.
        "link" => "SELECT a.id, a.user_id, a.name, a.key_hash FROM agents a WHERE a.key_hash = ?",
        "remove" => "DELETE FROM agents WHERE key_hash = ? RETURNING id, user_id, name",
        _ => return Err(PyValueError::new_err("device")),
    };
    let row = db.one(sql, (digest.call1((key,))?,))?;
    Ok((!row.is_none()).then_some(row))
}

#[pyfunction]
pub(super) fn bridge_event_history<'py>(
    db: &Obj<'py>,
    uid: &Obj<'py>,
    before: &Obj<'py>,
    kinds: &Obj<'py>,
    maximum: usize,
    page: &Obj<'py>,
) -> PyResult<Dict<'py>> {
    let filters = device_event_filter(before, kinds, maximum)?;
    let (sql, args) = event_page(
        uid,
        page,
        &db.py().None().into_bound(db.py()),
        Some(filters),
    )?;
    let rows = db.all(&sql, args)?;
    device_events(rows.cast()?, page.extract()?)
}

#[pyfunction]
pub(super) fn bridge_request_read<'py>(
    db: &Obj<'py>,
    link: &Obj<'py>,
    args: &Dict<'py>,
    identity: (i64, i64, i64),
    op: &str,
    options: (bool, bool, Obj<'py>),
    controls: Controls<'py>,
) -> PyResult<(bool, bool)> {
    let py = db.py();
    let (uid, owner, aid) = identity;
    let (shared, passive, default) = options;
    let (require, configure, available, refuse) = controls;
    let hello = link.getattr("hello")?.cast_into::<PyDict>()?;
    let denied = |code: u16, reason: &str, message: &str| -> PyResult<(bool, bool)> {
        Err(PyErr::from_value(refuse.call1((code, reason, message))?))
    };
    if shared
        && !hello
            .call_method1("get", ("project_sharing",))?
            .is_truthy()?
    {
        return denied(
            409,
            "unsupported",
            "владелец должен обновить мост на компьютере до 0.19.0 для совместной работы",
        );
    }
    let timeout = db
        .one(
            "SELECT computer_pin_timeout FROM users WHERE id = ?",
            (uid,),
        )?
        .get_item(0)?;
    let reads = match bridge_options(
        args,
        &hello,
        op,
        passive,
        uid.into_pyobject(py)?.as_any(),
        &timeout,
        &default,
    ) {
        Ok(reads) => reads,
        Err(error) if error.is_instance_of::<PyValueError>(py) => {
            return denied(409, "unsupported", &error.value(py).to_string());
        }
        Err(error) => return Err(error),
    };
    if args.call_method1("get", ("engine",))?.eq("studio")? {
        require.call1((uid, owner))?;
        if matches!(op, "state" | "turn") {
            let android = hello.call_method1("get", ("android_v1", false))?;
            configure.call((uid, aid, op, args), Some(&obj!(py,"android"=>android)))?;
        }
    }
    if !agent_request_start(link, args, reads, uid, owner, &available)? {
        return denied(429, "busy", "Дождитесь завершения чтения настроек");
    }
    Ok(reads)
}

#[pyfunction]
pub(super) fn bridge_chat_engine<'py>(
    db: &Obj<'py>,
    selected: &Obj<'py>,
    project: &Obj<'py>,
    agent: &Obj<'py>,
    chat: &Obj<'py>,
) -> PyResult<String> {
    let row = if chat.is_none() {
        db.py().None().into_bound(db.py())
    } else {
        db.one("SELECT engine, project FROM code_chats WHERE user_id = ? AND agent_id = ? AND session_id = ?",
            (agent.get_item("user_id")?,agent.get_item("id")?,chat))?
    };
    bridge_engine(
        selected,
        project,
        &row,
        !chat.is_none(),
        agent.get_item("platform")?.eq("android")?,
    )
}

#[pyfunction]
pub(super) fn bridge_session_user<'py>(
    db: &Obj<'py>,
    digest: &Obj<'py>,
    now: &Obj<'py>,
    while_locked: bool,
    locked: &Obj<'py>,
) -> PyResult<Option<Obj<'py>>> {
    let row = db.one(
        "SELECT u.disabled, s.expires, s.user_id FROM sessions s \
        JOIN users u ON u.id = s.user_id WHERE s.digest = ?",
        (digest,),
    )?;
    if !agent_session_valid(&row, now.call0()?.extract()?, while_locked, locked, digest)? {
        return Ok(None);
    }
    Ok(Some(row.get_item("user_id")?))
}

pub(super) fn checked<'py>(
    check: &Obj<'py>,
    digest: &Obj<'py>,
    access: &Obj<'py>,
    studio: bool,
) -> PyResult<bool> {
    check
        .call((digest, access), Some(&obj!(check.py(),"studio"=>studio)))?
        .is_truthy()
}

#[pyfunction]
pub(super) fn bridge_first_event<'py>(
    first: Option<&Tuple<'py>>,
    digest: &Obj<'py>,
    access: &Obj<'py>,
    studio: bool,
    check: &Obj<'py>,
) -> PyResult<(Option<String>, bool)> {
    let shared = !access.is_none();
    let needs_check = studio
        || shared
        || match first {
            Some(first) => first.get_item(0)?.eq("unsent")?,
            None => false,
        };
    if needs_check && !checked(check, digest, access, studio)? {
        return Ok((Some(bridge_sse("closed", &PyDict::new(check.py()))?), true));
    }
    let Some(first) = first else {
        return Ok((None, false));
    };
    let kind = first.get_item(0)?;
    let mut data = first.get_item(1)?;
    if shared {
        data = without_overlay(data.cast()?)?.into_any();
    }
    Ok((Some(bridge_sse(kind.extract()?, &data)?), false))
}

#[pyfunction]
fn bridge_idle_events<'py>(
    unsent: &Obj<'py>,
    digest: &Obj<'py>,
    access: &Obj<'py>,
    studio: bool,
    check: &Obj<'py>,
) -> PyResult<Vec<String>> {
    let py = check.py();
    if (studio || unsent.is_truthy()?) && !checked(check, digest, access, studio)? {
        return Ok(vec![bridge_sse("closed", &PyDict::new(py))?]);
    }
    let mut result = Vec::new();
    if unsent.is_truthy()? {
        result.push(bridge_sse("unsent", obj!(py,"unsent"=>unsent).as_any())?);
    }
    result.push(bridge_sse("idle", &PyDict::new(py))?);
    Ok(result)
}

#[pyfunction]
fn bridge_request_log<'py>(
    request: &Obj<'py>,
    agent: &Obj<'py>,
    kind: &str,
    member: &Obj<'py>,
    device: &Obj<'py>,
    ip: &Obj<'py>,
    record: &Obj<'py>,
) -> PyResult<()> {
    let py = request.py();
    let uid = request.getattr("state")?.getattr("user")?.getattr("id")?;
    let aid = agent.get_item("id")?;
    let name = agent.get_item("name")?;
    let info = obj!(py,"device"=>device.call1((request,))?,"ip"=>ip.call1((request,))?);
    record.call((&uid, &aid, &name, kind), Some(&info))?;
    if kind == "session_start" {
        let owner = agent.get_item("user_id")?;
        if owner.ne(uid)? {
            record.call((owner, aid, name, kind), Some(&obj!(py,"device"=>member)))?;
        }
    }
    Ok(())
}

#[pyfunction]
fn bridge_metadata_request<'py>(
    link: &Obj<'py>,
    pid: &Obj<'py>,
) -> PyResult<(&'static str, Dict<'py>)> {
    let options = PyDict::new(pid.py());
    if pid.is_truthy()? {
        options.set_item("project", pid)?;
    }
    let activity = link.is_truthy()?
        && link
            .getattr("hello")?
            .call_method1("get", ("project_activity",))?
            .is_truthy()?;
    Ok((if activity { "activity" } else { "projects" }, options))
}

#[pyfunction]
pub(super) fn bridge_metadata_access<'py>(
    request: &Obj<'py>,
    aid: i64,
    links: &Dict<'py>,
    check: &Obj<'py>,
    own: &Obj<'py>,
) -> PyResult<(&'static str, Dict<'py>)> {
    let py = request.py();
    let query = request
        .getattr("query_params")?
        .call_method1("get", ("project",))?;
    let pid = if query.is_truthy()? {
        query
    } else {
        request
            .getattr("path_params")?
            .call_method1("get", ("pid",))?
    };
    if !pid.is_none() {
        check.call1((&pid,))?;
    }
    own.call((request, aid), Some(&obj!(py,"shared"=>true,"pid"=>&pid)))?;
    bridge_metadata_request(&links.call_method1("get", (aid,))?, &pid)
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(bridge_metadata_access, m)?)?;
    m.add_function(wrap_pyfunction!(bridge_device, m)?)?;
    m.add_function(wrap_pyfunction!(bridge_event_history, m)?)?;
    m.add_function(wrap_pyfunction!(bridge_request_read, m)?)?;
    m.add_function(wrap_pyfunction!(bridge_chat_engine, m)?)?;
    m.add_function(wrap_pyfunction!(bridge_session_user, m)?)?;
    m.add_function(wrap_pyfunction!(bridge_first_event, m)?)?;
    m.add_function(wrap_pyfunction!(bridge_idle_events, m)?)?;
    m.add_function(wrap_pyfunction!(bridge_request_log, m)?)?;
    m.add_function(wrap_pyfunction!(bridge_metadata_request, m)?)?;
    Ok(())
}
