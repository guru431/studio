//! Проверка рабочего места после декодирования вложений и после ответа моста.
use crate::agent_commands::agent_turn_files;
use crate::agent_exchange::agent_turn_plan;
use crate::bridge_access::bridge_chat_engine;
use crate::bridge_requests::agent_request_result;
use crate::device_requests::device_turn_count;
use crate::sqlite::Obj;
use crate::workspace_previews::denied;
use crate::workspace_requests::{workspace_delivery, workspace_turn_engine};
use pyo3::exceptions::{PyOverflowError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PyTuple};
type List<'py> = Bound<'py, PyList>;
type Dict<'py> = Bound<'py, PyDict>;
type Tuple<'py> = Bound<'py, PyTuple>;
type Pair<'py> = (Obj<'py>, Obj<'py>);
type Triple<'py> = (Obj<'py>, Obj<'py>, Obj<'py>);
type Four<'py> = (Obj<'py>, Obj<'py>, Obj<'py>, Obj<'py>);
type Five<'py> = (Obj<'py>, Obj<'py>, Obj<'py>, Obj<'py>, Obj<'py>);
type Planned<'py> = (Tuple<'py>, Obj<'py>, Dict<'py>);

#[pyfunction]
fn workspace_engine<'py>(
    db: &Obj<'py>,
    request: &Obj<'py>,
    aid: i64,
    chat: &Obj<'py>,
    engines: &Obj<'py>,
    checks: Triple<'py>,
) -> PyResult<String> {
    let (own, require, refuse) = checks;
    let selected = request
        .getattr("query_params")?
        .call_method1("get", ("engine",))?;
    if !selected.is_none() && !engines.contains(&selected)? {
        return Err(denied(&refuse, 422, "engine", "неверный помощник"));
    }
    let agent = own.call1((request, aid))?;
    let pid = request
        .getattr("path_params")?
        .call_method1("get", ("pid",))?;
    let engine = match bridge_chat_engine(db, &selected, &pid, &agent, chat) {
        Err(e) if e.is_instance_of::<PyValueError>(db.py()) => {
            let args = e.value(db.py()).getattr("args")?;
            return Err(PyErr::from_value(refuse.call1(args.cast::<PyTuple>()?)?));
        }
        result => result?,
    };
    if engine == "studio" {
        require.call1((
            request.getattr("state")?.getattr("user")?.getattr("id")?,
            agent.get_item("user_id")?,
        ))?;
    }
    Ok(engine)
}

#[pyfunction]
fn workspace_turn_files<'py>(
    images: &List<'py>,
    attachments: &List<'py>,
    maximum: usize,
    total: usize,
    refuse: &Obj<'py>,
) -> PyResult<(List<'py>, List<'py>)> {
    let py = images.py();
    match agent_turn_files(images, attachments, maximum, total) {
        Err(e) if e.is_instance_of::<PyValueError>(py) => Err(denied(
            refuse,
            422,
            "invalid",
            e.value(py).str()?.extract()?,
        )),
        Err(e) if e.is_instance_of::<PyOverflowError>(py) => Err(denied(
            refuse,
            413,
            "too_large",
            e.value(py).str()?.extract()?,
        )),
        other => other,
    }
}

#[pyfunction]
#[allow(clippy::too_many_arguments)]
fn workspace_turn_request<'py>(
    request: &Obj<'py>,
    target: Triple<'py>,
    op: &str,
    body: &Obj<'py>,
    files: Pair<'py>,
    checks: Five<'py>,
    settings: Four<'py>,
    messages: Pair<'py>,
) -> PyResult<Planned<'py>> {
    let py = request.py();
    let (aid, pid, chat) = target;
    let (bridge, before, options, catalog) = settings;
    let link = bridge.getattr("LINKS")?.call_method1("get", (&aid,))?;
    let refuse = checks.4.clone();
    if !link.is(&before) {
        device_turn_count(&link, &bridge, &files.0, &files.1, &refuse)?
    }
    let engine = workspace_turn_engine(
        request,
        (aid.clone(), pid.clone(), chat.clone()),
        op,
        body,
        &link,
        checks,
    )?;
    let args = options.call1((&aid, &engine, body, request))?;
    let user = request.getattr("state")?.getattr("user")?.getattr("id")?;
    let scope = PyTuple::new(py, [user, aid, pid, chat, engine])?;
    let hello = if link.is_truthy()? {
        link.getattr("hello")?
    } else {
        py.None().into_bound(py)
    };
    match agent_turn_plan(op, body, args.cast()?, &hello, &scope, files, &catalog) {
        Err(e) if e.is_instance_of::<PyValueError>(py) => {
            let (issue, reason): (String, Obj<'py>) = e.value(py).getattr("args")?.extract()?;
            let message = match issue.as_str() {
                "model" => messages.0,
                "effort" => messages.1,
                _ => reason,
            };
            let status = if issue == "unsupported" { 409 } else { 422 };
            Err(PyErr::from_value(refuse.call1((status, issue, message))?))
        }
        other => {
            let (key, args) = other?;
            Ok((scope, key, args))
        }
    }
}

#[pyfunction]
#[allow(clippy::too_many_arguments)]
pub(super) fn workspace_received<'py>(
    request: &Obj<'py>,
    aid: i64,
    target: Pair<'py>,
    flags: (&str, bool, bool),
    sent: (Obj<'py>, Obj<'py>, Dict<'py>),
    data: &Dict<'py>,
    checks: Five<'py>,
    links: Dict<'py>,
) -> PyResult<Dict<'py>> {
    let (pid, scope) = target;
    let (op, catalog, locked) = flags;
    let (session, access, cli, refuse, error) = checks;
    let agent = sent.0.clone();
    let gate = (
        session,
        access.clone(),
        cli.getattr("require")?,
        refuse,
        links,
    );
    if let Err(e) = workspace_delivery(
        request,
        aid,
        &pid,
        !scope.is_none(),
        locked,
        Some(sent),
        gate,
    ) {
        // Отказ в выдаче не должен разрешить повторное выполнение уже принятой просьбы.
        if e.is_instance(request.py(), &error) {
            e.value(request.py()).setattr("accepted", data)?
        }
        return Err(e);
    }
    let uid = request
        .getattr("state")?
        .getattr("user")?
        .getattr("id")?
        .extract()?;
    let owner = agent.get_item("user_id")?.extract()?;
    agent_request_result(
        data,
        op,
        catalog,
        &scope,
        (uid, owner, aid),
        &cli.getattr("available")?,
        &access.getattr("projects")?,
    )
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(workspace_engine, m)?)?;
    m.add_function(wrap_pyfunction!(workspace_turn_files, m)?)?;
    m.add_function(wrap_pyfunction!(workspace_turn_request, m)?)?;
    m.add_function(wrap_pyfunction!(workspace_received, m)?)?;
    Ok(())
}
