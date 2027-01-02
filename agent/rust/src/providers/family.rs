//! Семейство потоков Codex. Подзадача может обновить только свою сводку и свои карточки.
use super::progress::{AGENTS_MAX, codex_children};
use super::*;

fn publish<'py>(runner: &Obj<'py>, turn: &Obj<'py>, rows: &List<'py>) -> PyResult<()> {
    let py = turn.py();
    let progress = turn.getattr("progress")?.cast_into::<PyDict>()?;
    let previous = progress.array("agents")?;
    if !rows.eq(previous)? {
        progress.set_item("agents", rows)?;
        runner.call_method1("_send", (turn, row!(py,"k"=>"progress","agents"=>rows)))?;
    }
    Ok(())
}

#[pyfunction]
fn codex_adopt<'py>(
    runner: &Obj<'py>,
    turn: &Obj<'py>,
    child: &Obj<'py>,
    name: &Obj<'py>,
) -> PyResult<()> {
    let py = turn.py();
    let subtasks = turn.getattr("subtasks")?.cast_into::<PyDict>()?;
    if !child.is_instance_of::<PyString>()
        || crate::values::agent_module(py, "limits")?
            .getattr("CHAT_ID")?
            .call_method1("fullmatch", (child,))?
            .is_none()
        || child.eq(turn.getattr("client")?.getattr("thread")?)?
        || (!subtasks.contains(child)? && subtasks.len() >= AGENTS_MAX)
    {
        return Ok(());
    }
    let old = subtasks
        .get_item(child)?
        .unwrap_or_else(|| py.None().into_bound(py));
    subtasks.set_item(child, first([name.clone()], old)?)?;
    let rows = turn
        .getattr("progress")?
        .cast_into::<PyDict>()?
        .array("agents")?;
    let updated = rows.get_slice(0, rows.len());
    for (index, row) in rows.iter().enumerate() {
        if row.get_item("id")?.eq(child)? {
            if name.is_truthy()? {
                let renamed = row.cast::<PyDict>()?.copy()?;
                renamed.set_item("title", name)?;
                updated.set_item(index, renamed)?;
                publish(runner, turn, &updated)?;
            }
            return Ok(());
        }
    }
    if updated.len() < AGENTS_MAX {
        let title = if name.is_truthy()? {
            name.clone()
        } else {
            PyString::new(py, "Агент ").add(prefix(child, 8)?)?
        };
        updated.append(row!(py,"id"=>child,"title"=>title,"status"=>"running","started_at"=>runner.call_method0("now")?))?;
        publish(runner, turn, &updated)?;
    }
    Ok(())
}

fn child_updated<'py>(
    runner: &Obj<'py>,
    row: &Dict<'py>,
    method: &str,
    params: &Dict<'py>,
) -> PyResult<Dict<'py>> {
    let updated = row.copy()?;
    match method {
        "turn/started" | "turn/completed" => {
            let started = method == "turn/started";
            let status = if started {
                "running"
            } else {
                match params.object("turn")?.tag("status")?.as_str() {
                    "completed" => "completed",
                    "interrupted" => "interrupted",
                    "failed" => "errored",
                    _ => "unknown",
                }
            };
            updated.set_item("status", status)?;
            return crate::histories::task_update(
                updated,
                &runner.call_method0("now")?,
                started,
                !started,
                None,
                None,
            );
        }
        "thread/tokenUsage/updated" => {
            let total = usage::token_usage(&params.object("tokenUsage")?.field("total")?)?;
            if let Some(total) = total.map(|v| v.get_item("total")).transpose()?.flatten() {
                updated.set_item("total_tokens", total)?;
            }
        }
        _ => {}
    }
    Ok(updated)
}

#[pyfunction]
fn codex_family<'py>(
    runner: &Obj<'py>,
    turn: &Obj<'py>,
    method: &str,
    params: &Dict<'py>,
) -> PyResult<bool> {
    let py = turn.py();
    let root = turn.getattr("client")?.getattr("thread")?;
    let subtasks = turn.getattr("subtasks")?;
    let known = |id: &Obj<'py>| -> PyResult<bool> {
        Ok(!id.is_none() && (root.eq(id)? || subtasks.contains(id)?))
    };
    if method == "thread/started" {
        let thread = params.object("thread")?;
        let (parent, name) = codex::codex_spawned(&thread)?;
        if known(&parent)? {
            runner.call_method1("_adopt", (turn, thread.field("id")?, name))?;
        }
        return Ok(false);
    }
    let sender = params.field("threadId")?;
    if !known(&sender)? {
        return Ok(false);
    }
    let item = params.object("item")?;
    let collab = matches!(method, "item/started" | "item/completed")
        && item.field("type")?.eq("collabAgentToolCall")?;
    if collab {
        for child in item.array("receiverThreadIds")?.iter() {
            runner.call_method1("_adopt", (turn, child, py.None()))?;
        }
    }
    if sender.eq(root)? {
        return Ok(false);
    }
    let rows = turn
        .getattr("progress")?
        .cast_into::<PyDict>()?
        .array("agents")?;
    if collab {
        let next = codex_children(
            PyList::new(py, [item])?.as_any(),
            Some(&rows),
            Some(AGENTS_MAX),
        )?;
        publish(runner, turn, &next)?;
    } else if matches!(
        method,
        "turn/started" | "turn/completed" | "thread/tokenUsage/updated"
    ) {
        let updated = rows.get_slice(0, rows.len());
        for (index, row) in rows.iter().enumerate() {
            if row.get_item("id")?.eq(&sender)? {
                updated.set_item(
                    index,
                    child_updated(runner, row.cast::<PyDict>()?, method, params)?,
                )?;
            }
        }
        publish(runner, turn, &updated)?;
    } else if method == "serverRequest/resolved" {
        runner.call_method1("_notification", (turn, method, params))?;
    }
    Ok(true)
}

#[pyfunction]
fn codex_child_metrics<'py>(row: &Dict<'py>, child: &Dict<'py>, now: &Obj<'py>) -> PyResult<()> {
    let py = child.py();
    let metrics = crate::values::agent_module(py, "task_metrics")?;
    let status = child.field("status")?;
    let state = if let Ok(state) = status.cast::<PyDict>() {
        state.field("type")?
    } else {
        status
    };
    if state.eq("active")? {
        row.set_item("status", "running")?;
    } else if state.eq("idle")?
        && (row.field("status")?.eq("unknown")?
            || metrics.getattr("ACTIVE")?.contains(row.field("status")?)?)
    {
        row.set_item("status", "completed")?;
    }
    let started = metrics.call_method1("timestamp", (child.field("createdAt")?,))?;
    let ended = metrics.call_method1("timestamp", (child.field("updatedAt")?,))?;
    if !started.is_none() {
        row.set_item("started_at", started)?;
    }
    if !ended.is_none()
        && metrics
            .getattr("TERMINAL")?
            .contains(row.field("status")?)?
    {
        let patch = row!(py, "end_time" => ended);
        crate::histories::task_update(row.clone(), &now.call0()?, false, true, Some(&patch), None)?;
    }
    Ok(())
}

#[pyfunction]
fn codex_children_view<'py>(
    children: &List<'py>,
    current: &Obj<'py>,
    project: &Obj<'py>,
    target: &Obj<'py>,
) -> PyResult<Dict<'py>> {
    let py = children.py();
    let rows = PyDict::new(py);
    for row in children.iter() {
        rows.set_item(row.get_item("id")?, row.cast::<PyDict>()?.copy()?)?;
    }
    if !current.is_none() && current.getattr("project")?.eq(project)? {
        for row in current
            .getattr("progress")?
            .cast_into::<PyDict>()?
            .array("agents")?
            .iter()
        {
            let id = row.get_item("id")?;
            let old = rows.call_method1("setdefault", (id, PyDict::new(py)))?;
            old.call_method1("update", (row,))?;
        }
    }
    rows.call_method1("pop", (target, py.None()))?;
    Ok(row!(py,"items"=>rows.values()))
}

pub(super) fn register(module: &Bound<'_, PyModule>) -> PyResult<()> {
    expose!(
        module,
        codex_adopt,
        codex_family,
        codex_child_metrics,
        codex_children_view
    )
}
