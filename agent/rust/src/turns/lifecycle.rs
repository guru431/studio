//! Жизненный цикл основного ответа и фоновых задач Claude Code.
//! Состояния применяются в той же задаче asyncio, что и сообщения SDK.
use super::*;
use crate::histories::task_update;
use crate::values::get;

fn attr<'py>(item: &Bound<'py, PyAny>, key: &str) -> PyResult<Bound<'py, PyAny>> {
    match item.getattr(key) {
        Err(err) if err.is_instance_of::<pyo3::exceptions::PyAttributeError>(item.py()) => {
            Ok(item.py().None().into_bound(item.py()))
        }
        result => result,
    }
}

fn valid_id(id: &Bound<'_, PyAny>) -> bool {
    id.extract::<&str>().is_ok_and(|s| {
        (1..=64).contains(&s.len())
            && s.bytes()
                .all(|b| b.is_ascii_alphanumeric() || matches!(b, b'_' | b'-'))
    })
}

fn terminal(status: &Bound<'_, PyAny>) -> bool {
    matches!(
        status.extract::<&str>(),
        Ok("completed" | "failed" | "stopped")
    )
}

fn current<'py>(
    previous: &Bound<'py, PyAny>,
    id: &Bound<'py, PyAny>,
) -> PyResult<Bound<'py, PyDict>> {
    if let Ok(d) = previous.cast::<PyDict>() {
        return d.copy();
    }
    Ok(
        row!(id.py(),"id"=>id,"title"=>format!("Агент {}",id.extract::<&str>()?),"status"=>"running"),
    )
}

#[pyfunction]
fn child_hook<'py>(
    t: &Bound<'py, PyAny>,
    data: &Bound<'py, PyDict>,
    now: &Bound<'py, PyAny>,
) -> PyResult<bool> {
    let id = field(data, "agent_id")?;
    if !valid_id(&id) || t.getattr("finishing")?.is_truthy()? {
        return Ok(false);
    }
    let children = t.getattr("child_states")?;
    let previous = children.call_method1("get", (&id,))?;
    let row = current(&previous, &id)?;
    let start = field(data, "hook_event_name")?.eq("SubagentStart")?;
    let stopped = t.getattr("stopped")?.is_truthy()? || t.getattr("closing")?.is_truthy()?;
    // SubagentStop вызывается до финального ответа. Подтверждённый итог не затираем.
    if !start && !stopped && terminal(&get(&previous, "status")?) {
        return Ok(false);
    }
    row.set_item(
        "status",
        if stopped {
            "stopped"
        } else if start {
            "running"
        } else {
            "unknown"
        },
    )?;
    let row = task_update(row, &now.call0()?, start, stopped, None, None)?;
    if row.eq(previous)? {
        return Ok(false);
    }
    children.set_item(id, row)?;
    Ok(true)
}

#[pyfunction]
fn observe_input(t: &Bound<'_, PyAny>, message: &Bound<'_, PyAny>) -> PyResult<()> {
    let unread = t.getattr("unread")?;
    let id = message.getattr("uuid")?;
    if unread.contains(&id)? {
        unread.call_method1("discard", (id,))?;
        t.setattr("answered", false)?;
    } else if get(&message.getattr("origin")?, "kind")?.eq("task-notification")? {
        // Один ввод CLI может объединить несколько уведомлений.
        let notices = t.getattr("background_notices")?;
        t.getattr("background_reply")?
            .call_method1("update", (&notices,))?;
        notices.call_method0("clear")?;
        t.setattr("cli_state", t.py().None())?;
    }
    Ok(())
}

#[pyfunction]
fn task_event<'py>(
    t: &Bound<'py, PyAny>,
    message: &Bound<'py, PyAny>,
    now: &Bound<'py, PyAny>,
) -> PyResult<bool> {
    let py = t.py();
    let data = message.getattr("data")?;
    let kind = message.getattr("subtype")?;
    let start = match kind.extract::<&str>() {
        Ok("session_state_changed") => {
            let state = get(&data, "state")?;
            if matches!(
                state.extract::<&str>(),
                Ok("idle" | "running" | "requires_action")
            ) {
                t.setattr("cli_state", state)?;
            }
            return Ok(false);
        }
        Ok("task_started") => true,
        Ok("task_progress" | "task_notification" | "task_updated") => false,
        _ => return Ok(false),
    };
    let value = |key: &str| -> PyResult<Bound<'py, PyAny>> {
        let v = attr(message, key)?;
        if v.is_truthy()? {
            Ok(v)
        } else {
            get(&data, key)
        }
    };
    let id = value("task_id")?;
    if !valid_id(&id) {
        return Ok(false);
    }
    let tasks = t.getattr("background_tasks")?;
    let children = t.getattr("child_states")?;
    let previous = children.call_method1("get", (&id,))?;
    let task_type = value("task_type")?;
    let category = task_type.extract::<&str>().unwrap_or("");
    let known = tasks.call_method1("get", (&id,))?;
    let workflow = if known.is_truthy()? {
        known.eq("local_workflow")?
    } else {
        category == "local_workflow"
    };
    let patch = value("patch")?;
    let mut status = value("status")?;
    if !status.is_truthy()? {
        status = get(&patch, "status")?;
    }
    if start && matches!(category, "local_agent" | "local_workflow" | "local_bash") {
        tasks.set_item(&id, &task_type)?;
    }
    if terminal(&status) || status.eq("killed")? {
        tasks.call_method1("pop", (&id, py.None()))?;
        if kind.eq("task_notification")? {
            t.getattr("background_notices")?
                .call_method1("add", (&id,))?;
            t.setattr("cli_state", py.None())?;
        }
    }
    // Workflow и команды оболочки удерживают ход, но не являются дочерними агентами.
    if workflow
        || (previous.is_none()
            && (!start
                || !matches!(
                    category,
                    "local_agent" | "remote_agent" | "agent" | "subagent"
                )))
    {
        return Ok(false);
    }
    let row = current(&previous, &id)?;
    let description = value("description")?;
    if description.is_instance_of::<PyString>() && description.is_truthy()? {
        row.set_item("title", slice(&description, 0, 200)?)?;
    }
    if terminal(&status) || status.eq("running")? {
        row.set_item("status", status)?;
    } else if status.eq("killed")? {
        row.set_item("status", "stopped")?;
    } else if start {
        row.set_item("status", "running")?;
    }
    let ended = terminal(&field(&row, "status")?);
    let row = task_update(
        row,
        &now.call0()?,
        start,
        ended,
        Some(&patch),
        Some(&value("usage")?),
    )?;
    if row.eq(previous)? {
        return Ok(false);
    }
    children.set_item(id, row)?;
    Ok(true)
}

#[pyfunction]
fn settle_input(t: &Bound<'_, PyAny>, result: &Bound<'_, PyAny>) -> PyResult<()> {
    let reply = t.getattr("background_reply")?;
    let notices = t.getattr("background_notices")?;
    let mut pending = t.getattr("pending")?.extract::<usize>()?;
    if !result.is_none() {
        t.setattr("answered", true)?;
        let origin = attr(result, "origin")?;
        // Ответ на фоновое уведомление не подтверждает ввод пользователя.
        if get(&origin, "kind")?.eq("task-notification")? || (origin.is_none() && pending == 0) {
            if reply.is_truthy()? {
                reply.call_method0("clear")?;
            } else {
                notices.call_method0("clear")?;
            }
        } else {
            pending = pending.saturating_sub(1);
        }
        if result.getattr("is_error")?.is_truthy()? {
            pending = 0;
        }
    }
    if t.getattr("cli_state")?.eq("idle")? {
        // CLI мог поглотить уточнение текущим ответом. Без ответа после повтора
        // ввода ждём ResultMessage, даже если idle пришёл первым.
        if !t.getattr("unread")?.is_truthy()? && t.getattr("answered")?.is_truthy()? {
            pending = 0;
        }
        if pending == 0 && !t.getattr("background_tasks")?.is_truthy()? {
            notices.call_method0("clear")?;
            reply.call_method0("clear")?;
        }
    }
    t.setattr("pending", pending)
}

#[pyfunction]
fn answer_cache<'py>(
    t: &Bound<'py, PyAny>,
    model: &Bound<'py, PyAny>,
    message_id: &Bound<'py, PyAny>,
    usage: &Bound<'py, PyAny>,
    permissions: &Bound<'py, PyAny>,
    now: &Bound<'py, PyAny>,
) -> PyResult<Option<Bound<'py, PyDict>>> {
    let py = t.py();
    let context = t.getattr("context")?;
    if !context.is_truthy()?
        || !model.is_instance_of::<PyString>()
        || model.eq("<synthetic>")?
        || !message_id.is_instance_of::<PyString>()
    {
        return Ok(None);
    }
    let previous = get(&context, "cache")?;
    let same = get(&previous, "model")?.eq(model)?;
    let mut ttl = permissions.call_method1("claude_cache_ttl", (usage,))?;
    let cache = if same
        && get(&previous, "message_id")?.eq(message_id)?
        && !get(&previous, "updated_at")?.is_none()
    {
        if ttl.is_none() || get(&previous, "ttl_seconds")?.eq(&ttl)? {
            return Ok(None);
        }
        let copy = previous.cast::<PyDict>()?.copy()?;
        copy.set_item("ttl_seconds", ttl)?;
        copy
    } else {
        if same && ttl.is_none() {
            let cached = get(
                &permissions.call_method1("token_usage", (usage,))?,
                "cached",
            )?;
            if !cached.is_none() && cached.gt(0)? {
                ttl = get(&previous, "ttl_seconds")?;
            }
        }
        row!(py,"updated_at"=>now.call0()?,"model"=>model,"message_id"=>message_id,"ttl_seconds"=>ttl)
    };
    let context = context.cast::<PyDict>()?.copy()?;
    context.set_item("cache", cache)?;
    t.setattr("context", &context)?;
    let event = row!(py,"k"=>"context");
    event.update(context.as_mapping())?;
    Ok(Some(event))
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(child_hook, m)?)?;
    m.add_function(wrap_pyfunction!(observe_input, m)?)?;
    m.add_function(wrap_pyfunction!(task_event, m)?)?;
    m.add_function(wrap_pyfunction!(settle_input, m)?)?;
    m.add_function(wrap_pyfunction!(answer_cache, m)?)
}
