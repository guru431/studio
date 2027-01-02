//! Кадры хода и снимок для повторного подключения.
use super::events::{ascii_size, clip};
use super::*;
use pyo3::types::PyBool;

#[pyfunction]
fn token_metrics<'py>(t: &Bound<'py, PyAny>) -> PyResult<Bound<'py, PyDict>> {
    let metrics = PyDict::new(t.py());
    for name in ["turn_tokens", "turn_output_tokens", "token_elapsed_ms"] {
        let value = t.getattr(name)?;
        if !value.is_none() {
            metrics.set_item(name, value)?;
        }
    }
    Ok(metrics)
}

#[pyfunction]
fn add_turn_tokens<'py>(
    t: &Bound<'py, PyAny>,
    usage: &Bound<'py, PyAny>,
    monotonic: &Bound<'py, PyAny>,
) -> PyResult<Option<Bound<'py, PyDict>>> {
    if !usage.is_truthy()? {
        return Ok(None);
    }
    let before = token_metrics(t)?;
    for (field, key) in [("turn_tokens", "total"), ("turn_output_tokens", "output")] {
        if usage.contains(key)? {
            let prev = t.getattr(field)?;
            let n = usage.get_item(key)?;
            t.setattr(field, if prev.is_none() { n } else { prev.add(n)? })?;
        }
    }
    if before.eq(token_metrics(t)?)? {
        return Ok(None);
    }
    if !t.getattr("turn_output_tokens")?.is_none() {
        let elapsed =
            monotonic.call0()?.extract::<f64>()? - t.getattr("started")?.extract::<f64>()?;
        t.setattr("token_elapsed_ms", (elapsed * 1000.) as u64)?;
    }
    let event = row!(t.py(),"k"=>"context");
    event.update(token_metrics(t)?.as_mapping())?;
    Ok(Some(event))
}

#[pyfunction]
fn turn_activity<'py>(
    t: &Bound<'py, PyAny>,
    state: &str,
    tool: &Bound<'py, PyAny>,
) -> PyResult<Option<Bound<'py, PyDict>>> {
    let state = if t.getattr("asks")?.is_truthy()? {
        "waiting"
    } else {
        state
    };
    let current = row!(t.py(),"state"=>state);
    if state == "tool" && tool.is_truthy()? {
        current.set_item("tool", clip(tool, 200)?)?;
    }
    if current.eq(t.getattr("activity")?)? {
        return Ok(None);
    }
    t.setattr("activity", &current)?;
    let event = row!(t.py(),"k"=>"activity");
    event.update(current.as_mapping())?;
    Ok(Some(event))
}

#[pyfunction]
fn turn_frame<'py>(t: &Bound<'py, PyAny>, e: &Bound<'py, PyDict>) -> PyResult<Bound<'py, PyDict>> {
    let frame = row!(t.py(),"t"=>"ev","project"=>t.getattr("pid")?,"chat"=>t.getattr("chat")?,
        "turn"=>t.getattr("turn")?,"e"=>e);
    let kind = field(e, "k")?;
    if kind.eq("ask")? || kind.eq("done")? || field(e, "waiting")?.is(PyBool::new(t.py(), true)) {
        frame.set_item("project_name", t.getattr("project")?.getattr("name")?)?;
    }
    Ok(frame)
}

#[pyfunction]
fn record_event<'py>(
    t: &Bound<'py, PyAny>,
    e: &Bound<'py, PyDict>,
) -> PyResult<Bound<'py, PyDict>> {
    let feed = t.getattr("feed")?;
    feed.call_method1("note", (e,))?;
    let kind = field(e, "k")?;
    if kind.eq("step")? || kind.eq("result")? {
        let id = field(e, "id")?;
        for step in feed.getattr("steps")?.try_iter()? {
            let step = step?;
            if step.get_item("id")?.eq(&id)? {
                step.call_method1("setdefault", ("status", "running"))?;
                if kind.eq("result")? {
                    let status = if field(e, "error")?.is_truthy()? {
                        "failed"
                    } else {
                        "completed"
                    };
                    step.set_item("status", e.call_method1("get", ("status", status))?)?;
                }
                break;
            }
        }
    }
    turn_frame(t, e)
}

#[pyfunction]
fn done_event<'py>(
    t: &Bound<'py, PyAny>,
    failure: &Bound<'py, PyAny>,
    stopped: &str,
) -> PyResult<Bound<'py, PyDict>> {
    let py = t.py();
    let done = if t.getattr("closing")?.is_truthy()? {
        row!(py,"k"=>"done","status"=>"error","message"=>stopped)
    } else if t.getattr("stopped")?.is_truthy()? {
        row!(py,"k"=>"done","status"=>"stopped")
    } else if !failure.is_none() {
        row!(py,"k"=>"done","status"=>"error","message"=>failure)
    } else {
        row!(py,"k"=>"done","status"=>"done")
    };
    if !t.getattr("accepted")?.is_truthy()? && !t.getattr("start_attempted")?.is_truthy()? {
        done.set_item("not_started", true)?;
    }
    let times = t.getattr("times")?;
    if times.is_truthy()? {
        done.update(times.cast::<PyDict>()?.as_mapping())?;
    }
    done.update(token_metrics(t)?.as_mapping())?;
    let model = t.getattr("answer_model")?;
    if !model.is_none() {
        done.set_item("model", model)?;
    }
    if t.getattr("queued")?.is_truthy()? {
        done.set_item("unsent", queue::unsent(t)?)?;
    }
    Ok(done)
}

#[pyfunction]
fn turn_snapshot<'py>(
    t: &Bound<'py, PyAny>,
    text: &Bound<'py, PyAny>,
    steps: &Bound<'py, PyList>,
    asks: &Bound<'py, PyList>,
    details: &Bound<'py, PyDict>,
    budget: isize,
    fit: &Bound<'py, PyAny>,
) -> PyResult<Bound<'py, PyDict>> {
    let py = t.py();
    let followups = PyList::empty(py);
    let items = match details.get_item("followups")? {
        Some(copy) => copy,
        None => t.getattr("followups")?,
    };
    for item in items.try_iter()? {
        followups.append(item?.cast::<PyDict>()?.copy()?)?;
    }
    let queue = queue::queue_state(t)?;
    let room =
        budget - (ascii_size(asks)? + ascii_size(&followups)? + ascii_size(&queue)?) as isize;
    let message = row!(py,"text"=>text,"steps"=>steps);
    for key in ["timeline", "progress"] {
        if let Some(value) = details.get_item(key)?
            && value.is_truthy()?
        {
            message.set_item(key, value)?;
        }
    }
    let ordered = message.contains("timeline")?;
    let compact = timeline::timeline_compact(&message)?;
    let body = fit
        .call1((PyList::new(py, [compact])?, room))?
        .get_item(0)?
        .cast_into::<PyDict>()?;
    let kept = field(&body, "steps")?;
    if !field(&body, "text")?.eq(text)?
        || kept.len()? != steps.len()
        || (ordered && !body.contains("timeline")?)
    {
        for item in followups.iter() {
            item.call_method1("pop", ("position", py.None()))?;
        }
    }
    let event = row!(py,"k"=>"snapshot","text"=>field(&body,"text")?,"steps"=>kept,"asks"=>asks);
    for key in ["context", "settings", "activity"] {
        let value = t.getattr(key)?;
        if value.is_truthy()? {
            event.set_item(key, value)?;
        }
        if key == "context"
            && let Some(metrics) = details.get_item("token_metrics")?
        {
            event.update(metrics.cast::<PyDict>()?.as_mapping())?;
        }
    }
    for key in ["timeline", "progress"] {
        if let Some(value) = body.get_item(key)? {
            event.set_item(key, value)?;
        }
    }
    let owner = t.getattr("owner")?;
    if owner.is_truthy()? {
        event.set_item("owner", owner)?;
        event.set_item("accepted", t.getattr("accepted")?)?;
    }
    if t.getattr("queued")?.is_truthy()? {
        event.set_item("queue", queue)?;
    }
    if t.getattr("queue_paused")?.is_truthy()? {
        event.set_item("queue_paused", true)?;
    }
    if let Some(value) = details.get_item("remaining")? {
        event.set_item("remaining", value)?;
    }
    if !followups.is_empty() {
        event.set_item("followups", followups)?;
    }
    Ok(event)
}

#[pyfunction]
fn answers_ok(answers: &Bound<'_, PyAny>) -> bool {
    answers.cast::<PyDict>().is_ok_and(|d| {
        d.iter().all(|(k, v)| {
            k.is_instance_of::<PyString>()
                && (v.is_instance_of::<PyString>()
                    || v.cast::<PyList>()
                        .is_ok_and(|items| items.iter().all(|s| s.is_instance_of::<PyString>())))
        })
    })
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(token_metrics, m)?)?;
    m.add_function(wrap_pyfunction!(add_turn_tokens, m)?)?;
    m.add_function(wrap_pyfunction!(turn_activity, m)?)?;
    m.add_function(wrap_pyfunction!(turn_frame, m)?)?;
    m.add_function(wrap_pyfunction!(record_event, m)?)?;
    m.add_function(wrap_pyfunction!(done_event, m)?)?;
    m.add_function(wrap_pyfunction!(turn_snapshot, m)?)?;
    m.add_function(wrap_pyfunction!(answers_ok, m)?)
}
