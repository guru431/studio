//! Выбор настроек, служебные сессии, отправка ввода и завершение хода.
use super::*;
use crate::values::refused;
use pyo3::types::PyBool;

type Choices<'py> = (Obj<'py>, Obj<'py>, Obj<'py>, Obj<'py>, Obj<'py>);

#[pyfunction]
fn acp_choices<'py>(
    saved: &Dict<'py>,
    model: &Obj<'py>,
    effort: &Obj<'py>,
    access: &Obj<'py>,
    mode: &Obj<'py>,
    directories: &Obj<'py>,
    select_mode: bool,
) -> PyResult<Choices<'py>> {
    let py = saved.py();
    let mode = if select_mode {
        first([mode.clone()], saved.field("agent_mode")?)?
    } else {
        py.None().into_bound(py)
    };
    // Явный пустой список снимает прежнее разрешение на дополнительные каталоги.
    let directories = if directories.is_none() {
        saved.field("additional_directories")?
    } else {
        directories.clone()
    };
    Ok((
        first([model.clone()], saved.field("model")?)?,
        first([effort.clone()], saved.field("effort")?)?,
        first([access.clone()], saved.field("access")?)?,
        mode,
        directories,
    ))
}

#[pyfunction]
fn acp_configure<'py>(
    data: &Dict<'py>,
    target: &Obj<'py>,
    key: &str,
    value: &Obj<'py>,
    message: &str,
) -> PyResult<Option<Dict<'py>>> {
    if value.is_none() {
        return Ok(None);
    }
    let option = acp::acp_options(data, key)?;
    if option.field("currentValue")?.eq(value)? {
        return Ok(None);
    }
    for row in acp::acp_values(&option)?.iter() {
        if row.get_item("value")?.eq(value)? {
            return Ok(Some(
                row!(data.py(),"sessionId"=>target,"configId"=>key,"value"=>value),
            ));
        }
    }
    Err(refused(data.py(), "invalid", message))
}

#[pyfunction]
fn acp_replay<'py>(
    updates: &List<'py>,
    commands: &Obj<'py>,
    current: &Obj<'py>,
    include_usage: bool,
) -> PyResult<(Obj<'py>, Obj<'py>)> {
    let mut commands = commands.clone();
    let mut context = current.clone();
    for row in updates.iter() {
        let update = row.cast::<PyDict>()?;
        match update.tag("sessionUpdate")?.as_str() {
            "usage_update" if include_usage => {
                context = usage::acp_context(update, context.cast::<PyDict>().ok())?
                    .map(Bound::into_any)
                    .unwrap_or_else(|| updates.py().None().into_bound(updates.py()));
            }
            "available_commands_update" => {
                commands = opencode::opencode_commands(update)?.into_any()
            }
            _ => {}
        }
    }
    Ok((commands, context))
}

#[pyfunction]
fn acp_prompt<'py>(target: &Obj<'py>, text: &Obj<'py>, images: &Obj<'py>) -> PyResult<Dict<'py>> {
    let py = text.py();
    let content = PyList::empty(py);
    if text.call_method0("strip")?.is_truthy()? {
        content.append(row!(py,"type"=>"text","text"=>text))?;
    }
    for image in images.try_iter()? {
        let image = image?;
        content.append(row!(py,"type"=>"image","mimeType"=>image.get_item("mime")?,"data"=>image.get_item("data")?))?;
    }
    Ok(row!(py,"sessionId"=>target,"prompt"=>content))
}

#[pyfunction]
fn acp_record_usage<'py>(context: &Obj<'py>, spent: &Dict<'py>) -> PyResult<Dict<'py>> {
    let context = context
        .cast::<PyDict>()
        .ok()
        .filter(|v| !v.is_empty())
        .cloned()
        .unwrap_or_else(|| PyDict::new(spent.py()));
    let usage = context.object("usage")?.copy()?;
    for (key, value) in spent.iter() {
        let count = usage.call_method1("get", (&key, 0))?.add(value)?;
        usage.set_item(key, count)?;
    }
    context.set_item("usage", usage)?;
    Ok(context)
}

#[pyfunction]
fn acp_route<'py>(
    runner: &Obj<'py>,
    turn: &Obj<'py>,
    frame: &Dict<'py>,
    target: &Obj<'py>,
) -> PyResult<bool> {
    let py = frame.py();
    let params = frame.object("params")?;
    let session = params.field("sessionId")?;
    if frame.contains("id")? {
        // Принадлежность проверяется в момент приёма, пока отдельная задача ещё не создана.
        let tool = params.object("toolCall")?;
        let meta = runner.call_method1(
            "_child_of",
            (tool, target, turn.getattr("opencode_children")?),
        )?;
        if meta.is_truthy()? {
            runner.call_method1("_child", (turn, &meta))?;
            frame.set_item("child", meta.get_item("id")?)?;
        }
        let family = !meta.is(PyBool::new(py, false))
            && (session.eq(target)? || turn.getattr("subtasks")?.contains(&session)?);
        frame.set_item("family", family)?;
        return Ok(true);
    }
    let method = frame.field("method")?;
    if method.eq("session/update")? && session.eq(target)? {
        runner.call_method1(
            "_notification",
            (turn, params.get_or("update", PyDict::new(py))?),
        )?;
    } else {
        runner.call_method1("_extension", (turn, method, frame.field("params")?))?;
    }
    Ok(false)
}

#[pyfunction]
fn codex_launch<'py>(
    project: &Obj<'py>,
    model: &Obj<'py>,
    access: &Obj<'py>,
    config: &Obj<'py>,
    ephemeral: bool,
) -> PyResult<Dict<'py>> {
    let params = codex_policy(access, false)?;
    params.set_item("cwd", project.str()?)?;
    if ephemeral {
        params.set_item("ephemeral", true)?;
    }
    if !ephemeral && config.is_truthy()? {
        params.set_item("config", config)?;
    }
    if !model.is_none() && (!ephemeral || model.is_truthy()?) {
        params.set_item("model", model)?;
    }
    Ok(params)
}

#[pyfunction]
fn codex_temporary<'py>(data: &Dict<'py>, target: &Obj<'py>) -> PyResult<Obj<'py>> {
    let py = data.py();
    let thread = data.object("thread")?;
    let id = thread.field("id")?;
    if !id.is_instance_of::<PyString>()
        || id.eq(target)?
        || !thread.field("ephemeral")?.is(PyBool::new(py, true))
    {
        return Err(refused(
            py,
            "unsupported",
            "обновите Codex: недоступно безопасное чтение состояния чата",
        ));
    }
    Ok(id)
}

#[pyfunction]
fn codex_settings<'py>(
    runner: &Obj<'py>,
    data: &Dict<'py>,
    model: &Obj<'py>,
    effort: &Obj<'py>,
    saved_effort: &Obj<'py>,
    access: &Obj<'py>,
) -> PyResult<(Obj<'py>, Dict<'py>)> {
    let py = data.py();
    let actual = first([data.field("model")?], model.clone())?;
    let result = runner.call_method1(
        "_effort",
        (
            &actual,
            effort,
            saved_effort,
            data.field("reasoningEffort")?,
        ),
    )?;
    let policy = codex_value(&data.field("sandbox")?)?
        .map(|s| PyString::new(py, s).into_any())
        .unwrap_or_else(|| access.clone());
    let settings = row!(py,"model"=>actual,"effort"=>result.get_item(1)?,"access"=>policy,"approval"=>data.field("approvalPolicy")?);
    Ok((result.get_item(0)?, settings))
}

#[pyfunction]
fn codex_turn<'py>(
    turn: &Obj<'py>,
    target: &Obj<'py>,
    model: &Obj<'py>,
    effort: &Obj<'py>,
    native: &Obj<'py>,
    content: &List<'py>,
) -> PyResult<Dict<'py>> {
    let params = codex_policy(&turn.getattr("access")?, true)?;
    params.set_item("threadId", target)?;
    params.set_item("input", content)?;
    if !model.is_none() {
        params.set_item("model", model)?;
    }
    let actual = turn.getattr("settings")?.get_item("effort")?;
    if !effort.is_none() || (native.is_truthy()? && actual.is_truthy()? && !native.eq(&actual)?) {
        params.set_item("effort", actual)?;
    }
    Ok(params)
}

#[pyfunction]
fn codex_completion<'py>(
    turn: &Obj<'py>,
    result: &Dict<'py>,
) -> PyResult<(Option<Obj<'py>>, bool)> {
    let py = result.py();
    let failure = match result.tag("status")?.as_str() {
        "completed" => {
            let next = turn.getattr("queued")?.is_truthy()?
                && !turn.getattr("stopped")?.is_truthy()?
                && !turn.getattr("closing")?.is_truthy()?
                && !turn.getattr("queue_expired")?.is_truthy()?;
            return Ok((None, next));
        }
        "interrupted" => {
            turn.setattr("stopped", true)?;
            None
        }
        "failed" => {
            let reason = result.object("error")?.get_or("message", "ошибка хода")?;
            let clipped =
                crate::values::agent_module(py, "events")?.call_method1("clip", (reason, 280))?;
            Some(PyString::new(py, "Codex: ").add(clipped)?)
        }
        _ => Some(PyString::new(py, "Codex: неизвестное состояние завершения хода").into_any()),
    };
    Ok((failure, false))
}

pub(super) fn register(module: &Bound<'_, PyModule>) -> PyResult<()> {
    expose!(
        module,
        acp_choices,
        acp_configure,
        acp_replay,
        acp_prompt,
        acp_record_usage,
        acp_route,
        codex_launch,
        codex_temporary,
        codex_settings,
        codex_turn,
        codex_completion
    )
}
