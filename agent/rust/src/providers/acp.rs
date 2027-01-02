//! Общий профиль ACP, шаги инструментов и сообщения истории.
use super::*;

#[pyfunction]
pub(super) fn acp_options<'py>(data: &Dict<'py>, key: &str) -> PyResult<Dict<'py>> {
    for row in data.array("configOptions")?.iter() {
        let row = row.cast_into::<PyDict>()?;
        if row.field("id")?.eq(key)? {
            return Ok(row);
        }
    }
    Ok(PyDict::new(data.py()))
}

#[pyfunction]
pub(super) fn acp_values<'py>(option: &Dict<'py>) -> PyResult<List<'py>> {
    // Группы и плоские списки встречаются рядом. Стек сохраняет исходный порядок.
    let out = PyList::empty(option.py());
    let mut pending = vec![option.array("options")?.iter()];
    while let Some(group) = pending.last_mut() {
        let Some(row) = group.next() else {
            pending.pop();
            continue;
        };
        let row = row.cast_into::<PyDict>()?;
        if row.contains("options")? {
            if pending.len() >= 1000 {
                return Err(pyo3::exceptions::PyRecursionError::new_err("ACP"));
            }
            pending.push(row.array("options")?.iter());
        } else if row.field("value")?.is_instance_of::<PyString>() {
            out.append(row)?;
        }
    }
    Ok(out)
}

#[pyfunction(signature=(data,access=None,*,effort_key="effort"))]
fn acp_settings<'py>(
    data: &Dict<'py>,
    access: Option<&Obj<'py>>,
    effort_key: &str,
) -> PyResult<Dict<'py>> {
    let py = data.py();
    let access = first(access.cloned(), PyString::new(py, "default").into_any())?;
    let result = row!(py,"model"=>acp_options(data,"model")?.field("currentValue")?,
        "effort"=>acp_options(data,effort_key)?.field("currentValue")?,"access"=>access);
    let mode = acp_options(data, "mode")?;
    if !mode.is_empty() {
        let current = mode.field("currentValue")?;
        if current.is_truthy()? {
            result.set_item("agent_mode", current)?;
        }
        let modes = PyList::empty(py);
        for row in acp_values(&mode)?.iter().take(100) {
            let row = row.cast::<PyDict>()?;
            let value = row.field("value")?;
            let label = first([row.field("name")?], value.clone())?.str()?;
            modes.append(row!(py,"id"=>value,"label"=>prefix(&label,100)?))?;
        }
        result.set_item("modes", modes)?;
    }
    Ok(result)
}

#[pyfunction]
pub(super) fn acp_text<'py>(content: &Obj<'py>) -> PyResult<Obj<'py>> {
    if let Ok(block) = content.cast::<PyDict>() {
        match block.tag("type")?.as_str() {
            "image" => return Ok(PyString::new(content.py(), "[изображение]").into_any()),
            "text" => return block.get_or("text", ""),
            _ => {}
        }
    }
    Ok(PyString::new(content.py(), "").into_any())
}

fn message_id(value: &Obj<'_>, max: usize) -> bool {
    let Ok(id) = value.extract::<String>() else {
        return false;
    };
    id.strip_prefix("msg_").is_some_and(|s| {
        !s.is_empty()
            && s.len() <= max
            && s.bytes()
                .all(|c| c.is_ascii_alphanumeric() || matches!(c, b'-' | b'_'))
    })
}

#[pyfunction]
pub(super) fn acp_chunk<'py>(
    update: &Dict<'py>,
    parts: Option<&List<'py>>,
) -> PyResult<(Obj<'py>, Option<Obj<'py>>)> {
    let mut text = acp_text(&update.field("content")?)?;
    let block = update.field("messageId")?;
    if !message_id(&block, 196) {
        return Ok((text, None));
    }
    if let Some(parts) = parts.filter(|p| !p.is_empty()) {
        // Ответ после фоновой задачи начинается без новой пользовательской реплики.
        let previous = parts
            .get_item(parts.len() - 1)?
            .cast_into::<PyDict>()?
            .field("block")?;
        if text.is_truthy()? && previous.is_truthy()? && !previous.eq(&block)? {
            text = PyString::new(update.py(), "\n\n").add(text)?;
        }
    }
    Ok((text, Some(block)))
}

fn step<'py>(
    update: &Dict<'py>,
    previous: Option<&Dict<'py>>,
    support: &Messages<'py>,
) -> PyResult<Dict<'py>> {
    let py = update.py();
    let step = match previous.filter(|row| !row.is_empty()) {
        Some(row) => row.copy()?,
        None => {
            row!(py,"id"=>update.as_any().get_item("toolCallId")?,"tool"=>"Tool","input"=>PyDict::new(py),"text"=>"","error"=>false)
        }
    };
    if let Some(title) = update.get_item("title")? {
        step.set_item("tool", title)?;
    }
    if let Some(data) = update.get_item("rawInput")? {
        step.set_item("input", support.clip(&data)?)?;
    }
    if let Some(content) = update.get_item("content")? {
        let changes = support.diffs.call_method1("acp", (&content,))?;
        if changes.is_truthy()? {
            step.set_item("changes", changes)?;
        }
        let chunks = PyList::empty(py);
        for item in content.try_iter()? {
            let item = item?.cast_into::<PyDict>()?;
            match item.tag("type")?.as_str() {
                "content" => chunks.append(acp_text(&item.field("content")?)?)?,
                "diff" => chunks.append(default_text(&item.field("newText")?, "")?)?,
                _ => {}
            }
        }
        let text = PyString::new(py, "\n").call_method1("join", (chunks,))?;
        step.set_item("text", support.clip(&text)?)?;
    } else if let Some(output) = update.get_item("rawOutput")? {
        let text = if output.is_instance_of::<PyString>() {
            output
        } else {
            json_text(&output)?
        };
        step.set_item("text", support.clip(&text)?)?;
    }
    if let Some(status) = update.get_item("status")? {
        step.set_item("error", status.eq("failed")?)?;
    }
    Ok(support
        .events
        .call_method1("bound", (step,))?
        .cast_into::<PyDict>()?)
}

#[pyfunction(signature=(update,previous=None))]
pub(super) fn acp_step<'py>(
    update: &Dict<'py>,
    previous: Option<&Dict<'py>>,
) -> PyResult<Dict<'py>> {
    step(update, previous, &Messages::new(update.py())?)
}

fn append_user<'py>(
    message: &Dict<'py>,
    content: &Obj<'py>,
    support: &Messages<'py>,
    image_blocks: Option<&Dict<'py>>,
) -> PyResult<()> {
    let py = message.py();
    if content.is_instance_of::<PyDict>() && content.cast::<PyDict>()?.field("type")?.eq("image")? {
        let images = message
            .call_method1("setdefault", ("images", PyList::empty(py)))?
            .cast_into::<PyList>()?;
        if images.len() < support.images.getattr("COUNT")?.extract::<usize>()? {
            images.append(support.images.call_method1("reference", (images.len(),))?)?;
            if let Some(blocks) = image_blocks {
                let list =
                    blocks.call_method1("setdefault", (message.field("id")?, PyList::empty(py)))?;
                list.call_method1("append", (content,))?;
            }
        }
    } else {
        message.set_item("text", message.field("text")?.add(acp_text(content)?)?)?;
    }
    Ok(())
}

#[pyfunction(signature=(updates,*,image_blocks=None))]
fn acp_history<'py>(updates: &Obj<'py>, image_blocks: Option<&Dict<'py>>) -> PyResult<List<'py>> {
    let py = updates.py();
    let support = Messages::new(py)?;
    let out = PyList::empty(py);
    let mut user_id = py.None().into_bound(py);
    let mut current: Option<Dict<'py>> = None;
    let mut steps = PyDict::new(py);
    for update in updates.try_iter()? {
        let update = update?.cast_into::<PyDict>()?;
        let kind = update.tag("sessionUpdate")?;
        let role = match kind.as_str() {
            "user_message_chunk" => "user",
            "agent_message_chunk" | "agent_thought_chunk" | "tool_call" | "tool_call_update" => {
                "assistant"
            }
            _ => continue,
        };
        let mid = update.field("messageId")?;
        let new_message = match &current {
            None => true,
            Some(message) => {
                !message.field("role")?.eq(role)? || (role == "user" && !mid.eq(&user_id)?)
            }
        };
        if new_message {
            let id = if role == "user" && message_id(&mid, 200) {
                mid.clone()
            } else {
                PyString::new(py, &out.len().to_string()).into_any()
            };
            let message = row!(py,"id"=>id,"role"=>role,"text"=>"","steps"=>PyList::empty(py),"time"=>py.None());
            out.append(&message)?;
            steps = PyDict::new(py);
            current = Some(message);
        }
        let message = current.as_ref().expect("сообщение создано");
        match kind.as_str() {
            "user_message_chunk" => {
                user_id = mid;
                append_user(message, &update.field("content")?, &support, image_blocks)?;
            }
            "agent_message_chunk" => {
                let parts = message.array("timeline")?;
                let (text, block) = acp_chunk(&update, Some(&parts))?;
                support.timeline.call_method(
                    "append_text",
                    (message, text),
                    Some(&row!(py,"block"=>block)),
                )?;
            }
            "agent_thought_chunk" => {
                let thought = match steps.get_item("thought")? {
                    Some(old) => old.cast_into::<PyDict>()?,
                    None => {
                        let row = row!(py,"id"=>"thought","tool"=>"Рассуждения","input"=>PyDict::new(py),"text"=>"","error"=>false);
                        support
                            .timeline
                            .call_method1("append_step", (message, &row))?;
                        steps.set_item("thought", &row)?;
                        row
                    }
                };
                let text = thought
                    .field("text")?
                    .add(acp_text(&update.field("content")?)?)?;
                thought.set_item("text", support.clip(&text)?)?;
            }
            _ => {
                let id = update.field("toolCallId")?;
                if !id.is_instance_of::<PyString>() {
                    continue;
                }
                let old = steps
                    .get_item(&id)?
                    .map(|v| v.cast_into::<PyDict>())
                    .transpose()?;
                let next = step(&update, old.as_ref(), &support)?;
                if let Some(old) = old {
                    old.update(next.as_mapping())?;
                } else {
                    support
                        .timeline
                        .call_method1("append_step", (message, &next))?;
                    steps.set_item(id, next)?;
                }
            }
        }
    }
    support.compact(&out)?;
    Ok(out)
}

pub(super) fn register(module: &Bound<'_, PyModule>) -> PyResult<()> {
    expose!(
        module,
        acp_options,
        acp_values,
        acp_settings,
        acp_text,
        acp_chunk,
        acp_step,
        acp_history
    )
}
