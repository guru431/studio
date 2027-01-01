//! Жизненный цикл просьбы, квитанции и адресата хода. Задачи остаются в asyncio.
//! При отмене ожидающего запроса уже принятый ход и его адресат сохраняются.
use crate::{
    agent_exchange::{agent_reply_data, agent_request_frame},
    agent_turns::{reserve_turn, restore_turn},
    async_task::{Task, Value},
    bridge_events::{bridge_live_event, bridge_phone_turn},
    bridge_inbox::dispatch_frame,
    bridge_requests::{receipt_finished, receipt_retry, receipt_rollback, receipt_rollback_done},
    relay::cli_request,
    sqlite::Obj,
};
use pyo3::IntoPyObjectExt;
use pyo3::class::{PyTraverseError, PyVisit};
use pyo3::exceptions::{PyException, PyTimeoutError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{PyBool, PyDict, PyString};

type Dict<'py> = Bound<'py, PyDict>;
type Pair<'py> = (Obj<'py>, Obj<'py>);
type Triple<'py> = (Obj<'py>, Obj<'py>, Obj<'py>);
type Four<'py> = (Obj<'py>, Obj<'py>, Obj<'py>, Obj<'py>);
type Five<'py> = (Obj<'py>, Obj<'py>, Obj<'py>, Obj<'py>, Obj<'py>);

#[pyclass]
struct BridgeInitiator {
    #[pyo3(get)]
    user_id: Option<i64>,
}

#[pymethods]
impl BridgeInitiator {
    #[new]
    fn new(user_id: Option<i64>) -> Self {
        Self { user_id }
    }
}

#[pyclass]
struct BridgeMemberTurn;

#[pymethods]
impl BridgeMemberTurn {
    #[new]
    fn new() -> Self {
        Self
    }
    fn accepted(&self, _turn: &Obj<'_>) {}
}

#[pyclass]
struct BridgeMirrorTurn {
    request: Option<Py<PyAny>>,
    #[pyo3(get)]
    project: String,
    turn: Option<Py<PyAny>>,
}

#[pymethods]
impl BridgeMirrorTurn {
    #[new]
    fn new(request: Py<PyAny>, project: String) -> Self {
        Self {
            request: Some(request),
            project,
            turn: None,
        }
    }

    #[getter]
    fn request(&self, py: Python<'_>) -> Option<Py<PyAny>> {
        self.request.as_ref().map(|value| value.clone_ref(py))
    }

    #[getter]
    fn turn(&self, py: Python<'_>) -> Option<Py<PyAny>> {
        self.turn.as_ref().map(|value| value.clone_ref(py))
    }

    fn accepted(&mut self, turn: &Obj<'_>) {
        if turn.is_instance_of::<PyString>() {
            self.turn = Some(turn.clone().unbind());
        }
    }

    fn __traverse__(&self, visit: PyVisit<'_>) -> Result<(), PyTraverseError> {
        visit.call(&self.request)?;
        visit.call(&self.turn)
    }
    fn __clear__(&mut self) {
        self.request = None;
        self.turn = None;
    }
}

#[pyclass]
struct BridgeReceipt {
    #[pyo3(get)]
    op: String,
    #[pyo3(get)]
    at: f64,
    task: Option<Py<PyAny>>,
}

#[pymethods]
impl BridgeReceipt {
    #[new]
    fn new(op: String, task: Py<PyAny>, at: f64) -> Self {
        Self {
            op,
            at,
            task: Some(task),
        }
    }

    #[getter]
    fn task(&self, py: Python<'_>) -> Option<Py<PyAny>> {
        self.task.as_ref().map(|task| task.clone_ref(py))
    }

    fn __traverse__(&self, visit: PyVisit<'_>) -> Result<(), PyTraverseError> {
        visit.call(&self.task)
    }
    fn __clear__(&mut self) {
        self.task = None;
    }
}

#[pyclass]
struct CliIncoming {
    #[pyo3(get)]
    turn: String,
    queue: Option<Py<PyAny>>,
    task: Option<Py<PyAny>>,
    #[pyo3(get)]
    purpose: Option<String>,
    #[pyo3(get, set)]
    size: usize,
    #[pyo3(get, set)]
    parts: usize,
    #[pyo3(get, set)]
    complete: bool,
}

#[pymethods]
impl CliIncoming {
    #[new]
    #[pyo3(signature=(turn,queue,task,purpose=None,size=0,parts=0,complete=false))]
    fn new(
        turn: String,
        queue: Py<PyAny>,
        task: Py<PyAny>,
        purpose: Option<String>,
        size: usize,
        parts: usize,
        complete: bool,
    ) -> Self {
        Self {
            turn,
            queue: Some(queue),
            task: Some(task),
            purpose,
            size,
            parts,
            complete,
        }
    }
    #[getter]
    fn task(&self, py: Python<'_>) -> Option<Py<PyAny>> {
        self.task.as_ref().map(|task| task.clone_ref(py))
    }
    #[getter]
    fn queue(&self, py: Python<'_>) -> Option<Py<PyAny>> {
        self.queue.as_ref().map(|queue| queue.clone_ref(py))
    }
    fn __traverse__(&self, visit: PyVisit<'_>) -> Result<(), PyTraverseError> {
        visit.call(&self.queue)?;
        visit.call(&self.task)
    }
    fn __clear__(&mut self) {
        self.task = None;
        self.queue = None;
    }
}

#[pyfunction]
pub(super) fn bridge_turn_reservation<'py>(
    records: &Dict<'py>,
    key: &Obj<'py>,
    mine: &Obj<'py>,
    maximum: usize,
) -> PyResult<Obj<'py>> {
    let py = records.py();
    let previous = reserve_turn(records, key, mine, maximum)?;
    // functools.partial сохраняет идентичность обеих записей до решения о возврате.
    py.import("functools")?.call_method1(
        "partial",
        (
            wrap_pyfunction!(restore_turn, py)?,
            records,
            key,
            mine,
            previous,
        ),
    )
}

#[pyfunction]
fn bridge_prior_receipt<'py>(
    records: &Dict<'py>,
    key: &Obj<'py>,
    now: &Obj<'py>,
    lifetime: f64,
    maximum: usize,
) -> PyResult<Option<Obj<'py>>> {
    if key.is_none() {
        return Ok(None);
    }
    crate::tab_state::expire_receipts(records, now.call0()?.extract()?, lifetime, maximum)?;
    records.get_item(key)
}

#[pyfunction]
fn bridge_wait_receipt(
    records: Py<PyDict>,
    key: Value,
    now: Value,
    lifetime: f64,
    maximum: usize,
    shield: Value,
) -> Task {
    Task::new(move |io| async move {
        loop {
            let held = Python::attach(|py| {
                bridge_prior_receipt(
                    records.bind(py),
                    key.bind(py),
                    now.bind(py),
                    lifetime,
                    maximum,
                )
                .map(|r| r.map(Bound::unbind))
            })?;
            let Some(held) = held else {
                return Ok(Python::attach(|py| py.None()));
            };
            let reply = io
                .wait(|py| shield.bind(py).call1((held.getattr(py, "task")?,)))
                .await;
            let accepted = Python::attach(|py| match reply {
                Ok(data) => (held.getattr(py, "op")?, data).into_py_any(py).map(Some),
                Err(error) if error.is_instance_of::<PyException>(py) => {
                    // При отказе моста снять старую квитанцию. Другая попытка
                    // могла успеть занять её место, поэтому проверяем заново.
                    Ok(receipt_retry(
                        records.bind(py),
                        key.bind(py),
                        held.bind(py),
                        error.value(py),
                    )?
                    .map(|v| v.into_any().unbind()))
                }
                Err(error) => Err(error),
            })?;
            if let Some(result) = accepted {
                return Ok(result);
            }
        }
    })
}

#[pyfunction]
fn bridge_receipt_start<'py>(
    records: &Dict<'py>,
    key: &Obj<'py>,
    op: String,
    call: &Obj<'py>,
    tasks: &Obj<'py>,
    now: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    if key.is_none() {
        return Ok(call.clone());
    }
    let py = records.py();
    let task = tasks.call_method1("ensure_future", (call,))?;
    let held = Bound::new(
        py,
        BridgeReceipt::new(op, task.clone().unbind(), now.call0()?.extract()?),
    )?;
    records.set_item(key, &held)?;
    let done = py.import("functools")?.call_method1(
        "partial",
        (wrap_pyfunction!(receipt_finished, py)?, records, key, held),
    )?;
    task.call_method1("add_done_callback", (done,))?;
    tasks.call_method1("shield", (task,))
}

#[pyfunction]
fn bridge_receipt_abort<'py>(
    records: &Dict<'py>,
    key: &Obj<'py>,
    error: &Obj<'py>,
    undo: &Obj<'py>,
) -> PyResult<()> {
    if let Some(task) = receipt_rollback(records, key, error, undo)? {
        let py = records.py();
        let done = py.import("functools")?.call_method1(
            "partial",
            (wrap_pyfunction!(receipt_rollback_done, py)?, undo),
        )?;
        task.call_method1("add_done_callback", (done,))?;
    }
    Ok(())
}

#[pyfunction]
fn return_turn(initiator: &Obj<'_>, owner: &Obj<'_>) -> PyResult<()> {
    initiator.call0()?;
    owner.call0()?;
    Ok(())
}

#[pyfunction]
pub(super) fn bridge_abort_turn<'py>(
    records: &Dict<'py>,
    key: &Obj<'py>,
    error: &Obj<'py>,
    watch: Triple<'py>,
    undo: Pair<'py>,
    unwatch: &Obj<'py>,
) -> PyResult<()> {
    unwatch.call1(watch)?;
    let py = records.py();
    let restore = py.import("functools")?.call_method1(
        "partial",
        (wrap_pyfunction!(return_turn, py)?, undo.0, undo.1),
    )?;
    bridge_receipt_abort(records, key, error, &restore)
}

#[pyfunction]
fn bridge_open_call<'py>(
    links: &Dict<'py>,
    aid: &Obj<'py>,
    token: &Obj<'py>,
    current_loop: &Obj<'py>,
    offline: &Obj<'py>,
) -> PyResult<Triple<'py>> {
    let Some(link) = links.get_item(aid)?.filter(|v| !v.is_none()) else {
        return Err(PyErr::from_value(offline.call0()?));
    };
    let id = token.call1((8,))?;
    let future = current_loop.call0()?.call_method0("create_future")?;
    link.getattr("pending")?.set_item(&id, &future)?;
    Ok((link, id, future))
}

#[pyfunction]
fn bridge_result<'py>(frame: &Dict<'py>, refusal: &Obj<'py>) -> PyResult<Dict<'py>> {
    if let Some(data) = agent_reply_data(frame)? {
        Ok(data)
    } else {
        Err(PyErr::from_value(refusal.call1((frame,))?))
    }
}

#[pyfunction]
fn bridge_call(
    links: Py<PyDict>,
    aid: Value,
    op: Value,
    session: Value,
    args: Py<PyDict>,
    limits: (Value, Value),
    hooks: (Value, Value, Value),
) -> Task {
    let (token, offline, refusal) = hooks;
    Task::new(move |io| async move {
        let (link, rid, future, wait_for) = Python::attach(|py| -> PyResult<_> {
            let tasks = py.import("asyncio")?;
            let wait = tasks.getattr("wait_for")?;
            let (link, rid, future) = bridge_open_call(
                links.bind(py),
                aid.bind(py),
                token.bind(py),
                &tasks.getattr("get_running_loop")?,
                offline.bind(py),
            )?;
            Ok((link.unbind(), rid.unbind(), future.unbind(), wait.unbind()))
        })?;
        // Срок ответа отсчитывается от конца отправки большого кадра.
        let reply = async {
            if let Err(error) = io
                .wait(|py| {
                    let frame = agent_request_frame(
                        rid.bind(py),
                        op.bind(py),
                        session.bind(py),
                        args.bind(py),
                    )?;
                    let send = link.call_method1(py, "send", (frame,))?;
                    wait_for.bind(py).call1((send, limits.0))
                })
                .await
            {
                return Python::attach(|py| {
                    if error.is_instance_of::<PyTimeoutError>(py)
                        || !error.is_instance_of::<PyException>(py)
                    {
                        Err(error)
                    } else {
                        Err(PyErr::from_value(offline.bind(py).call0()?))
                    }
                });
            }
            io.wait(|py| wait_for.bind(py).call1((future, limits.1)))
                .await
        }
        .await;
        Python::attach(|py| {
            link.getattr(py, "pending")?
                .call_method1(py, "pop", (rid, py.None()))?;
            Ok(bridge_result(reply?.bind(py).cast()?, refusal.bind(py))?
                .into_any()
                .unbind())
        })
    })
}

#[pyfunction]
fn bridge_check_finished(link: &Obj<'_>, _task: &Obj<'_>) -> PyResult<()> {
    link.setattr("studio_checks", link.getattr("studio_checks")?.sub(1)?)
}

#[pyfunction]
pub(super) fn bridge_dispatch<'py>(
    link: &Obj<'py>,
    frame: &Dict<'py>,
    links: &Dict<'py>,
    watchers: &Dict<'py>,
    kinds: &Obj<'py>,
    handlers: Four<'py>,
    callbacks: Five<'py>,
) -> PyResult<bool> {
    let py = link.py();
    let (protocol, background, check, recover) = handlers;
    let kind = match dispatch_frame(link, frame, links) {
        Err(e) if e.is_instance_of::<PyValueError>(py) => {
            return Err(PyErr::from_value(
                protocol.call1((e.value(py).to_string(),))?,
            ));
        }
        other => other?,
    };
    match kind {
        Some("studio_check") => {
            let probe = frame
                .get_item("probe")?
                .is_some_and(|v| v.is(PyBool::new(py, true)));
            let work = check.call1((link, frame.as_any().get_item("id")?, probe))?;
            let task = background.call1((work,))?;
            let done = py.import("functools")?.call_method1(
                "partial",
                (wrap_pyfunction!(bridge_check_finished, py)?, link),
            )?;
            task.call_method1("add_done_callback", (done,))?;
        }
        Some("studio_api") => {
            if let Err(e) = link
                .getattr("studio_api")?
                .call_method1("receive", (frame,))
            {
                if e.is_instance_of::<PyValueError>(py) {
                    return Err(PyErr::from_value(protocol.call1(("studio_api",))?));
                }
                return Err(e);
            }
        }
        Some("ev") => return bridge_live_event(link, frame, kinds, watchers, callbacks),
        Some("completions") => {
            recover.call1((link, frame))?;
        }
        _ => (),
    }
    Ok(true)
}

#[pyfunction]
pub(super) fn bridge_phone_delivery<'py>(
    db: &Obj<'py>,
    link: &Obj<'py>,
    item: &Dict<'py>,
    done: bool,
    callbacks: Triple<'py>,
) -> PyResult<bool> {
    let aid = link.getattr("agent_id")?;
    let Some(found) = bridge_phone_turn(db, &aid, item)? else {
        return Ok(false);
    };
    let active = found.get_item(2)?.is_truthy()?;
    if done {
        let (background, ack, finish) = callbacks;
        let turn = found.get_item(0)?;
        background.call1((ack.call1((link, &turn))?,))?;
        if !active {
            finish.call(
                (aid, turn),
                Some(&obj!(db.py(),"completed"=>found.get_item(1)?)),
            )?;
        }
    }
    Ok(active)
}

#[pyfunction]
pub(super) fn cli_busy_reply<'py>(relay: &Obj<'py>, rejected: Pair<'py>) -> PyResult<()> {
    let (rid, action) = rejected;
    if action.ne("busy")? {
        return Err(PyValueError::new_err(()));
    }
    let task = relay.call_method1("background", (relay.call_method1("_busy", (rid,))?,))?;
    let replies = relay.getattr("replies")?;
    replies.call_method1("add", (&task,))?;
    task.call_method1("add_done_callback", (replies.getattr("discard")?,))?;
    Ok(())
}

#[pyfunction]
pub(super) fn cli_prepare_request<'py>(
    body: &Dict<'py>,
    path: &str,
    beta: &str,
    purpose: &Obj<'py>,
    initial: &Obj<'py>,
    current: Pair<'py>,
) -> PyResult<Four<'py>> {
    let (config, token) = current;
    let headers = cli_request(body, path, beta, purpose, initial, &config)?;
    let url = config.getattr("api_url")?.add(path)?;
    let timeout = config.getattr("timeout_ms")?.extract::<f64>()? / 1000.0;
    Ok((
        url,
        headers.into_any(),
        token,
        timeout.into_pyobject(body.py())?.into_any(),
    ))
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(bridge_abort_turn, m)?)?;
    m.add_function(wrap_pyfunction!(bridge_prior_receipt, m)?)?;
    m.add_class::<BridgeInitiator>()?;
    m.add_class::<BridgeMemberTurn>()?;
    m.add_class::<BridgeMirrorTurn>()?;
    m.add_class::<BridgeReceipt>()?;
    m.add_class::<CliIncoming>()?;
    m.add_function(wrap_pyfunction!(bridge_turn_reservation, m)?)?;
    m.add_function(wrap_pyfunction!(bridge_receipt_start, m)?)?;
    m.add_function(wrap_pyfunction!(bridge_receipt_abort, m)?)?;
    m.add_function(wrap_pyfunction!(bridge_open_call, m)?)?;
    m.add_function(wrap_pyfunction!(bridge_call, m)?)?;
    m.add_function(wrap_pyfunction!(bridge_wait_receipt, m)?)?;
    m.add_function(wrap_pyfunction!(bridge_result, m)?)?;
    m.add_function(wrap_pyfunction!(bridge_check_finished, m)?)?;
    m.add_function(wrap_pyfunction!(bridge_dispatch, m)?)?;
    m.add_function(wrap_pyfunction!(bridge_phone_delivery, m)?)?;
    m.add_function(wrap_pyfunction!(cli_busy_reply, m)?)?;
    m.add_function(wrap_pyfunction!(cli_prepare_request, m)?)?;
    Ok(())
}
