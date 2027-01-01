//! Профиль Studio CLI, авторизация запросов и бюджет незавершённых передач.
use super::{Dict, db, http, now, reject};
use crate::{
    agent_exchange::cli_response,
    async_task::{Task, Value},
    bridge_connections::{cli_authorize_request, cli_vision_setting},
    bridge_operations::cli_relay_request,
    bridge_tasks::cli_busy_reply,
    cli::cli_payload,
    cli_controls::{
        cli_access, cli_admin_view, cli_close_turn, cli_relay_close, cli_relay_finish,
        cli_relay_receive, cli_save_profile,
    },
    cli_exchange::{cli_configure_request, cli_profile_input},
    request_state::scope,
    sqlite::Obj,
    tool_models::cli_catalog,
};
use pyo3::class::{PyTraverseError, PyVisit};
use pyo3::exceptions::PyException;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PySet};

fn cli(py: Python<'_>) -> PyResult<Bound<'_, PyModule>> {
    py.import("studio_cli")
}
fn api(py: Python<'_>) -> PyResult<Bound<'_, PyModule>> {
    py.import("studio_cli_api")
}
fn group(py: Python<'_>) -> PyResult<Obj<'_>> {
    py.import("db")?.getattr("STUDIO_CLI_GROUP_KEY")
}

#[pyfunction]
fn cli_active_vision(py: Python<'_>) -> PyResult<Option<Obj<'_>>> {
    cli_vision_setting(&db(py)?)
}

#[pyfunction]
fn cli_current_settings(py: Python<'_>) -> PyResult<Dict<'_>> {
    let m = cli(py)?;
    cli_admin_view(
        &db(py)?,
        &m.getattr("AdminConfig")?,
        &py.import("security")?.getattr("decrypt")?,
        &m.getattr("InvalidToken")?,
        &m.getattr("vision")?,
    )
}

#[pyfunction]
fn cli_gateway_allowed(url: &Obj<'_>) -> PyResult<bool> {
    let py = url.py();
    if !py
        .import("upstream")?
        .call_method1("is_allowed", (url,))?
        .is_truthy()?
    {
        return Ok(false);
    }
    let cleaner = py.import("cleaner_route")?;
    Ok(!cleaner.call_method0("forced")?.is_truthy()?
        || !cleaner
            .call_method1("is_external_url", (url,))?
            .is_truthy()?)
}

#[pyfunction]
fn cli_save_request(request: Value) -> Task {
    Task::new(move |io| async move {
        let raw = io
            .wait(|py| {
                py.import("forms")?
                    .call_method1("read_body", (request, 16384))
            })
            .await?;
        Python::attach(|py| {
            let m = cli(py)?;
            let (config, encrypted) = cli_profile_input(
                raw.bind(py),
                &m.getattr("AdminConfig")?,
                py.import("httpx")?.as_any(),
                &m.getattr("gateway")?,
                (
                    m.getattr("MODELS")?.cast_into()?,
                    m.getattr("EFFORTS")?.cast_into()?,
                ),
                &py.import("security")?.getattr("encrypt")?,
                &http(py)?,
            )?;
            scope(&py.import("sections")?.call_method0("transaction")?, |_| {
                if !cli_save_profile(&db(py)?, &config, &encrypted, &group(py)?)? {
                    return reject(
                        py,
                        422,
                        "studio_cli",
                        "Введите ключ при первом включении или смене адреса шлюза",
                    );
                }
                Ok(())
            })?;
            m.call_method0("settings").map(Bound::unbind)
        })
    })
}

#[pyfunction]
fn cli_available(py: Python<'_>, uid: i64, owner_id: i64) -> PyResult<bool> {
    cli_access(&db(py)?, uid, owner_id, &group(py)?)
}

#[pyfunction]
fn cli_allowed(py: Python<'_>, uid: i64) -> PyResult<bool> {
    cli_available(py, uid, uid)
}

#[pyfunction(signature=(uid,owner_id=None))]
fn cli_require(py: Python<'_>, uid: i64, owner_id: Option<i64>) -> PyResult<()> {
    if !cli(py)?
        .call_method1("available", (uid, owner_id.unwrap_or(uid)))?
        .is_truthy()?
    {
        return Err(PyErr::from_value(
            http(py)?.call1((403, cli(py)?.getattr("FORBIDDEN")?))?,
        ));
    }
    Ok(())
}

#[pyfunction]
fn cli_user_info(py: Python<'_>, uid: i64) -> PyResult<Option<Dict<'_>>> {
    if cli(py)?.call_method1("allowed", (uid,))?.is_truthy()? {
        Ok(Some(obj!(py,"allowed"=>true)))
    } else {
        Ok(None)
    }
}

#[pyfunction]
fn cli_current_catalog(py: Python<'_>) -> PyResult<Dict<'_>> {
    let m = cli(py)?;
    let view = m.call_method0("settings")?;
    cli_catalog(
        &view.get_item("model")?,
        &view.get_item("effort")?,
        &view.get_item("context")?,
        m.getattr("EFFORTS")?.cast()?,
    )
}

#[pyfunction(signature=(uid,aid,op,args,*,android=false))]
fn cli_configure(uid: i64, aid: i64, op: &str, args: &Dict<'_>, android: bool) -> PyResult<()> {
    let py = args.py();
    let m = cli(py)?;
    cli_configure_request(
        &db(py)?,
        (uid, aid, op, android),
        args,
        (
            m.getattr("MODELS")?.cast_into()?,
            m.getattr("EFFORTS")?.cast_into()?,
        ),
        (
            m.getattr("require")?,
            m.getattr("settings")?,
            py.import("secrets")?.getattr("token_hex")?,
            py.import("clock")?.getattr("NOW")?,
        ),
        (m.getattr("Config")?, m.getattr("gateway")?, http(py)?),
    )
}

#[pyfunction(signature=(aid,turn,*,completed=None))]
fn cli_finish(aid: i64, turn: &Obj<'_>, completed: Option<Value>) -> PyResult<()> {
    let py = turn.py();
    cli_close_turn(
        &db(py)?,
        aid,
        turn,
        completed.unwrap_or_else(|| py.None()).bind(py),
        &py.import("clock")?.getattr("NOW")?,
    )
}

#[pyfunction(signature=(link,turn,purpose=None))]
fn cli_authorize<'py>(
    link: &Obj<'py>,
    turn: &Obj<'py>,
    purpose: Option<Value>,
) -> PyResult<(Obj<'py>, Obj<'py>)> {
    let py = link.py();
    cli_authorize_request(
        &db(py)?,
        link,
        turn,
        purpose.unwrap_or_else(|| py.None()).bind(py),
        now(py)?.extract()?,
        cli(py)?.as_any(),
        py.import("project_access")?.as_any(),
    )
}

#[pyfunction(signature=(chunks,purpose=None))]
fn cli_parse_request<'py>(chunks: &Obj<'py>, purpose: Option<&str>) -> PyResult<Dict<'py>> {
    let m = api(chunks.py())?;
    cli_payload(
        chunks,
        purpose,
        m.getattr("MAX_BODY")?.extract()?,
        m.getattr("JSON_VALUES_MAX")?.extract()?,
    )
}

// Сильные ссылки на канал и задачи видны сборщику циклов CPython.
// Методы, которые повторно входят в объект, не держат заимствование PyRefMut.
#[pyclass(module = "studio_native._core", get_all)]
struct CliRelay {
    link: Option<Value>,
    background: Option<Value>,
    pending: Py<PyDict>,
    discarding: Py<PyDict>,
    replies: Py<PySet>,
    #[pyo3(set)]
    size: i64,
}

#[pymethods]
impl CliRelay {
    #[new]
    fn new(py: Python<'_>, link: Value, background: Value) -> PyResult<Self> {
        Ok(Self {
            link: Some(link),
            background: Some(background),
            pending: PyDict::new(py).unbind(),
            discarding: PyDict::new(py).unbind(),
            replies: PySet::empty(py)?.unbind(),
            size: 0,
        })
    }

    fn close(&self, py: Python<'_>) -> PyResult<()> {
        cli_relay_close(
            self.pending.bind(py),
            self.discarding.bind(py),
            self.replies.bind(py),
        )
    }

    fn _busy<'py>(slf: &Bound<'py, Self>, rid: Value) -> PyResult<Obj<'py>> {
        let link = slf.getattr("link")?.unbind();
        let reply = Task::new(move |io| async move {
            let sent = io
                .wait(|py| {
                    let frame = cli_response(rid.bind(py), &obj!(py,"status"=>429,"end"=>true))?;
                    link.bind(py).call_method1("send", (frame,))
                })
                .await;
            Python::attach(|py| {
                if let Err(e) = sent {
                    if !e.is_instance_of::<PyException>(py) {
                        return Err(e);
                    }
                }
                Ok(py.None())
            })
        });
        slf.py()
            .import("studio_native")?
            .call_method1("execute", (reply,))
    }

    fn _finished(slf: &Bound<'_, Self>, rid: &Obj<'_>, _task: &Obj<'_>) -> PyResult<()> {
        let m = api(slf.py())?;
        let size = cli_relay_finish(slf, rid, m.getattr("buffered")?.extract()?)?;
        m.setattr("buffered", size)
    }

    fn _start<'py>(slf: &Bound<'py, Self>, rid: &Obj<'py>, first: &Obj<'py>) -> PyResult<Obj<'py>> {
        let py = slf.py();
        let m = api(py)?;
        let queue = py
            .import("asyncio")?
            .call_method1("Queue", (m.getattr("PARTS_MAX")?,))?;
        let operation = cli_relay_request(
            slf.getattr("link")?.unbind(),
            rid.clone().unbind(),
            first.clone().unbind(),
            queue.clone().unbind(),
        );
        let coro = py
            .import("studio_native")?
            .call_method1("execute", (operation,))?;
        let task = slf.call_method1("background", (coro,))?;
        let done = py
            .import("functools")?
            .call_method1("partial", (slf.getattr("_finished")?, rid))?;
        task.call_method1("add_done_callback", (done,))?;
        m.call_method1(
            "Incoming",
            (
                first.get_item("turn")?,
                queue,
                task,
                first.get_item("purpose")?,
            ),
        )
    }

    fn receive(slf: &Bound<'_, Self>, frame: &Dict<'_>) -> PyResult<()> {
        let py = slf.py();
        let m = api(py)?;
        let limits = (
            m.getattr("PART_CHARS")?.extract()?,
            m.getattr("PARTS_MAX")?.extract()?,
            m.getattr("PENDING_MAX")?.extract()?,
            m.getattr("PER_TURN")?.extract()?,
        );
        let budget = (
            m.getattr("LINK_BUDGET")?.extract()?,
            m.getattr("PROCESS_BUDGET")?.extract()?,
        );
        let (size, rejected) = cli_relay_receive(
            slf,
            frame,
            m.getattr("buffered")?.extract()?,
            budget,
            limits,
        )?;
        m.setattr("buffered", size)?;
        if let Some((id, action)) = rejected {
            m.setattr("refusals", m.getattr("refusals")?.add(1)?)?;
            cli_busy_reply(slf, (id, action.into_pyobject(py)?.into_any()))?;
        }
        Ok(())
    }

    fn __traverse__(&self, visit: PyVisit<'_>) -> Result<(), PyTraverseError> {
        visit.call(&self.link)?;
        visit.call(&self.background)?;
        visit.call(&self.pending)?;
        visit.call(&self.discarding)?;
        visit.call(&self.replies)
    }
    fn __clear__(&mut self) {
        self.link = None;
        self.background = None;
    }
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_class::<CliRelay>()?;
    functions!(
        m,
        cli_active_vision,
        cli_current_settings,
        cli_gateway_allowed,
        cli_save_request,
        cli_available,
        cli_allowed,
        cli_require,
        cli_user_info,
        cli_current_catalog,
        cli_configure,
        cli_finish,
        cli_authorize,
        cli_parse_request
    )
}
