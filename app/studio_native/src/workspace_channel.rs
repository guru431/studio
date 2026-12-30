//! Переход канала в рабочее состояние и завершение просьб при смене канала или сессии.
use crate::{
    async_task::{Task, Value},
    bridge_access::bridge_request_read,
    bridge_connections::bridge_connect,
    bridge_events::{bridge_can_reopen, bridge_hello_record, bridge_refusal_http},
    sqlite::Obj,
    workspace_controls::workspace_check_turn,
    workspace_requests::{workspace_delivery, workspace_request_scope},
    workspace_turns::workspace_received,
};
use pyo3::exceptions::PyTimeoutError;
use pyo3::prelude::*;
use pyo3::types::PyDict;

type Dict<'py> = Bound<'py, PyDict>;
type Checks<'py> = (Obj<'py>, Obj<'py>, Obj<'py>, Obj<'py>);
type Hooks<'py> = (Obj<'py>, Obj<'py>, Obj<'py>, Obj<'py>, Obj<'py>);

#[pyfunction]
pub(super) fn bridge_attach<'py>(
    db: &Obj<'py>,
    links: &Dict<'py>,
    link: &Obj<'py>,
    now: &Obj<'py>,
    hooks: Hooks<'py>,
    codes: (u16, u16, u16, u16, Obj<'py>),
    log: &Obj<'py>,
) -> PyResult<(Option<u16>, Option<Obj<'py>>, bool)> {
    let (protocol, restart, auth, replaced, disabled_code) = codes;
    let (record, fail_pending, offline, close, check_cards) = hooks;
    let aid = link.getattr("agent_id")?;
    let (outcome, row) = bridge_hello_record(db, link, now)?;
    let row = match (outcome, row) {
        ("online", Some(row)) => row,
        ("protocol", _) => return Ok((Some(protocol), None, false)),
        ("moved", Some(row)) => {
            log.call_method1(
                "info",
                (
                    "агент %d: ключ перешёл к компьютеру %d до знакомства",
                    aid,
                    row.get_item("id")?,
                ),
            )?;
            return Ok((Some(restart), None, false));
        }
        _ => {
            let disabled = outcome == "disabled";
            let reason = if disabled {
                "учётка отключена"
            } else {
                "отозван"
            };
            log.call_method1("warning", ("агент %d: %s до знакомства", aid, reason))?;
            let code = if disabled {
                disabled_code.call1((link,))?.extract()?
            } else {
                auth
            };
            return Ok((Some(code), None, false));
        }
    };
    let old = bridge_connect(links, link, &row, &record)?;
    log.call_method1("info", ("агент %d: на связи", &aid))?;
    if let Some(previous) = old.as_ref().filter(|v| !v.is(link)) {
        log.call_method1("info", ("агент %d: прежний канал заменён", &aid))?;
        // Ответов уже не будет. Оповестить потоки до фонового закрытия старого сокета.
        fail_pending.call1((previous,))?;
        offline.call1((aid,))?;
        close.call1((previous, replaced))?;
    }
    check_cards.call1((link,))?;
    Ok((None, Some(row.get_item("login")?), old.is_none()))
}

#[pyfunction]
fn workspace_begin_call<'py>(
    db: &Obj<'py>,
    bridge: &Obj<'py>,
    args: &Dict<'py>,
    identity: (i64, i64, i64),
    op: &str,
    options: (bool, bool, Obj<'py>),
    checks: (Obj<'py>, Obj<'py>),
) -> PyResult<(Obj<'py>, bool, bool)> {
    let (cli, refuse) = checks;
    let link = bridge
        .getattr("LINKS")?
        .call_method1("get", (identity.2,))?;
    if link.is_none() {
        return Err(PyErr::from_value(bridge.call_method0("Offline")?));
    }
    let controls = (
        cli.getattr("require")?,
        cli.getattr("configure")?,
        cli.getattr("available")?,
        refuse,
    );
    let (catalog, metadata) =
        bridge_request_read(db, &link, args, identity, op, options, controls)?;
    Ok((link, catalog, metadata))
}

// При отмене или отказе снимаем разрешение Studio CLI. Ошибка подтверждения
// хода телефона равнозначна отказу. Счётчик чтений освобождаем в любом случае.
#[pyfunction]
fn workspace_end_call<'py>(
    link: &Obj<'py>,
    aid: i64,
    args: &Dict<'py>,
    metadata: bool,
    data: Option<&Obj<'py>>,
    finish: &Obj<'py>,
    refuse: &Obj<'py>,
) -> PyResult<()> {
    let result = data.map_or(Ok(()), |reply| {
        workspace_check_turn(link, args, reply, refuse)
    });
    let closed = if data.is_none() || result.is_err() {
        args.get_item("studio_turn")
            .and_then(|turn| turn.map(|turn| finish.call1((aid, turn))).transpose())
    } else {
        Ok(None)
    };
    if metadata {
        let n = link.getattr("metadata_reads")?.extract::<i64>()?;
        link.setattr("metadata_reads", n - 1)?;
    }
    closed?;
    result
}

#[pyfunction]
fn workspace_failed_call<'py>(
    request: &Obj<'py>,
    aid: i64,
    target: (Obj<'py>, bool, bool),
    error: &Obj<'py>,
    statuses: &Dict<'py>,
    bridge: &Obj<'py>,
    checks: Checks<'py>,
) -> PyResult<Obj<'py>> {
    let (pid, shared, locked) = target;
    let (session, access, require, refuse) = checks;
    let issue = if error.is_instance(&bridge.getattr("Offline")?)? {
        refuse.call1((409, "offline", "компьютер не на связи"))?
    } else if error.is_instance_of::<PyTimeoutError>() {
        refuse.call1((504, "timeout", "компьютер не ответил"))?
    } else {
        bridge_refusal_http(statuses, aid, error, &refuse)?
    };
    let links = bridge.getattr("LINKS")?.cast_into::<PyDict>()?;
    workspace_delivery(
        request,
        aid,
        &pid,
        shared,
        locked,
        None,
        (session, access, require, refuse, links),
    )?;
    Ok(issue)
}

/// Проверить доступ до вызова, после ожидания и перед выдачей любого отказа.
/// На границе await остаются только снимок разрешений и исходный канал.
#[pyfunction]
fn workspace_ask(
    py: Python<'_>,
    db: Value,
    request: Value,
    aid: i64,
    op: String,
    args: Py<PyDict>,
    options: (bool, bool, Option<Value>, bool),
) -> PyResult<Task> {
    let (quiet, passive, timeout, locked) = options;
    let code = py.import("code_transport")?;
    let access = code.getattr("project_access")?;
    let refuse = code.getattr("_refuse")?;
    let checks = (
        code.getattr("chat_engine")?,
        code.getattr("require_engine")?,
        refuse.clone(),
        code.getattr("BAD_BODY")?.extract()?,
    );
    let (passive, pid, agent, scope) = workspace_request_scope(
        request.bind(py),
        aid,
        &op,
        args.bind(py),
        passive,
        &access,
        checks,
    )?;
    let shared = scope.is_some();
    let (scope, pid, agent) = (
        scope.map_or_else(|| py.None(), Bound::unbind),
        pid.unbind(),
        agent.unbind(),
    );
    let bridge = code.getattr("bridge")?.unbind();
    let cli = code.getattr("studio_cli")?.unbind();
    let (code, access, refuse) = (code.unbind(), access.unbind(), refuse.unbind());
    Ok(Task::new(move |io| async move {
        let result = async {
            let (link, catalog, metadata) = Python::attach(|py| -> PyResult<_> {
                let uid = request
                    .bind(py)
                    .getattr("state")?
                    .getattr("user")?
                    .getattr("id")?
                    .extract()?;
                let owner = agent.bind(py).get_item("user_id")?.extract()?;
                let idle = code
                    .bind(py)
                    .getattr("lock_policy")?
                    .getattr("COMPUTER_TIMEOUT")?;
                let (link, catalog, metadata) = workspace_begin_call(
                    db.bind(py),
                    bridge.bind(py),
                    args.bind(py),
                    (uid, owner, aid),
                    &op,
                    (shared, passive, idle),
                    (cli.bind(py).clone(), refuse.bind(py).clone()),
                )?;
                Ok((link.unbind(), catalog, metadata))
            })?;
            let data = io
                .wait(|py| {
                    let digest = request.bind(py).getattr("state")?.getattr("digest")?;
                    let session = bridge.bind(py).call_method1("tag", (digest,))?;
                    let fields = args.bind(py).copy()?;
                    if let Some(timeout) = timeout {
                        fields.set_item("timeout", timeout)?;
                    }
                    bridge
                        .bind(py)
                        .call_method("call", (aid, &op, session), Some(&fields))
                })
                .await;
            Python::attach(|py| {
                let link = link.bind(py);
                let cli = cli.bind(py);
                let code = code.bind(py);
                let args = args.bind(py);
                workspace_end_call(
                    link,
                    aid,
                    args,
                    metadata,
                    data.as_ref().ok().map(|d| d.bind(py)),
                    &cli.getattr("finish")?,
                    refuse.bind(py),
                )?;
                let checks = (
                    code.getattr("_session_open")?,
                    access.bind(py).clone(),
                    cli.clone(),
                    refuse.bind(py).clone(),
                    code.getattr("HTTPException")?,
                );
                Ok(workspace_received(
                    request.bind(py),
                    aid,
                    (pid.bind(py).clone(), scope.into_bound(py)),
                    (&op, catalog, locked),
                    (agent.into_bound(py), link.clone(), args.clone()),
                    data?.bind(py).cast()?,
                    checks,
                    bridge.bind(py).getattr("LINKS")?.cast_into()?,
                )?
                .into_any()
                .unbind())
            })
        }
        .await;
        let error: PyErr = match result {
            Ok(value) => return Ok(value),
            Err(error) => error,
        };
        Python::attach(|py| {
            let bridge = bridge.bind(py);
            let code = code.bind(py);
            if !error.is_instance_of::<PyTimeoutError>(py)
                && !error.is_instance(py, &bridge.getattr("Offline")?)
                && !error.is_instance(py, &bridge.getattr("BridgeError")?)
            {
                return Err(error);
            }
            let request = request.bind(py);
            let issue = workspace_failed_call(
                request,
                aid,
                (pid.into_bound(py), shared, locked),
                error.value(py),
                code.getattr("STATUS")?.cast()?,
                bridge,
                (
                    code.getattr("_session_open")?,
                    access.into_bound(py),
                    cli.bind(py).getattr("require")?,
                    refuse.into_bound(py),
                ),
            )?;
            if !quiet {
                code.call_method1("_warn", (request, aid, op, &issue))?;
            }
            Err(PyErr::from_value(issue))
        })
    }))
}

#[pyfunction]
fn workspace_reopen(request: Value, agent: Value, call: Value, locked: bool) -> Task {
    Task::new(move |io| async move {
        let error = match io.wait(|py| call.bind(py).call0()).await {
            Ok(data) => return Ok(data),
            Err(error) => error,
        };
        io.wait(|py| {
            let code = py.import("code_transport")?;
            let agent = agent.bind(py);
            let uid = request.bind(py).getattr("state")?.getattr("user")?.getattr("id")?.extract()?;
            if !error.is_instance(py, &code.getattr("HTTPException")?) ||
                !bridge_can_reopen(agent, uid, error.value(py))? {
                return Err(error);
            }
            let options = obj!(py, "quiet"=>true, "passive"=>true, "reply_timeout"=>5, "while_locked"=>locked, "pin"=>py.None());
            code.call_method("ask", (&request,agent.get_item("id")?,"open"),Some(&options))
        }).await?;
        io.wait(|py| {
            py.import("code_transport")?
                .call_method1("_event", (request, agent, "open"))?;
            call.bind(py).call0()
        })
        .await
    })
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(workspace_ask, m)?)?;
    m.add_function(wrap_pyfunction!(workspace_reopen, m)?)?;
    m.add_function(wrap_pyfunction!(bridge_attach, m)?)?;
    m.add_function(wrap_pyfunction!(workspace_begin_call, m)?)?;
    m.add_function(wrap_pyfunction!(workspace_end_call, m)?)?;
    m.add_function(wrap_pyfunction!(workspace_failed_call, m)?)?;
    Ok(())
}
