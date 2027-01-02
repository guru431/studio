//! Сводки состояния для трея и обновления. В них не попадает содержимое заданий.
use crate::values::{field, get};
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyInt, PyList, PyString};

#[pyclass]
struct WaitNotice {
    since: Option<f64>,
    sent: bool,
}

#[pymethods]
impl WaitNotice {
    #[new]
    fn new() -> Self {
        Self {
            since: None,
            sent: false,
        }
    }

    fn check(&mut self, waiting: usize, now: f64, delay: f64) -> bool {
        if waiting == 0 {
            self.since = None;
            self.sent = false;
            return false;
        }
        let since = self.since.get_or_insert(now);
        if self.sent || now - *since < delay {
            return false;
        }
        self.sent = true;
        true
    }
}

#[pyfunction]
fn bridge_welcome<'py>(
    frame: &Bound<'py, PyDict>,
    name_ok: &Bound<'py, PyAny>,
) -> PyResult<Bound<'py, pyo3::types::PyTuple>> {
    let py = frame.py();
    let none = || py.None().into_bound(py);
    let version = field(frame, "studio_version")?;
    let version = if version.extract::<&str>().is_ok_and(|s| {
        s.split('.').count() == 3
            && s.split('.').all(|part| {
                (1..=6).contains(&part.len()) && part.bytes().all(|c| c.is_ascii_digit())
            })
    }) {
        version
    } else {
        none()
    };
    let login = field(frame, "login")?;
    let login = if login.is_instance_of::<PyString>() && login.is_truthy()? {
        login
    } else {
        none()
    };
    let name = field(frame, "name")?;
    let name = if name.is_instance_of::<PyString>() && name_ok.call1((&name,))?.is_truthy()? {
        name.call_method0("strip")?
    } else {
        none()
    };
    let id = field(frame, "agent_id")?;
    let id = if id.is_exact_instance_of::<PyInt>() && id.gt(0)? {
        id
    } else {
        none()
    };
    pyo3::types::PyTuple::new(py, [version, login, name, id])
}

#[pyfunction]
fn runner_live<'py>(turns: &Bound<'py, PyDict>) -> PyResult<Bound<'py, PyDict>> {
    let live = PyDict::new(turns.py());
    for (chat, t) in turns.iter() {
        live.set_item(chat, t.getattr("asks")?.is_truthy()?)?;
    }
    Ok(live)
}

#[pyfunction]
fn runner_asks<'py>(turns: &Bound<'py, PyDict>) -> PyResult<Bound<'py, PyList>> {
    let py = turns.py();
    let out = PyList::empty(py);
    for (_, t) in turns.iter() {
        for (id, ask) in t.getattr("asks")?.cast::<PyDict>()?.iter() {
            let status = get(&ask.getattr("event")?, "kind")?;
            if matches!(status.extract::<&str>(), Ok("permission" | "question")) {
                out.append(row!(py,"project"=>t.getattr("pid")?,"chat"=>t.getattr("chat")?,
                    "project_name"=>t.getattr("project")?.getattr("name")?,"status"=>status,"request_id"=>id))?;
            }
        }
    }
    Ok(out)
}

#[pyfunction]
fn runner_activity<'py>(
    turns: &Bound<'py, PyDict>,
    now: &Bound<'py, PyAny>,
) -> PyResult<Bound<'py, PyList>> {
    let py = turns.py();
    let out = PyList::empty(py);
    for (_, t) in turns.iter() {
        let item = row!(py,"project"=>t.getattr("pid")?,"chat"=>t.getattr("chat")?,
            "running"=>true,"asking"=>t.getattr("asks")?.is_truthy()?);
        let model = get(&t.getattr("settings")?, "model")?;
        if model.is_truthy()? {
            item.set_item("model", model)?;
        }
        if t.getattr("queue_paused")?.is_truthy()? && t.getattr("queued")?.is_truthy()? {
            item.set_item("queue_paused", true)?;
            item.set_item("queue_count", t.getattr("queued")?.len()?)?;
            let until = t.getattr("pause_until")?;
            if until.is_truthy()? {
                let left = until.sub(now.call0()?)?;
                if left.gt(0)? {
                    item.set_item("queue_remaining", left)?;
                } else {
                    item.set_item("queue_remaining", 0)?;
                }
            }
        }
        out.append(item)?;
    }
    Ok(out)
}

fn counts(runners: &Bound<'_, PyAny>) -> PyResult<(usize, usize)> {
    let (mut tasks, mut waiting) = (0, 0);
    for runner in runners.try_iter()? {
        let runner = runner?;
        if runner.is_none() {
            continue;
        }
        for (_, ask) in runner.call_method0("live")?.cast::<PyDict>()?.iter() {
            tasks += 1;
            waiting += usize::from(ask.is_truthy()?);
        }
    }
    Ok((tasks, waiting))
}

fn desktop(agent: &Bound<'_, PyAny>) -> PyResult<bool> {
    Ok(!agent.is_none()
        && agent
            .getattr("desktop")?
            .call_method0("status")?
            .get_item("active")?
            .is_truthy()?)
}

#[pyfunction]
fn update_holds<'py>(
    runners: &Bound<'py, PyAny>,
    agent: &Bound<'py, PyAny>,
) -> PyResult<Bound<'py, PyDict>> {
    let (tasks, asking) = counts(runners)?;
    let requests = if agent.is_none() {
        0
    } else {
        agent
            .getattr("restart_blocking_requests")?
            .extract::<usize>()?
    };
    Ok(
        row!(agent.py(),"tasks"=>tasks,"asking"=>asking,"desktop"=>desktop(agent)?,"requests"=>requests),
    )
}

#[pyfunction]
fn update_active(
    runners: &Bound<'_, PyAny>,
    agent: &Bound<'_, PyAny>,
    studio: &Bound<'_, PyAny>,
    probing: bool,
) -> PyResult<bool> {
    if probing
        || (!agent.is_none()
            && (desktop(agent)?
                || agent.getattr("software")?.getattr("busy")?.is_truthy()?
                || (!studio.is_none() && studio.getattr("state")?.eq("installing")?)
                || agent.getattr("mirror_active")?.is_truthy()?
                || agent.getattr("restart_blocking_requests")?.gt(0)?))
    {
        return Ok(true);
    }
    for runner in runners.try_iter()? {
        let runner = runner?;
        if !runner.is_none() && runner.call_method0("live")?.is_truthy()? {
            return Ok(true);
        }
    }
    Ok(false)
}

#[pyfunction]
fn bridge_activity<'py>(
    runners: &Bound<'py, PyAny>,
    agent: &Bound<'py, PyAny>,
    quit_when_idle: bool,
) -> PyResult<Bound<'py, PyDict>> {
    let (tasks, waiting) = counts(runners)?;
    let active = desktop(agent)?;
    let updating = agent.hasattr("updater")?
        && !agent.getattr("updater")?.is_none()
        && matches!(
            agent
                .getattr("updater")?
                .getattr("state")?
                .extract::<&str>(),
            Ok("preparing" | "waiting")
        );
    let out = row!(agent.py(),"tasks"=>tasks,"waiting"=>waiting,"desktop_active"=>active,
        "quit_when_idle"=>quit_when_idle,"updating"=>updating);
    let (mut queued, mut paused) = (0, 0);
    for runner in runners.try_iter()? {
        let runner = runner?;
        if !runner.hasattr("_turns")? {
            continue;
        }
        for (_, turn) in runner.getattr("_turns")?.cast::<PyDict>()?.iter() {
            if turn.hasattr("queued")? {
                queued += turn.getattr("queued")?.len()?;
            }
            if turn.hasattr("queue_paused")? {
                paused += usize::from(turn.getattr("queue_paused")?.is_truthy()?);
            }
        }
    }
    let unsent = if agent.hasattr("_unsent")? {
        agent.getattr("_unsent")?.len()?
    } else {
        0
    };
    if queued + paused + unsent > 0 {
        out.set_item("queued", queued)?;
        out.set_item("paused", paused)?;
        out.set_item("unsent", unsent)?;
    }
    Ok(out)
}

pub(crate) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_class::<WaitNotice>()?;
    m.add_function(wrap_pyfunction!(bridge_welcome, m)?)?;
    m.add_function(wrap_pyfunction!(runner_live, m)?)?;
    m.add_function(wrap_pyfunction!(runner_asks, m)?)?;
    m.add_function(wrap_pyfunction!(runner_activity, m)?)?;
    m.add_function(wrap_pyfunction!(update_holds, m)?)?;
    m.add_function(wrap_pyfunction!(update_active, m)?)?;
    m.add_function(wrap_pyfunction!(bridge_activity, m)?)
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn one_notice_for_continuous_wait() {
        let mut notice = WaitNotice::new();
        assert!(!notice.check(1, 1., 60.));
        assert!(!notice.check(2, 60., 60.));
        assert!(notice.check(1, 61., 60.));
        assert!(!notice.check(2, 122., 60.));
        assert!(!notice.check(0, 123., 60.));
        assert!(!notice.check(1, 124., 60.));
        assert!(notice.check(1, 184., 60.));
    }
}
