//! Сводный список устройств, активность сеансов, кэши просмотра и поток наблюдателя.
use crate::{
    async_task::Task,
    bridge_access::bridge_first_event,
    bridge_access::checked,
    device_catalog::device_details,
    event_feed::{bridge_event_line, bridge_sse},
    machines::machine_card,
    schema::at,
    sessions::agent_activity,
    turn_wire::turn_limits,
};
use pyo3::exceptions::PyTimeoutError;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PySet};
use pyo3::types::{PyString, PyTuple};
use std::collections::HashSet;

type Value<'py> = Bound<'py, PyAny>;
type Dict<'py> = Bound<'py, PyDict>;
type List<'py> = Bound<'py, PyList>;
type Set<'py> = Bound<'py, PySet>;

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(agent_devices, m)?)?;
    m.add_function(wrap_pyfunction!(refresh_targets, m)?)?;
    m.add_function(wrap_pyfunction!(device_events, m)?)?;
    m.add_function(wrap_pyfunction!(activity_devices, m)?)?;
    m.add_function(wrap_pyfunction!(activity_grants, m)?)?;
    m.add_function(wrap_pyfunction!(activity_sessions, m)?)?;
    m.add_function(wrap_pyfunction!(activity_visible, m)?)?;
    m.add_function(wrap_pyfunction!(expire_agent_previews, m)?)?;
    m.add_function(wrap_pyfunction!(forget_agent_preview, m)?)?;
    m.add_function(wrap_pyfunction!(bridge_events_stream, m)?)?;
    m.add_class::<AgentFeed>()
}

#[pyfunction]
#[allow(clippy::too_many_arguments)]
pub(super) fn agent_devices<'py>(
    rows: &List<'py>,
    links: &Dict<'py>,
    uid: i64,
    allowed: &Set<'py>,
    studio: &Value<'py>,
    release: &Value<'py>,
    apk: &Value<'py>,
    legacy: &Dict<'py>,
    maximum: &Dict<'py>,
    engines: Vec<String>,
) -> PyResult<Dict<'py>> {
    let py = rows.py();
    let items = PyList::empty(py);
    let version = at(release, &["version"]).unwrap_or_else(|| py.None().into_bound(py));
    for row in rows {
        let owner = row.get_item("user_id")?;
        let owned = owner.eq(uid)?;
        let android = row.get_item("platform")?.eq("android")?;
        if android && !owned {
            continue;
        }
        let link = links
            .get_item(row.get_item("id")?)?
            .filter(|v| !v.is_none());
        let hello = if let Some(link) = &link {
            link.getattr("hello")?.cast_into::<PyDict>()?
        } else {
            PyDict::new(py)
        };
        let card = machine_card(
            &row,
            &hello,
            link.is_some(),
            owned,
            &version,
            &turn_limits(&hello, legacy, maximum)?,
            engines.clone(),
        )?;
        let info = |key: &str| {
            link.as_ref()
                .and_then(|v| v.getattr(key).ok())
                .unwrap_or_else(|| py.None().into_bound(py))
        };
        items.append(device_details(
            &card,
            &hello,
            owned,
            android,
            studio,
            allowed.contains(owner)?,
            &info("studio_warning"),
            &info("studio_verified"),
            apk,
        )?)?;
    }
    let out = obj!(py, "items"=>items);
    if studio.is_truthy()? {
        out.set_item("studio", studio)?;
    }
    if apk.is_truthy()? {
        out.set_item("android_release", apk)?;
    }
    Ok(out)
}

#[pyfunction]
pub(super) fn refresh_targets<'py>(
    rows: &List<'py>,
    links: &Dict<'py>,
    uid: i64,
    engines: Vec<String>,
) -> PyResult<List<'py>> {
    let targets = PyList::empty(rows.py());
    let keys = engines
        .iter()
        .map(|e| format!("{e}_models"))
        .collect::<Vec<_>>();
    for row in rows {
        if !row.get_item("user_id")?.eq(uid)? {
            continue;
        }
        if let Some(link) = links
            .get_item(row.get_item("id")?)?
            .filter(|v| !v.is_none())
        {
            let hello = link.getattr("hello")?;
            for (engine, key) in engines.iter().zip(&keys) {
                if at(&hello, &[key]).is_some_and(|v| v.is_truthy().unwrap_or(false)) {
                    targets.append((&link, engine))?;
                }
            }
        }
    }
    Ok(targets)
}

fn row_dict<'py>(row: &Value<'py>) -> PyResult<Dict<'py>> {
    let item = PyDict::new(row.py());
    item.call_method1("update", (row,))?;
    Ok(item)
}

#[pyfunction]
pub(super) fn device_events<'py>(rows: &List<'py>, limit: usize) -> PyResult<Dict<'py>> {
    let items = PyList::empty(rows.py());
    for row in rows {
        items.append(row_dict(&row)?)?;
    }
    let next = if !items.is_empty() && items.len() == limit {
        Some(items.get_item(items.len() - 1)?.get_item("id")?)
    } else {
        None
    };
    Ok(obj!(rows.py(),"items"=>items,"next"=>next))
}

#[pyfunction]
pub(super) fn activity_devices<'py>(rows: &List<'py>, links: &Dict<'py>) -> PyResult<List<'py>> {
    let agents = PyList::empty(rows.py());
    for row in rows {
        if let Some(link) = links
            .get_item(row.get_item("id")?)?
            .filter(|v| !v.is_none())
        {
            if at(&link.getattr("hello")?, &["project_activity"])
                .is_some_and(|v| v.is_truthy().unwrap_or(false))
            {
                agents.append(row_dict(&row)?)?;
            }
        }
    }
    Ok(agents)
}

#[pyfunction]
pub(super) fn activity_grants<'py>(rows: &List<'py>, allowed: Vec<String>) -> PyResult<Dict<'py>> {
    let projects: HashSet<_> = allowed.into_iter().collect();
    let since = PyDict::new(rows.py());
    for row in rows {
        let project = row.get_item(0)?;
        if projects.contains(project.extract::<&str>()?) {
            since.set_item(project, row.get_item(1)?)?;
        }
    }
    Ok(since)
}

#[pyfunction]
pub(super) fn activity_sessions<'py>(
    data: &Value<'py>,
    hello: &Value<'py>,
    deepseek: &Value<'py>,
    opencode: &Value<'py>,
    unread: &List<'py>,
    hidden: &Set<'py>,
) -> PyResult<(Dict<'py>, Set<'py>)> {
    let visible = PyList::empty(data.py());
    for row in unread {
        if !hidden.contains(row.get_item("chat")?)? {
            visible.append(row)?;
        }
    }
    let items = agent_activity(data, hello, deepseek, opencode, &visible)?;
    let projects = PySet::empty(data.py())?;
    for (_, item) in &items {
        projects.add(item.get_item("project")?)?;
    }
    Ok((items, projects))
}

#[pyfunction]
pub(super) fn activity_visible<'py>(
    items: &Dict<'py>,
    allowed: Option<Vec<String>>,
) -> PyResult<List<'py>> {
    let Some(allowed) = allowed else {
        return Ok(items.values());
    };
    let allowed: HashSet<_> = allowed.into_iter().collect();
    let visible = PyList::empty(items.py());
    for (_, item) in items {
        if allowed.contains(item.get_item("project")?.extract::<&str>()?) {
            visible.append(item)?;
        }
    }
    Ok(visible)
}

#[pyfunction]
pub(super) fn expire_agent_previews(
    cache: &Dict<'_>,
    now: f64,
    lifetime: Option<f64>,
) -> PyResult<()> {
    let mut stale = Vec::new();
    for (uid, kept) in cache {
        let expired = if let Some(ttl) = lifetime {
            now - kept.get_item(3)?.extract::<f64>()? >= ttl
        } else {
            kept.get_item(-1)?.le(now)?
        };
        if expired {
            stale.push(uid);
        }
    }
    for uid in stale {
        cache.del_item(uid)?;
    }
    Ok(())
}

#[pyfunction]
fn forget_agent_preview(
    cache: &Dict<'_>,
    uid: i64,
    session: &Value<'_>,
    pdf: bool,
) -> PyResult<()> {
    if let Some(kept) = cache
        .get_item(uid)?
        .filter(|v| v.is_truthy().unwrap_or(false))
    {
        let bound = if pdf {
            kept.get_item(0)?.get_item(3)?
        } else {
            kept.get_item(1)?
        };
        if bound.eq(session)? {
            cache.del_item(uid)?;
        }
    }
    Ok(())
}

#[pyfunction]
fn bridge_events_stream(
    q: Py<PyAny>,
    first: Option<Py<PyTuple>>,
    live: bool,
    digest: Py<PyAny>,
    access: Py<PyAny>,
    studio: bool,
) -> Task {
    Task::new(move |io| async move {
        let (initial, finished) = Python::attach(|py| {
            bridge_first_event(
                first.as_ref().map(|v| v.bind(py)),
                digest.bind(py),
                access.bind(py),
                studio,
                &py.import("code_transport")?.getattr("_stream_open")?,
            )
        })?;
        drop(first);
        if let Some(line) = initial {
            io.emit(Python::attach(|py| {
                PyString::new(py, &line).into_any().unbind()
            }))
            .await?;
        }
        if finished {
            return Ok(Python::attach(|py| py.None()));
        }
        let mut feed = Python::attach(|py| -> PyResult<_> {
            Ok(AgentFeed::new(
                live,
                !access.is_none(py),
                studio,
                py.import("clock")?.call_method0("NOW")?.extract()?,
            ))
        })?;
        loop {
            let event = io
                .wait(|py| {
                    py.import("asyncio")?.call_method1(
                        "wait_for",
                        (
                            q.bind(py).call_method0("get")?,
                            py.import("code_transport")?.getattr("PING_SEC")?,
                        ),
                    )
                })
                .await;
            let (line, done) = Python::attach(|py| {
                let transport = py.import("code_transport")?;
                let item = match event.as_ref() {
                    Ok(v) => v.bind(py).extract()?,
                    Err(e) if e.is_instance_of::<PyTimeoutError>(py) => {
                        ("ping", py.None().into_bound(py))
                    }
                    Err(e) => return Err(e.clone_ref(py)),
                };
                feed.receive(
                    item,
                    &q.bind(py).getattr("user_id")?,
                    (
                        py.import("clock")?.call_method0("NOW")?.extract()?,
                        transport.getattr("CHECK_SEC")?.extract()?,
                    ),
                    (
                        digest.bind(py).clone(),
                        access.bind(py).clone(),
                        transport.getattr("_stream_open")?,
                    ),
                )
            })?;
            if let Some(line) = line {
                io.emit(Python::attach(|py| {
                    PyString::new(py, &line).into_any().unbind()
                }))
                .await?;
            }
            if done {
                return Ok(Python::attach(|py| py.None()));
            }
        }
    })
}

#[pyclass]
struct AgentFeed {
    waiting: bool,
    shared: bool,
    studio: bool,
    checked: f64,
}

#[pymethods]
impl AgentFeed {
    #[new]
    fn new(live: bool, shared: bool, studio: bool, now: f64) -> Self {
        Self {
            waiting: live,
            shared,
            studio,
            checked: now,
        }
    }

    fn needs_check(&mut self, kind: &str, now: f64, interval: f64) -> bool {
        let due = self.studio
            || self.shared
            || kind == "ping"
            || kind == "ev" && now - self.checked >= interval;
        if due {
            self.checked = now;
        }
        due
    }

    fn receive(
        &mut self,
        item: (&str, Value<'_>),
        uid: &Value<'_>,
        clock: (f64, f64),
        access: (Value<'_>, Value<'_>, Value<'_>),
    ) -> PyResult<(Option<String>, bool)> {
        let (kind, event) = item;
        let (digest, scope, check) = access;
        if self.needs_check(kind, clock.0, clock.1)
            && !checked(&check, &digest, &scope, self.studio)?
        {
            return self.emit("closed", &event, uid);
        }
        self.emit(kind, &event, uid)
    }

    fn emit(
        &mut self,
        kind: &str,
        event: &Value<'_>,
        uid: &Value<'_>,
    ) -> PyResult<(Option<String>, bool)> {
        if kind == "ping" {
            return Ok((Some(": ping\n\n".into()), false));
        }
        if matches!(kind, "offline" | "online" | "closed") {
            return Ok((Some(bridge_sse(kind, &PyDict::new(event.py()))?), true));
        }
        let name = event.get_item("k")?;
        let done = name.eq("done")?;
        if self.waiting && !done && !name.eq("snapshot")? {
            return Ok((None, false));
        }
        let Some(line) = bridge_event_line(event.cast()?, uid, self.shared)? else {
            return Ok((None, false));
        };
        self.waiting = false;
        Ok((Some(line), done))
    }
}
