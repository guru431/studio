//! Проверки маршрутов проекта, повторное разрешение выдачи ответа и история чатов.
use crate::{
    bridge_access::bridge_session_user,
    bridge_requests::agent_request_args,
    device_catalog::hex_id,
    events::chat_id,
    project_membership::member_request_scope,
    sqlite::{Db, Obj},
    workspace_actions::{agent_chat_insert, agent_chat_state},
};
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyString, PyTuple};

type Dict<'py> = Bound<'py, PyDict>;
type Triple<'py> = (Obj<'py>, Obj<'py>, Obj<'py>);

pub(super) fn deny<T>(refuse: &Obj<'_>, status: u16, code: &str, message: &str) -> PyResult<T> {
    Err(PyErr::from_value(refuse.call1((status, code, message))?))
}

pub(super) fn project_ids(pid: &Obj<'_>, chat: &Obj<'_>, refuse: &Obj<'_>) -> PyResult<()> {
    if !hex_id(pid, 16) {
        return deny(refuse, 422, "project", "неверный проект");
    }
    if !chat.is_none() && !chat_id(chat) {
        return deny(refuse, 422, "chat", "неверный чат");
    }
    Ok(())
}

#[pyfunction]
pub(super) fn workspace_project<'py>(
    request: &Obj<'py>,
    aid: &Obj<'py>,
    pid: &Obj<'py>,
    chat: &Obj<'py>,
    edit: bool,
    capability: &Obj<'py>,
    checks: (Obj<'py>, Obj<'py>, Obj<'py>, Obj<'py>),
) -> PyResult<Obj<'py>> {
    let (lookup, editable, require, refuse) = checks;
    let agent = lookup.call1((request, aid))?;
    project_ids(pid, chat, &refuse)?;
    // Порядок важен для наблюдателей у прежних мостов.
    if edit {
        editable.call1((request, aid, pid))?;
    }
    if !capability.is_none() {
        require.call1((aid, capability))?;
    }
    Ok(agent)
}

#[pyfunction]
pub(super) fn workspace_response_ready<'py>(
    request: &Obj<'py>,
    aid: &Obj<'py>,
    checks: Triple<'py>,
) -> PyResult<()> {
    let (lookup, session, refuse) = checks;
    lookup.call1((request, aid))?;
    if !session
        .call1((request.getattr("state")?.getattr("digest")?,))?
        .is_truthy()?
    {
        return deny(&refuse, 409, "closed", "Сеанс Студии закрыт");
    }
    Ok(())
}

#[pyfunction]
pub(super) fn workspace_request_scope<'py>(
    request: &Obj<'py>,
    aid: i64,
    op: &str,
    args: &Dict<'py>,
    passive: bool,
    access: &Obj<'py>,
    checks: (Obj<'py>, Obj<'py>, Obj<'py>, String),
) -> PyResult<(bool, Obj<'py>, Obj<'py>, Option<Obj<'py>>)> {
    let py = request.py();
    let (engine, require, refuse, invalid) = checks;
    let passive = passive
        || request
            .getattr("headers")?
            .call_method1("get", ("x-studio-passive",))?
            .eq("1")?;
    let pid = match args.get_item("project")? {
        Some(pid) if pid.is_truthy()? => pid,
        _ => request
            .getattr("path_params")?
            .call_method1("get", ("pid",))?,
    };
    let uid = request
        .getattr("state")?
        .getattr("user")?
        .getattr("id")?
        .extract::<i64>()?;
    let shared = matches!(op, "projects" | "activity");
    let agent = access.call_method("agent", (uid, aid, &pid), Some(&obj!(py,"shared"=>shared)))?;
    let scope = match member_request_scope(args, &agent, uid, &pid, op, access) {
        Ok(scope) => scope,
        Err(e) if e.is_instance_of::<PyValueError>(py) => match e.value(py).to_string().as_str() {
            "project" => {
                return Err(PyErr::from_value(refuse.call(
                    (404, "not_found", "нет такого компьютера"),
                    Some(&obj!(py,"computer"=>true)),
                )?));
            }
            "viewer" => {
                return deny(
                    &refuse,
                    403,
                    "readonly",
                    access.getattr("READONLY")?.extract()?,
                );
            }
            _ => return Err(e),
        },
        Err(e) => return Err(e),
    };
    if let Some(issue) = agent_request_args(args, request, aid, &engine, &require, &invalid)? {
        return deny(&refuse, 422, "invalid", &issue);
    }
    Ok((passive, pid, agent, scope))
}

#[pyfunction]
pub(super) fn workspace_delivery<'py>(
    request: &Obj<'py>,
    aid: i64,
    pid: &Obj<'py>,
    shared: bool,
    while_locked: bool,
    success: Option<(Obj<'py>, Obj<'py>, Dict<'py>)>,
    checks: (Obj<'py>, Obj<'py>, Obj<'py>, Obj<'py>, Dict<'py>),
) -> PyResult<()> {
    let (session, access, require, refuse, links) = checks;
    let state = request.getattr("state")?;
    if !session
        .call1((state.getattr("digest")?, while_locked))?
        .is_truthy()?
    {
        return deny(&refuse, 409, "closed", "Сеанс Студии закрыт");
    }
    if let Some((agent, link, _)) = &success {
        if agent.get_item("platform")?.eq("android")? {
            access.call_method1("owner", (request, aid))?;
            if !links.get_item(aid)?.is_some_and(|active| active.is(link)) {
                return deny(&refuse, 409, "offline", "Телефон переподключился");
            }
        }
    }
    let uid = state.getattr("user")?.getattr("id")?;
    if shared {
        access.call_method(
            "agent",
            (&uid, aid, pid),
            Some(&obj!(request.py(),"shared"=>pid.is_none())),
        )?;
    }
    if let Some((agent, _, args)) = success {
        if args.call_method1("get", ("engine",))?.eq("studio")? {
            require.call1((uid, agent.get_item("user_id")?))?;
        }
    }
    Ok(())
}

#[pyfunction]
pub(super) fn workspace_stream_user<'py>(
    db: &Obj<'py>,
    digest: &Obj<'py>,
    access: &Obj<'py>,
    studio: bool,
    clock: &Obj<'py>,
    checks: Triple<'py>,
) -> PyResult<bool> {
    let (locked, agent, available) = checks;
    let Some(uid) = bridge_session_user(db, digest, clock, false, &locked)? else {
        return Ok(false);
    };
    let owner = if access.is_none() {
        uid.clone()
    } else {
        agent
            .call1((&uid, access.get_item(0)?, access.get_item(1)?))?
            .get_item("user_id")?
    };
    Ok(!studio || available.call1((uid, owner))?.is_truthy()?)
}

#[pyfunction]
pub(super) fn workspace_grants_expired<'py>(db: &Obj<'py>, now: &Obj<'py>) -> PyResult<bool> {
    Ok(!db.getattr("in_transaction")?.is_truthy()?
        && !db
            .one(
                "SELECT 1 FROM project_members WHERE expires <= ? LIMIT 1",
                (now.call0()?,),
            )?
            .is_none())
}

#[pyfunction]
pub(super) fn workspace_change_role<'py>(
    db: &Obj<'py>,
    update: &Bound<'py, PyTuple>,
) -> PyResult<bool> {
    db.call_method1("execute", update)?
        .getattr("rowcount")?
        .is_truthy()
}

#[pyfunction]
fn workspace_completed<'py>(
    db: &Obj<'py>,
    aid: &Obj<'py>,
    pid: &Obj<'py>,
    chat: &Obj<'py>,
    finished: &Obj<'py>,
    token: &Obj<'py>,
    now: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    let revision = token.call1((16,))?;
    let stamp = if finished.is_none() {
        now.call0()?
    } else {
        finished.clone()
    };
    db.run("INSERT INTO code_attention(agent_id, project, chat, revision, finished, seen) VALUES (?, ?, ?, ?, ?, 0) \
        ON CONFLICT(agent_id, chat) DO UPDATE SET project = excluded.project, revision = excluded.revision, \
        finished = excluded.finished, seen = 0",(aid,pid,chat,&revision,stamp))?;
    Ok(revision)
}

#[pyfunction]
fn workspace_clear_attention<'py>(db: &Obj<'py>, aid: &Obj<'py>, chat: &Obj<'py>) -> PyResult<()> {
    db.run(
        "DELETE FROM code_attention WHERE agent_id = ? AND chat = ?",
        (aid, chat),
    )?;
    Ok(())
}

#[pyfunction]
fn workspace_revision<'py>(
    db: &Obj<'py>,
    aid: &Obj<'py>,
    pid: &Obj<'py>,
    chat: &Obj<'py>,
) -> PyResult<Option<Obj<'py>>> {
    let row = db.one(
        "SELECT revision FROM code_attention WHERE agent_id = ? AND project = ? AND chat = ?",
        (aid, pid, chat),
    )?;
    if row.is_none() {
        Ok(None)
    } else {
        Ok(Some(row.get_item("revision")?))
    }
}

#[pyfunction]
pub(super) fn workspace_chat_known<'py>(
    db: &Obj<'py>,
    uid: &Obj<'py>,
    aid: &Obj<'py>,
    pid: &Obj<'py>,
    chat: &Obj<'py>,
    studio: bool,
) -> PyResult<bool> {
    let row=db.one("SELECT origin FROM code_chats WHERE user_id = ? AND agent_id = ? AND project = ? AND session_id = ?",
        (uid,aid,pid,chat))?;
    Ok(!row.is_none() && (!studio || row.get_item("origin")?.eq("studio")?))
}

#[pyfunction]
pub(super) fn workspace_chat_update<'py>(
    db: &Obj<'py>,
    scope: (i64, i64, String, String),
    state: &str,
    engine: &str,
    now: &Obj<'py>,
    create: bool,
) -> PyResult<bool> {
    let (sql, args) = agent_chat_state(scope, state, engine, now, create)?;
    db.run(sql, args)?.getattr("rowcount")?.is_truthy()
}

#[pyfunction]
pub(super) fn workspace_fork_chat<'py>(
    db: &Obj<'py>,
    scope: (i64, i64, String, Obj<'py>, String),
    data: &Dict<'py>,
    now: &Obj<'py>,
    actor: &Obj<'py>,
    check: &Obj<'py>,
    refuse: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    let (uid, aid, pid, chat, engine) = scope;
    let child = data.call_method1("get", ("chat",))?;
    if !child.is_instance_of::<PyString>() || child.eq(chat)? {
        return deny(refuse, 502, "bridge", "Мост не создал независимый чат");
    }
    if !chat_id(&child) {
        return deny(refuse, 422, "chat", "неверный чат");
    }
    check.call1((actor,))?;
    check.call1((uid,))?;
    let (sql, args) = agent_chat_insert(uid, aid, &pid, &child, now, &engine, false)?;
    db.run(sql, args)?;
    Ok(child)
}

#[pyfunction]
pub(super) fn workspace_edit_prompt<'py>(
    db: &Obj<'py>,
    request: &Obj<'py>,
    aid: &Obj<'py>,
    pid: &Obj<'py>,
    chat: &Obj<'py>,
    access: &Obj<'py>,
    checks: (Obj<'py>, Obj<'py>, Obj<'py>, Obj<'py>),
) -> PyResult<()> {
    let (now, engine, capability, refuse) = checks;
    access.call_method1("owner", (request, aid))?;
    let sql = format!(
        "SELECT 1 FROM project_members m WHERE agent_id = ? AND project = ? AND {} LIMIT 1",
        access.getattr("LIVE")?
    );
    if db.one(&sql, (aid, pid, now.call0()?))?.is_truthy()? {
        return deny(
            &refuse,
            409,
            "unsupported",
            "Изменение истории доступно в личных проектах",
        );
    }
    if engine.call1((request, aid, chat))?.ne("codex")? {
        return deny(
            &refuse,
            409,
            "unsupported",
            "Этот помощник не поддерживает замену отправленного сообщения",
        );
    }
    capability.call1((aid, "codex_prompt_revert"))?;
    Ok(())
}

#[pyfunction]
pub(super) fn workspace_turn_engine<'py>(
    request: &Obj<'py>,
    scope: Triple<'py>,
    op: &str,
    body: &Obj<'py>,
    link: &Obj<'py>,
    checks: (Obj<'py>, Obj<'py>, Obj<'py>, Obj<'py>, Obj<'py>),
) -> PyResult<Obj<'py>> {
    let (aid, pid, chat) = scope;
    let (engine, capability, editable, require, refuse) = checks;
    if op == "steer" {
        if !link.is_none()
            && !link
                .getattr("hello")?
                .call_method1("get", ("chat_control",))?
                .is_truthy()?
        {
            return deny(
                &refuse,
                409,
                "unsupported",
                "Обновите мост для отправки уточнений во время работы",
            );
        }
        if body.getattr("mode")?.eq("queue")? {
            capability.call1((&aid, "queue_edit"))?;
        }
    }
    let selected = engine.call1((request, &aid, &chat))?;
    if !body.getattr("replace_message_id")?.is_none() {
        if op != "turn" {
            return deny(
                &refuse,
                422,
                "invalid",
                "Во время хода заменять сообщения нельзя",
            );
        }
        editable.call1((request, &aid, pid, chat))?;
    }
    if selected.ne("claude")? {
        require.call1((aid, &selected))?;
    }
    Ok(selected)
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(workspace_project, m)?)?;
    m.add_function(wrap_pyfunction!(workspace_response_ready, m)?)?;
    m.add_function(wrap_pyfunction!(workspace_request_scope, m)?)?;
    m.add_function(wrap_pyfunction!(workspace_delivery, m)?)?;
    m.add_function(wrap_pyfunction!(workspace_stream_user, m)?)?;
    m.add_function(wrap_pyfunction!(workspace_grants_expired, m)?)?;
    m.add_function(wrap_pyfunction!(workspace_change_role, m)?)?;
    m.add_function(wrap_pyfunction!(workspace_completed, m)?)?;
    m.add_function(wrap_pyfunction!(workspace_clear_attention, m)?)?;
    m.add_function(wrap_pyfunction!(workspace_revision, m)?)?;
    m.add_function(wrap_pyfunction!(workspace_chat_known, m)?)?;
    m.add_function(wrap_pyfunction!(workspace_chat_update, m)?)?;
    m.add_function(wrap_pyfunction!(workspace_fork_chat, m)?)?;
    m.add_function(wrap_pyfunction!(workspace_edit_prompt, m)?)?;
    m.add_function(wrap_pyfunction!(workspace_turn_engine, m)?)?;
    Ok(())
}
