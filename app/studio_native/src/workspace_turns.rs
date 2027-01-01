//! Проверка рабочего места после декодирования вложений и после ответа моста.
use crate::agent_exchange::agent_turn_plan;
use crate::bridge_access::bridge_chat_engine;
use crate::bridge_requests::agent_request_result;
use crate::device_requests::device_turn_count;
use crate::sqlite::Obj;
use crate::workspace_previews::denied;
use crate::workspace_requests::{workspace_delivery, workspace_turn_engine};
use crate::{
    agent_commands::{agent_accepted_turn, agent_start_turn, agent_turn_files},
    async_task::{Task, Value},
    bridge_tasks::bridge_abort_turn,
    device_requests::device_turn_body,
};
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
pub(super) fn workspace_engine<'py>(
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

#[pyfunction]
fn workspace_send_turn(request: Value, aid: i64, pid: Value, chat: Value, op: String) -> Task {
    Task::new(move |io| async move {
        let agent = Python::attach(|py| {
            py.import("code_transport")?
                .call_method(
                    "project_request",
                    (&request, aid, &pid, &chat),
                    Some(&obj!(py,"edit"=>true)),
                )
                .map(Bound::unbind)
        })?;
        let raw = io
            .wait(|py| {
                py.import("auth")?.call_method1(
                    "small_body",
                    (&request, py.import("code_chats")?.getattr("TURN_BODY_MAX")?),
                )
            })
            .await?;
        let (body, before) = Python::attach(|py| {
            let c = py.import("code_chats")?;
            device_turn_body(
                &raw.into_bound(py),
                aid,
                &c.getattr("bridge")?,
                &c.getattr("Turn")?.getattr("model_validate")?,
                c.getattr("TEXT_MAX")?.extract()?,
                c.getattr("NO_TEXT")?.extract()?,
                &c.getattr("_refuse")?,
            )
            .map(|(body, link)| (body.unbind(), link.unbind()))
        })?;
        let decoded = io
            .wait(|py| {
                py.import("asyncio")?.call_method1(
                    "to_thread",
                    (
                        py.import("code_chats")?.getattr("_turn_images")?,
                        body.getattr(py, "images")?,
                        body.getattr(py, "attachments")?,
                    ),
                )
            })
            .await?;
        let (scope, key, args) = Python::attach(|py| {
            let c = py.import("code_chats")?;
            let target = (
                aid.into_pyobject(py)?.into_any(),
                pid.bind(py).clone(),
                chat.bind(py).clone(),
            );
            workspace_turn_request(
                request.bind(py),
                target,
                &op,
                &body.into_bound(py),
                decoded.into_bound(py).extract()?,
                (
                    c.getattr("chat_engine")?,
                    c.getattr("require_capability")?,
                    c.getattr("_editable_prompt")?,
                    c.getattr("require_engine")?,
                    c.getattr("_refuse")?,
                ),
                (
                    c.getattr("bridge")?,
                    before.into_bound(py),
                    c.getattr("_agent_settings")?,
                    c.getattr("studio_cli")?.getattr("catalog")?,
                ),
                (c.getattr("NO_MODEL")?, c.getattr("NO_EFFORT")?),
            )
            .map(|(s, k, a)| (s.unbind(), k.unbind(), a.unbind()))
        })?;
        let prior = io
            .wait(|py| py.import("code_chats")?.call_method1("_prior", (&key,)))
            .await?;
        if !Python::attach(|py| prior.is_none(py)) {
            return Python::attach(|py| {
                let (action, data): (Obj<'_>, Obj<'_>) = prior.bind(py).extract()?;
                py.import("code_chats")?
                    .call_method1("_repeated", (request, aid, action, data))
                    .map(Bound::unbind)
            });
        }
        // Квитанция и очередь создаются до отправки. Отказ возвращает обоих адресатов,
        // в том числе при отмене в момент ожидания подтверждения моста.
        let reservation = if op == "steer" {
            None
        } else {
            Some(Python::attach(
                |py| -> PyResult<(Value, Value, Value, Value)> {
                    agent_start_turn(
                        &py.import("state")?.getattr("DB")?,
                        request.bind(py),
                        agent.bind(py),
                        scope.bind(py).extract()?,
                        py.import("bridge")?.as_any(),
                        &py.import("code_chats")?.getattr("_window")?,
                    )?
                    .extract()
                },
            )?)
        };
        let response = io
            .wait(|py| {
                let d = args.into_bound(py);
                d.set_item("project", &pid)?;
                d.set_item("chat", &chat)?;
                let call = py.import("code_transport")?.call_method(
                    "ask",
                    (&request, aid, &op),
                    Some(&d),
                )?;
                py.import("code_chats")?
                    .call_method1("_first", (&key, &op, call))
            })
            .await;
        Python::attach(|py| {
            let c = py.import("code_chats")?;
            let Some((initiator, owner, accepted, queue)) = reservation else {
                return c.call_method1("_relay", (response?,)).map(Bound::unbind);
            };
            let data = match response {
                Ok(data) => data,
                Err(e) => {
                    bridge_abort_turn(
                        py.import("code_transport")?.getattr("RECEIPTS")?.cast()?,
                        key.bind(py),
                        e.value(py),
                        (
                            aid.into_pyobject(py)?.into_any(),
                            chat.into_bound(py),
                            queue.into_bound(py),
                        ),
                        (initiator.into_bound(py), owner.into_bound(py)),
                        &py.import("bridge")?.getattr("unwatch")?,
                    )?;
                    return Err(e);
                }
            };
            let state = request.bind(py).getattr("state")?;
            c.getattr("log")?.call_method1(
                "info",
                (
                    "пользователь %d: компьютер %d — ход",
                    state.getattr("user")?.getattr("id")?,
                    aid,
                ),
            )?;
            let first = agent_accepted_turn(
                &py.import("state")?.getattr("DB")?,
                agent.bind(py).get_item("user_id")?.extract()?,
                scope.bind(py).extract()?,
                data.bind(py).cast()?,
                accepted.bind(py),
                &py.import("clock")?.getattr("NOW")?,
            )?;
            let options = obj!(py,"first"=>first,"pid"=>pid,"studio"=>scope.bind(py).get_item(4)?.eq("studio")?);
            c.call_method(
                "_Watch",
                (aid, chat, queue, state.getattr("digest")?),
                Some(&options),
            )
            .map(Bound::unbind)
        })
    })
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(workspace_send_turn, m)?)?;
    m.add_function(wrap_pyfunction!(workspace_engine, m)?)?;
    m.add_function(wrap_pyfunction!(workspace_turn_files, m)?)?;
    m.add_function(wrap_pyfunction!(workspace_turn_request, m)?)?;
    m.add_function(wrap_pyfunction!(workspace_received, m)?)?;
    Ok(())
}
