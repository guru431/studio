//! Параметры проектов и хода, лимиты помощников, постановка и подтверждение просьбы.
use crate::{
    agent_turns::{chat_quota, recovered_ids},
    project_files::unsent_messages,
    sqlite::{Db, Obj},
    turn_input::{turn_attachments, turn_images},
    turn_wire::{turn_directories, turn_settings},
    workspace::agent_projects,
    workspace_actions::agent_chat_insert,
};
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyBool, PyDict, PyList, PySet, PyString, PyTuple};
type Dict<'py> = Bound<'py, PyDict>;
type List<'py> = Bound<'py, PyList>;
type Tuple<'py> = Bound<'py, PyTuple>;
type Scope<'py> = (i64, i64, Obj<'py>, Obj<'py>, Obj<'py>);

#[pyfunction]
pub(super) fn agent_project_rows<'py>(
    db: &Obj<'py>,
    items: &Obj<'py>,
    agent: &Obj<'py>,
    uid: i64,
    live: &str,
    now: &Obj<'py>,
    options: (Obj<'py>, usize),
) -> PyResult<Dict<'py>> {
    let py = db.py();
    let aid = agent.get_item("id")?;
    let owner = agent.get_item("user_id")?.eq(uid)?;
    let (counts, maximum) = options;
    let mirrors = if owner {
        counts.call1((&aid,))?.cast_into::<PyDict>()?
    } else {
        PyDict::new(py)
    };
    let shared = PyDict::new(py);
    let rows = db.run(&format!("SELECT project, count(*) FROM project_members m WHERE agent_id = ? AND {live} GROUP BY project"),
        (&aid,now.call0()?))?;
    for row in rows.try_iter()? {
        let row = row?;
        shared.set_item(row.get_item(0)?, row.get_item(1)?)?;
    }
    let grants = PyDict::new(py);
    if !owner {
        let rows = db.run(&format!("SELECT project, role, expires FROM project_members m WHERE agent_id = ? AND user_id = ? AND {live}"),
            (&aid,uid,now.call0()?))?;
        for row in rows.try_iter()? {
            let row = row?;
            grants.set_item(row.get_item("project")?, row)?;
        }
    }
    agent_projects(
        items,
        owner,
        agent.get_item("platform")?.eq("android")?,
        &mirrors,
        &shared,
        &grants,
        maximum,
    )
}

#[pyfunction]
pub(super) fn agent_summary_options<'py>(query: &Obj<'py>) -> PyResult<(Dict<'py>, bool)> {
    let options = PyDict::new(query.py());
    let yes = |name: &str| query.call_method1("get", (name,))?.eq("true");
    for name in ["code_size", "refresh", "remote"] {
        options.set_item(name, yes(name)?)?;
    }
    Ok((options, yes("last_message")?))
}

#[pyfunction]
pub(super) fn agent_install_state<'py>(link: &Obj<'py>, data: &Dict<'py>) -> PyResult<Dict<'py>> {
    let state = data.call_method1("get", ("state",))?;
    if !matches!(state.extract::<&str>(), Ok("installing" | "ready")) {
        return Err(PyValueError::new_err("state"));
    }
    if link.is_truthy()? {
        let hello = link.getattr("hello")?;
        if !hello.call_method1("get", ("studio",))?.is_truthy()? {
            hello.set_item("studio_install", &state)?;
        }
    }
    Ok(obj!(link.py(),"state"=>state))
}

#[pyfunction]
pub(super) fn agent_usage_view<'py>(
    raw: &Obj<'py>,
    validate: &Obj<'py>,
    engine: &str,
    ignored: bool,
    links: &Dict<'py>,
) -> PyResult<Dict<'py>> {
    let py = raw.py();
    let value = validate.call1((raw,))?;
    if !value.getattr("engine")?.eq(engine)? {
        return Err(PyValueError::new_err("engine"));
    }
    let options = obj!(py,"mode"=>"json","exclude_unset"=>true);
    if engine != "claude" {
        options.set_item("exclude", PySet::new(py, ["claude_resets"])?)?;
    }
    let out = PyDict::new(py);
    if ignored {
        out.set_item("model_ignored", true)?;
    }
    let serialized = value.call_method("model_dump", (), Some(&options))?;
    out.call_method1("update", (serialized,))?;
    out.set_item("links", links.as_any().get_item(engine)?)?;
    Ok(out)
}

#[pyfunction]
pub(super) fn agent_search_devices<'py>(db: &Obj<'py>, uid: i64) -> PyResult<List<'py>> {
    let agents = PyList::empty(db.py());
    let rows = db.run(
        "SELECT id, name, user_id, has_pin FROM agents WHERE user_id = ? ORDER BY created, id",
        (uid,),
    )?;
    for row in rows.try_iter()? {
        let data = PyDict::new(db.py());
        data.call_method1("update", (row?,))?;
        agents.append(data)?;
    }
    Ok(agents)
}

#[pyfunction]
pub(super) fn agent_create_chat<'py>(
    db: &Obj<'py>,
    scope: Scope<'py>,
    recent: &Obj<'py>,
    now: &Obj<'py>,
    maximum: usize,
) -> PyResult<bool> {
    if !chat_quota(recent, now.extract()?, maximum)? {
        return Ok(false);
    }
    let (uid, aid, pid, chat, engine) = scope;
    let (sql, args) = agent_chat_insert(
        uid,
        aid,
        pid.extract()?,
        &chat,
        now,
        engine.extract()?,
        true,
    )?;
    db.run(sql, args)?;
    // Отказ БД не должен расходовать лимит новых чатов.
    recent.call_method1("append", (now,))?;
    Ok(true)
}

#[pyfunction]
pub(super) fn agent_turn_files<'py>(
    images: &List<'py>,
    items: &List<'py>,
    limit: usize,
    maximum: usize,
) -> PyResult<(List<'py>, List<'py>)> {
    let project = |values: &List<'py>, named: bool| -> PyResult<List<'py>> {
        let out = PyList::empty(values.py());
        for v in values {
            let item = PyDict::new(values.py());
            if named {
                item.set_item("name", v.getattr("name")?)?;
            }
            item.set_item("mime", v.getattr("mime")?)?;
            item.set_item("data", v.getattr("data")?)?;
            out.append(item)?;
        }
        Ok(out)
    };
    let verified = turn_images(&project(images, false)?, limit, maximum)?;
    let files = turn_attachments(&project(items, true)?, &verified, limit, maximum)?;
    Ok((verified, files))
}

#[pyfunction]
pub(super) fn agent_extra_settings<'py>(
    link: &Obj<'py>,
    aid: i64,
    engine: &str,
    body: &Obj<'py>,
    feature: &Obj<'py>,
    capability: &Obj<'py>,
) -> PyResult<Dict<'py>> {
    let android = link.is_truthy()?
        && link
            .getattr("hello")?
            .call_method1("get", ("android_v1",))?
            .is_truthy()?;
    let (extra, required) = turn_settings(android, engine, body)?;
    if let Some(name) = required {
        if name == "directories" {
            feature.call1((aid, engine, name))?;
        } else {
            capability.call1((aid, name))?;
        }
    }
    if let Some(directories) = extra.get_item("additional_directories")? {
        if directories.is_truthy()? && !turn_directories(&directories)? {
            return Err(PyValueError::new_err(
                "Нужны полные пути каталогов без шаблонов",
            ));
        }
    }
    Ok(extra)
}

#[pyfunction]
pub(super) fn agent_start_turn<'py>(
    db: &Obj<'py>,
    request: &Obj<'py>,
    agent: &Obj<'py>,
    scope: Scope<'py>,
    bridge: &Obj<'py>,
    window: &Obj<'py>,
) -> PyResult<Tuple<'py>> {
    let (uid, aid, pid, chat, _) = scope;
    db.run(
        "UPDATE code_chats SET new_draft = 0 WHERE agent_id = ? AND project = ? AND session_id = ?",
        (aid, &pid, &chat),
    )?;
    let owner = agent.get_item("user_id")?.eq(uid)?;
    // Быстрый done может прийти до ответа. Резервируем обе записи и очередь до отправки просьбы.
    let initiator =
        bridge.call_method1("initiated", (aid, &chat, (!owner).then_some(uid), &pid))?;
    let intent = bridge.call_method1("owner_turn", (aid, &chat, &pid, owner.then_some(request)))?;
    let tag = bridge.call_method1("tag", (request.getattr("state")?.getattr("digest")?,))?;
    let queue = bridge.call_method1(
        "watch",
        (aid, chat, tag, uid, window.call1((request,))?, pid),
    )?;
    (initiator, intent.get_item(0)?, intent.get_item(1)?, queue).into_pyobject(db.py())
}

#[pyfunction]
pub(super) fn agent_accepted_turn<'py>(
    db: &Obj<'py>,
    owner: i64,
    scope: Scope<'py>,
    data: &Dict<'py>,
    accepted: &Obj<'py>,
    now: &Obj<'py>,
) -> PyResult<(&'static str, Dict<'py>)> {
    let (_, aid, pid, chat, engine) = scope;
    let turn = data.get_item("turn")?;
    accepted.call1((turn.as_ref(),))?;
    if engine.eq("studio")? {
        let stamp = now.call0()?;
        db.run("INSERT INTO code_chats(user_id,agent_id,project,session_id,state,created,updated,engine) \
            VALUES(?,?,?,?,'open',?,?,'studio') ON CONFLICT(agent_id,session_id) DO NOTHING",
            (owner,aid,pid,chat,&stamp,&stamp))?;
    }
    Ok((
        "turn",
        obj!(db.py(),"turn"=>turn.filter(|s| s.is_instance_of::<PyString>())),
    ))
}

#[pyfunction]
pub(super) fn agent_ack_options<'py>(
    link: &Obj<'py>,
    body: &Obj<'py>,
) -> PyResult<Option<Dict<'py>>> {
    let items = body.getattr("items")?;
    if !recovered_ids(items.cast()?) {
        return Err(PyValueError::new_err("items"));
    }
    if !link.is_truthy()?
        || !link
            .getattr("hello")?
            .call_method1("get", ("unsent_recovery",))?
            .is_truthy()?
    {
        return Ok(None);
    }
    let options = obj!(body.py(),"items"=>items,"passive"=>true);
    let versions = body.getattr("versions")?;
    if versions.is_truthy()? {
        options.set_item("versions", versions)?;
    }
    Ok(Some(options))
}

#[pyfunction]
pub(super) fn agent_resume<'py>(data: &Dict<'py>, uid: &Obj<'py>) -> PyResult<(bool, Obj<'py>)> {
    let py = data.py();
    let unsent = unsent_messages(&data.call_method1("get", ("unsent",))?, uid)?;
    if !data
        .get_item("running")?
        .is_some_and(|v| v.is(PyBool::new(py, true)))
    {
        return Ok((false, unsent.into_any()));
    }
    let first = if unsent.is_empty() {
        py.None().into_bound(py)
    } else {
        ("unsent", obj!(py,"unsent"=>unsent))
            .into_pyobject(py)?
            .into_any()
    };
    Ok((true, first))
}

#[pyfunction]
pub(super) fn agent_answer_options<'py>(
    link: &Obj<'py>,
    body: &Obj<'py>,
    aid: i64,
    chat: &Obj<'py>,
    pid: &Obj<'py>,
    windows: &Obj<'py>,
) -> PyResult<Dict<'py>> {
    let options = PyDict::new(body.py());
    for name in ["request_id", "decision", "message", "answers"] {
        options.set_item(name, body.getattr(name)?)?;
    }
    if !link.is_none()
        && link
            .getattr("hello")?
            .call_method1("get", ("answer_takeover",))?
            .is_truthy()?
    {
        options.set_item("watched", windows.call1((aid, chat, pid))?)?;
    }
    Ok(options)
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(agent_project_rows, m)?)?;
    m.add_function(wrap_pyfunction!(agent_summary_options, m)?)?;
    m.add_function(wrap_pyfunction!(agent_install_state, m)?)?;
    m.add_function(wrap_pyfunction!(agent_usage_view, m)?)?;
    m.add_function(wrap_pyfunction!(agent_search_devices, m)?)?;
    m.add_function(wrap_pyfunction!(agent_create_chat, m)?)?;
    m.add_function(wrap_pyfunction!(agent_turn_files, m)?)?;
    m.add_function(wrap_pyfunction!(agent_extra_settings, m)?)?;
    m.add_function(wrap_pyfunction!(agent_start_turn, m)?)?;
    m.add_function(wrap_pyfunction!(agent_accepted_turn, m)?)?;
    m.add_function(wrap_pyfunction!(agent_ack_options, m)?)?;
    m.add_function(wrap_pyfunction!(agent_resume, m)?)?;
    m.add_function(wrap_pyfunction!(agent_answer_options, m)?)?;
    Ok(())
}
