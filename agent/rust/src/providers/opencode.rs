//! Метки расширений ACP OpenCode. Чужой или непроверенный ребёнок не становится родителем.
use super::*;
use pyo3::types::PyBool;

const CHILD: &str = "opencode/child-session";
const SESSION_ID: &str = r"ses_[A-Za-z0-9_-]{1,200}";

fn valid_id(id: &Obj<'_>) -> PyResult<bool> {
    Ok(id.is_instance_of::<PyString>()
        && !crate::values::agent_module(id.py(), "opencode_events")?
            .getattr("SESSION_ID")?
            .call_method1("fullmatch", (id,))?
            .is_none())
}

#[pyfunction]
fn opencode_child_meta<'py>(update: &Dict<'py>) -> PyResult<Obj<'py>> {
    update.object("_meta")?.field(CHILD)
}

fn checked<'py>(
    raw: &Dict<'py>,
    root: &Obj<'py>,
    known: &Dict<'py>,
) -> PyResult<Option<Dict<'py>>> {
    let py = raw.py();
    let id = raw.field("id")?;
    let parent = raw.field("parentID")?;
    let level = raw.field("depth")?;
    if !valid_id(&id)?
        || !valid_id(&parent)?
        || id.eq(root)?
        || id.eq(&parent)?
        || !level.is_exact_instance_of::<PyInt>()
    {
        return Ok(None);
    }
    let depth = level.extract::<usize>().unwrap_or_default();
    if !(1..=16).contains(&depth) {
        return Ok(None);
    }
    if parent.eq(root)? {
        if depth != 1 {
            return Ok(None);
        }
    } else {
        let Some(row) = known.get_item(&parent)? else {
            return Ok(None);
        };
        if !row.cast::<PyDict>()?.field("depth")?.eq(depth - 1)? {
            return Ok(None);
        }
    }
    if let Some(row) = known.get_item(&id)? {
        let row = row.cast::<PyDict>()?;
        if !row.field("parent")?.eq(&parent)? || !row.field("depth")?.eq(depth)? {
            return Ok(None);
        }
    } else if known.len() >= 50 {
        return Ok(None);
    }
    let title = default_text(&raw.field("title")?, "Подзадача")?;
    let title = crate::values::agent_module(py, "events")?.call_method1("clip", (title, 200))?;
    Ok(Some(
        row!(py,"id"=>id,"parent"=>parent,"depth"=>depth,"title"=>title),
    ))
}

#[pyfunction]
fn opencode_child<'py>(
    update: &Dict<'py>,
    root: &Obj<'py>,
    known: &Dict<'py>,
) -> PyResult<Obj<'py>> {
    let py = update.py();
    let Some(raw) = update.object("_meta")?.get_item(CHILD)? else {
        return Ok(py.None().into_bound(py));
    };
    let child = match raw.cast::<PyDict>() {
        Ok(raw) => checked(raw, root, known)?,
        Err(_) => None,
    };
    Ok(child
        .map(Bound::into_any)
        .unwrap_or_else(|| PyBool::new(py, false).to_owned().into_any()))
}

#[pyfunction]
fn opencode_child_status<'py>(
    params: &Obj<'py>,
    root: &Obj<'py>,
    known: &Dict<'py>,
) -> PyResult<Option<Dict<'py>>> {
    let Ok(data) = params.cast::<PyDict>() else {
        return Ok(None);
    };
    if !data.field("rootSessionId")?.eq(root)? || !data.field("type")?.eq("status")? {
        return Ok(None);
    }
    let state = data.tag("status")?;
    let status = match state.as_str() {
        "created" | "running" => "running",
        "cancelled" | "interrupted" => "stopped",
        "completed" | "failed" | "stopped" => &state,
        _ => return Ok(None),
    };
    let raw = row!(params.py(),"id"=>data.field("childSessionId")?,"parentID"=>data.field("parentSessionId")?,
        "depth"=>data.field("depth")?,"title"=>data.field("title")?);
    let result = checked(&raw, root, known)?;
    if let Some(row) = &result {
        row.set_item("status", status)?;
    }
    Ok(result)
}

#[pyfunction]
fn opencode_adopt<'py>(
    update: &Dict<'py>,
    step: &Dict<'py>,
    session: &Obj<'py>,
    subtasks: &Dict<'py>,
) -> PyResult<()> {
    let output = update.object("rawOutput")?;
    for source in [output.object("metadata")?, output] {
        let child = first([source.field("sessionId")?], source.field("sessionID")?)?;
        let parent = first(
            [source.field("parentSessionId")?],
            source.field("parentSessionID")?,
        )?;
        if !valid_id(&child)?
            || child.eq(session)?
            || !parent.eq(session)?
            || (subtasks.len() >= 50 && !subtasks.contains(&child)?)
        {
            continue;
        }
        let data = step.object("input")?;
        let mut name = subtasks.get_item(&child)?;
        for v in [
            step.field("tool")?,
            data.field("description")?,
            data.field("subagent_type")?,
        ] {
            if v.is_instance_of::<PyString>() && !v.eq("Tool")? {
                let text = v.call_method0("strip")?;
                if text.is_truthy()? {
                    name = Some(prefix(&text, 200)?);
                    break;
                }
            }
        }
        subtasks.set_item(child, name)?;
        break;
    }
    Ok(())
}

#[pyfunction]
pub(super) fn opencode_commands<'py>(update: &Dict<'py>) -> PyResult<List<'py>> {
    let py = update.py();
    let clip = crate::values::agent_module(py, "events")?.getattr("clip")?;
    let out = PyList::empty(py);
    for row in update.array("availableCommands")?.iter().take(100) {
        let Ok(row) = row.cast::<PyDict>() else {
            continue;
        };
        let name = row.tag("name")?;
        if (1..=100).contains(&name.len())
            && name
                .bytes()
                .all(|c| c.is_ascii_alphanumeric() || b"_.:-".contains(&c))
        {
            let text = default_text(&row.field("description")?, "")?;
            out.append(row!(py,"name"=>name,"description"=>clip.call1((text,300))?))?;
        }
    }
    Ok(out)
}

#[pyfunction]
fn opencode_status<'py>(update: &Dict<'py>) -> PyResult<Dict<'py>> {
    let py = update.py();
    let result = PyDict::new(py);
    let meta = update.field("_meta")?;
    if meta.is_truthy()? && !meta.is_instance_of::<PyDict>() {
        return Ok(result);
    }
    let meta = update.object("_meta")?;
    // Из тела ошибки переносим только числовой статус.
    if meta.contains("opencode/retry")? {
        let raw = meta.object("opencode/retry")?;
        let attempt = raw.field("attempt")?;
        let retry =
            if attempt.is_exact_instance_of::<PyInt>() && attempt.gt(0)? && attempt.lt(10000)? {
                let next = default_text(&raw.field("nextRetryAt")?, "")?;
                let row = row!(py,"attempt"=>attempt,"next"=>prefix(&next,64)?);
                let code = raw.object("error")?.field("status")?;
                if code.is_exact_instance_of::<PyInt>() {
                    row.set_item("status", code)?;
                }
                Some(row)
            } else {
                None
            };
        result.set_item("retry", retry)?;
    }
    let source = if update.field("sessionUpdate")?.eq("compaction_update")? {
        update.clone()
    } else {
        meta.object("opencode/compaction")?
    };
    let status = source.tag("status")?;
    if matches!(
        status.as_str(),
        "started" | "in_progress" | "completed" | "failed"
    ) {
        result.set_item("compaction", status)?;
    }
    Ok(result)
}

fn number<'py>(row: &Dict<'py>, key: &str) -> PyResult<Obj<'py>> {
    crate::values::agent_module(row.py(), "task_metrics")?
        .call_method1("number", (row.field(key)?,))
}

#[pyfunction]
fn opencode_idle<'py>(row: &Dict<'py>) -> PyResult<Option<Obj<'py>>> {
    let times = row.object("time")?;
    let idle = number(&times, "idle")?;
    let busy = number(&times, "busy")?;
    Ok((idle.is_truthy()? && (busy.is_none() || idle.ge(busy)?)).then_some(idle))
}

#[pyfunction]
fn opencode_summary<'py>(row: &Dict<'py>) -> PyResult<Dict<'py>> {
    let py = row.py();
    let times = row.object("time")?;
    let tokens = row.object("tokens")?;
    let counts = [
        number(&tokens, "input")?,
        number(&tokens, "output")?,
        number(&tokens, "reasoning")?,
    ];
    let total = if counts.iter().any(|v| v.is_none()) {
        None
    } else {
        Some(counts[0].add(&counts[1])?.add(&counts[2])?)
    };
    let created = number(&times, "created")?;
    let started = if created.is_truthy()? {
        Some(created.div(1000)?)
    } else {
        None
    };
    let ended = opencode_idle(row)?;
    // Пока busy новее idle, outcome относится к предыдущему ответу.
    let outcome = if ended.is_some() || !times.field("busy")?.is_truthy()? {
        row.tag("outcome")?
    } else {
        String::new()
    };
    let status = match outcome.as_str() {
        "succeeded" => "completed",
        "failed" => "failed",
        "interrupted" => "stopped",
        _ => "unknown",
    };
    let title = default_text(&row.field("title")?, "Подзадача")?;
    let result = row!(py,"id"=>row.field("id")?,"title"=>prefix(&title,200)?,"status"=>status,
        "started_at"=>&started,"duration_ms"=>py.None(),"total_tokens"=>total);
    match ended {
        Some(end) if started.is_some() && end.ge(&created)? => {
            result.set_item("ended_at", end.div(1000)?)?;
            result.set_item("duration_ms", end.sub(&created)?)?;
            return Ok(result);
        }
        _ => {}
    }
    let updated = number(&times, "updated")?;
    if number(&times, "busy")?.is_truthy()? && updated.is_truthy()? {
        result.set_item("updated_at", updated.div(1000)?)?;
    }
    Ok(result)
}

pub(super) fn register(module: &Bound<'_, PyModule>) -> PyResult<()> {
    module.add("OPENCODE_SESSION_ID", SESSION_ID)?;
    expose!(
        module,
        opencode_child_meta,
        opencode_child,
        opencode_child_status,
        opencode_adopt,
        opencode_commands,
        opencode_status,
        opencode_idle,
        opencode_summary
    )
}
