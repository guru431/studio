//! Права, вкладки и выдачи совместных проектов. Очистка памяти и оповещение
//! наблюдателей выполняются только после успешной фиксации отзыва в SQLite.
use crate::{
    async_task::{Task, Value},
    project_membership::{member_agent, member_role_change},
    project_records::{
        project_expire_grants, project_leave_grants, project_present, project_revoke_grant,
        project_revoked_agents, workspace_change,
    },
    sqlite::{Obj, write},
    workspace_members::{workspace_member_add, workspace_member_left},
    workspace_requests::{workspace_change_role, workspace_grants_expired},
};
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PyTuple};

type Triple<'py> = (Obj<'py>, Obj<'py>, Obj<'py>);
type Four<'py> = (Obj<'py>, Obj<'py>, Obj<'py>, Obj<'py>);
type Dict<'py> = Bound<'py, PyDict>;

fn actor(request: &Obj<'_>) -> PyResult<i64> {
    request
        .getattr("state")?
        .getattr("user")?
        .getattr("id")?
        .extract()
}

fn missing<T>(http: &Obj<'_>) -> PyResult<T> {
    let details = obj!(http.py(),"code"=>"not_found","message"=>"нет такого участника");
    Err(PyErr::from_value(http.call1((404, details))?))
}

#[pyfunction]
fn workspace_apply_action<'py>(
    db: &Obj<'py>,
    request: &Obj<'py>,
    body: &Obj<'py>,
    limits: (usize, usize),
    services: Triple<'py>,
) -> PyResult<i64> {
    let uid = actor(request)?;
    let (check, code, now) = services;
    check.call1((uid,))?;
    let pid = body.getattr("pid")?;
    let options = obj!(db.py(),"shared"=>body.getattr("op")?.eq("panel")?, "pid"=>&pid);
    let agent = code.call_method("own_agent", (request, body.getattr("aid")?), Some(&options))?;
    let member = agent.get_item("user_id")?.ne(uid)?;
    if !pid.is_none() {
        code.call_method1("check_pid", (pid,))?;
    }
    let chat = body.getattr("chat")?;
    if !chat.is_none() {
        code.call_method1("check_chat", (chat,))?;
    }
    write(db, true, || {
        workspace_change(db, uid, body, member, &now.call0()?, limits.0, limits.1)
    })?;
    Ok(uid)
}

#[pyfunction]
pub(super) fn workspace_expire_members(
    db: &Obj<'_>,
    clock: &Obj<'_>,
    wake: &Obj<'_>,
    log: &Obj<'_>,
) -> PyResult<()> {
    if !workspace_grants_expired(db, clock)? {
        return Ok(());
    }
    let grants = write(db, true, || {
        project_expire_grants(db, clock.call0()?.extract()?)
    })?;
    wake.call1((&grants,))?;
    log.call_method1(
        "info",
        ("истекли выдачи доступа к проектам — %d", grants.len()),
    )?;
    Ok(())
}

#[pyfunction]
pub(super) fn workspace_accessible_agent<'py>(
    db: &Obj<'py>,
    uid: i64,
    aid: i64,
    pid: &Obj<'py>,
    shared: bool,
    projects: &Obj<'py>,
    http: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    if let Some(agent) = member_agent(db, uid, aid, pid, shared, projects)? {
        return Ok(agent);
    }
    let detail =
        obj!(db.py(),"code"=>"not_found","message"=>"нет такого компьютера","computer"=>true);
    Err(PyErr::from_value(http.call1((404, detail))?))
}

#[pyfunction]
pub(super) fn workspace_share_check<'py>(
    request: &Obj<'py>,
    aid: i64,
    pid: &Obj<'py>,
    found: Option<&Dict<'py>>,
    services: Triple<'py>,
) -> PyResult<()> {
    let (owner, project, http) = services;
    let row = owner.call1((request, aid))?;
    let py = request.py();
    if let Some(projects) = found {
        if !project_present(projects, pid)? {
            let detail = obj!(py, "code"=>"not_found","message"=>"нет такого проекта");
            return Err(PyErr::from_value(http.call1((404, detail))?));
        }
    } else {
        if row.get_item("platform")?.eq("android")? {
            let detail =
                obj!(py, "code"=>"unsupported","message"=>"Телефон доступен только владельцу");
            return Err(PyErr::from_value(http.call1((409, detail))?));
        }
        project.call1((pid,))?;
    }
    Ok(())
}

#[pyfunction]
pub(super) fn workspace_withdraw<'py>(
    db: &Obj<'py>,
    request: &Obj<'py>,
    grant: (i64, &str, i64),
    services: Four<'py>,
) -> PyResult<bool> {
    let (owner, wake, journal, log) = services;
    let (aid, pid, uid) = grant;
    let row = owner.call1((request, aid))?;
    let found = write(db, true, || project_revoke_grant(db, aid, pid, uid))?;
    wake.call1((PyList::new(db.py(), [grant])?,))?;
    if found {
        journal.call1((request, row, "remove"))?;
        log.call_method1(
            "info",
            (
                "пользователь %d: отозван доступ участника %d к проекту компьютера %d",
                actor(request)?,
                uid,
                aid,
            ),
        )?;
    }
    Ok(found)
}

#[pyfunction]
pub(super) fn workspace_grants_removed<'py>(
    db: &Obj<'py>,
    request: &Obj<'py>,
    grants: &Obj<'py>,
    services: Triple<'py>,
) -> PyResult<()> {
    let (wake, journal, log) = services;
    wake.call1((grants,))?;
    let uid = actor(request)?;
    for row in project_revoked_agents(db, uid, grants)? {
        journal.call1((request, row, "remove"))?;
    }
    if grants.is_truthy()? {
        log.call_method1(
            "info",
            (
                "пользователь %d: отозваны все доступы к проектам компьютеров — %d",
                uid,
                grants.len()?,
            ),
        )?;
    }
    Ok(())
}

#[pyfunction]
pub(super) fn workspace_depart<'py>(
    db: &Obj<'py>,
    request: &Obj<'py>,
    aid: i64,
    hooks: Four<'py>,
    member: &Obj<'py>,
    http: &Obj<'py>,
    log: &Obj<'py>,
) -> PyResult<usize> {
    let uid = actor(request)?;
    let (row, grants) = write(db, true, || project_leave_grants(db, aid, uid))?;
    let count = workspace_member_left(request, aid, &row, &grants, hooks, member, http)?;
    log.call_method1(
        "info",
        (
            "пользователь %d: покинул совместные проекты компьютера %d — %d",
            uid,
            aid,
            count,
        ),
    )?;
    Ok(count)
}

#[pyfunction]
pub(super) fn workspace_invite<'py>(
    db: &Obj<'py>,
    request: &Obj<'py>,
    target: (i64, Obj<'py>),
    body: &Obj<'py>,
    policy: (Dict<'py>, Dict<'py>),
    services: Four<'py>,
    events: Triple<'py>,
) -> PyResult<Dict<'py>> {
    let aid = target.0;
    let (uid, created) =
        workspace_member_add(db, request, target, body, &policy.0, &policy.1, services)?;
    if created {
        let (owner, journal, log) = events;
        journal.call1((request, owner.call1((request, aid))?, "add"))?;
        log.call_method1(
            "info",
            (
                "пользователь %d: выдан доступ участнику %d к проекту компьютера %d",
                actor(request)?,
                uid,
                aid,
            ),
        )?;
    }
    Ok(obj!(db.py(),"id"=>uid))
}

// И повышение, и понижение проверяют ту же выдачу: WHERE включает прежнюю
// роль, время создания и срок. Отзыв и выдача заново за время запроса — 404.
#[pyclass(frozen)]
struct WorkspaceRoleChange {
    row: Py<PyAny>,
    aid: i64,
    uid: i64,
    role: String,
    #[pyo3(get)]
    confirm: bool,
    update: Py<PyTuple>,
}

#[pymethods]
impl WorkspaceRoleChange {
    #[new]
    fn new<'py>(
        db: &Obj<'py>,
        request: &Obj<'py>,
        target: (i64, Obj<'py>, i64),
        role: String,
        checks: Four<'py>,
    ) -> PyResult<Self> {
        let (aid, pid, uid) = target;
        let (owner, project, expire, http) = checks;
        let row = owner.call1((request, aid))?;
        project.call1((&pid,))?;
        expire.call0()?;
        let Some((confirm, update)) = member_role_change(db, aid, &pid, uid, &role)? else {
            return missing(&http);
        };
        Ok(Self {
            row: row.unbind(),
            aid,
            uid,
            role,
            confirm,
            update: update.into_pyobject(db.py())?.unbind(),
        })
    }

    fn apply<'py>(
        &self,
        db: &Obj<'py>,
        request: &Obj<'py>,
        services: Four<'py>,
    ) -> PyResult<Dict<'py>> {
        let py = db.py();
        let (expire, http, journal, log) = services;
        if self.confirm {
            expire.call0()?;
        }
        if !workspace_change_role(db, self.update.bind(py))? {
            return missing(&http);
        }
        journal.call1((request, self.row.bind(py), "add"))?;
        log.call_method1(
            "info",
            (
                "пользователь %d: роль участника %d проекта компьютера %d изменена",
                actor(request)?,
                self.uid,
                self.aid,
            ),
        )?;
        Ok(obj!(py,"role"=>&self.role))
    }
}

#[pyfunction]
fn workspace_verify_project(request: Value, aid: i64, pid: Value) -> Task {
    Task::new(move |io| async move {
        let services = Python::attach(|py| -> PyResult<_> {
            let m = py.import("project_access")?;
            let checks = (
                m.getattr("owner")?,
                py.import("claude_code")?.getattr("check_pid")?,
                m.getattr("HTTPException")?,
            );
            workspace_share_check(request.bind(py), aid, pid.bind(py), None, checks.clone())?;
            Ok((checks.0.unbind(), checks.1.unbind(), checks.2.unbind()))
        })?;
        let projects = io
            .wait(|py| {
                py.import("claude_code")?
                    .call_method1("ask", (&request, aid, "projects"))
            })
            .await?;
        Python::attach(|py| {
            let checks = (
                services.0.into_bound(py),
                services.1.into_bound(py),
                services.2.into_bound(py),
            );
            workspace_share_check(
                request.bind(py),
                aid,
                pid.bind(py),
                Some(projects.bind(py).cast()?),
                checks,
            )?;
            Ok(py.None())
        })
    })
}

#[pyfunction]
fn workspace_change_member(request: Value, aid: i64, pid: Value, uid: i64, role: String) -> Task {
    Task::new(move |io| async move {
        let change = Python::attach(|py| {
            let m = py.import("project_access")?;
            WorkspaceRoleChange::new(
                &py.import("state")?.getattr("DB")?,
                request.bind(py),
                (aid, pid.bind(py).clone(), uid),
                role,
                (
                    m.getattr("owner")?,
                    py.import("claude_code")?.getattr("check_pid")?,
                    m.getattr("expire")?,
                    m.getattr("HTTPException")?,
                ),
            )
        })?;
        if change.confirm {
            io.wait(|py| {
                py.import("project_access")?
                    .call_method1("_check", (&request, aid, pid))
            })
            .await?;
        }
        Python::attach(|py| {
            let m = py.import("project_access")?;
            let view = change.apply(
                &m.getattr("state")?.getattr("DB")?,
                request.bind(py),
                (
                    m.getattr("expire")?,
                    m.getattr("HTTPException")?,
                    m.getattr("_journal")?,
                    m.getattr("log")?,
                ),
            )?;
            Ok(view.into_any().unbind())
        })
    })
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(workspace_verify_project, m)?)?;
    m.add_function(wrap_pyfunction!(workspace_change_member, m)?)?;
    m.add_class::<WorkspaceRoleChange>()?;
    m.add_function(wrap_pyfunction!(workspace_apply_action, m)?)?;
    m.add_function(wrap_pyfunction!(workspace_expire_members, m)?)?;
    m.add_function(wrap_pyfunction!(workspace_accessible_agent, m)?)?;
    m.add_function(wrap_pyfunction!(workspace_share_check, m)?)?;
    m.add_function(wrap_pyfunction!(workspace_withdraw, m)?)?;
    m.add_function(wrap_pyfunction!(workspace_grants_removed, m)?)?;
    m.add_function(wrap_pyfunction!(workspace_depart, m)?)?;
    m.add_function(wrap_pyfunction!(workspace_invite, m)?)?;
    Ok(())
}
