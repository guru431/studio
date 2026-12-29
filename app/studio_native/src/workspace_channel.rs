//! Переход канала в рабочее состояние и завершение просьб при смене канала или сессии.
use crate::{
    bridge_access::bridge_request_read,
    bridge_connections::bridge_connect,
    bridge_events::{bridge_hello_record, bridge_refusal_http},
    sqlite::Obj,
    workspace_controls::workspace_check_turn,
    workspace_requests::workspace_delivery,
};
use pyo3::exceptions::PyTimeoutError;
use pyo3::prelude::*;
use pyo3::types::PyDict;

type Dict<'py> = Bound<'py, PyDict>;
type Checks<'py> = (Obj<'py>, Obj<'py>, Obj<'py>, Obj<'py>);
type Hooks<'py> = (Obj<'py>, Obj<'py>, Obj<'py>, Obj<'py>, Obj<'py>);

#[pyfunction]
fn bridge_attach<'py>(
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

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(bridge_attach, m)?)?;
    m.add_function(wrap_pyfunction!(workspace_begin_call, m)?)?;
    m.add_function(wrap_pyfunction!(workspace_end_call, m)?)?;
    m.add_function(wrap_pyfunction!(workspace_failed_call, m)?)?;
    Ok(())
}
