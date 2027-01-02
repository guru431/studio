//! Из событий JSONL Pi в общий формат ACP. У истории только цепочка до активного листа.
use super::acp::acp_text;
use super::*;
use pyo3::types::PyBytes;

#[pyfunction]
fn pi_model_id<'py>(model: &Obj<'py>) -> PyResult<Option<Obj<'py>>> {
    let Ok(data) = model.cast::<PyDict>() else {
        return Ok(None);
    };
    let provider = data.field("provider")?;
    let id = data.field("id")?;
    if !provider.is_truthy()? || !id.is_truthy()? {
        return Ok(None);
    }
    Ok(Some(provider.str()?.add("/")?.add(id.str()?)?))
}

#[pyfunction]
fn pi_settings<'py>(
    state: &Dict<'py>,
    models: &List<'py>,
    levels: &List<'py>,
) -> PyResult<Dict<'py>> {
    let py = state.py();
    let options = PyList::empty(py);
    for model in models.iter() {
        let Some(id) = pi_model_id(&model)? else {
            continue;
        };
        let model = model.cast::<PyDict>()?;
        let name = first([model.field("name")?], model.field("id")?)?;
        options.append(row!(py,"value"=>id,"name"=>name))?;
    }
    let efforts = PyList::empty(py);
    for level in levels.iter() {
        efforts.append(row!(py,"value"=>&level,"name"=>&level))?;
    }
    let model = row!(py,"id"=>"model","currentValue"=>pi_model_id(&state.field("model")?)?,"options"=>options);
    let effort =
        row!(py,"id"=>"effort","currentValue"=>state.field("thinkingLevel")?,"options"=>efforts);
    Ok(row!(py,"configOptions"=>vec![model,effort]))
}

#[pyfunction]
fn pi_blocks<'py>(content: &Obj<'py>) -> PyResult<List<'py>> {
    let py = content.py();
    if content.is_instance_of::<PyString>() {
        PyList::new(py, [row!(py,"type"=>"text","text"=>content)])
    } else {
        Ok(content
            .cast::<PyList>()
            .cloned()
            .unwrap_or_else(|_| PyList::empty(py)))
    }
}

#[pyfunction]
fn pi_title<'py>(stream: &Obj<'py>) -> PyResult<Obj<'py>> {
    let py = stream.py();
    let loads = py.import("json")?.getattr("loads")?;
    let mut title = PyString::new(py, "").into_any();
    for _ in 0..32 {
        let line = stream
            .call_method1("readline", (64 * 1024,))?
            .cast_into::<PyBytes>()?;
        if !line.as_bytes().ends_with(b"\n") {
            break;
        }
        let row = loads.call1((line,))?.cast_into::<PyDict>()?;
        let message = row.object("message")?;
        if row.field("type")?.eq("message")? && message.field("role")?.eq("user")? {
            let blocks = pi_blocks(&message.field("content")?)?;
            let parts = blocks
                .iter()
                .map(|b| acp_text(&b))
                .collect::<PyResult<Vec<_>>>()?;
            title = prefix(&PyString::new(py, "").call_method1("join", (parts,))?, 200)?;
            break;
        }
    }
    // Последнее явное переименование имеет приоритет над первой строкой.
    stream.call_method1("seek", (0,))?;
    let marker = PyBytes::new(py, b"\"session_info\"");
    for line in stream.try_iter()? {
        let line = line?.cast_into::<PyBytes>()?;
        if !line.as_bytes().ends_with(b"\n") || !line.contains(&marker)? {
            continue;
        }
        let row = loads.call1((line,))?.cast_into::<PyDict>()?;
        let name = row.field("name")?;
        if row.field("type")?.eq("session_info")? && name.is_instance_of::<PyString>() {
            title = prefix(&name, 200)?;
        }
    }
    Ok(title)
}

#[pyfunction]
fn pi_branch<'py>(data: &Dict<'py>) -> PyResult<Vec<Dict<'py>>> {
    let entries = PyDict::new(data.py());
    for entry in data.array("entries")?.iter() {
        entries.set_item(entry.get_item("id")?, entry)?;
    }
    let mut branch = Vec::new();
    let mut current = data.field("leafId")?;
    while let Some(row) = entries.get_item(&current)? {
        entries.del_item(&current)?;
        let entry = row.cast_into::<PyDict>()?;
        current = entry.field("parentId")?;
        branch.push(entry);
    }
    branch.reverse();
    Ok(branch)
}

fn tool_result<'py>(source: &Dict<'py>, content: &Obj<'py>) -> PyResult<Dict<'py>> {
    let py = source.py();
    let status = if source.field("isError")?.is_truthy()? {
        "failed"
    } else {
        "completed"
    };
    let blocks = PyList::empty(py);
    for block in pi_blocks(content)?.iter() {
        blocks.append(row!(py,"type"=>"content","content"=>block))?;
    }
    Ok(
        row!(py,"sessionUpdate"=>"tool_call_update","toolCallId"=>source.field("toolCallId")?,
        "status"=>status,"content"=>blocks),
    )
}

fn text<'py>(kind: &str, value: Obj<'py>) -> PyResult<Dict<'py>> {
    let py = value.py();
    Ok(row!(py,"sessionUpdate"=>kind,"content"=>row!(py,"type"=>"text","text"=>value)))
}

#[pyfunction]
fn pi_updates<'py>(entry: &Dict<'py>) -> PyResult<Vec<Dict<'py>>> {
    let py = entry.py();
    let message = entry.object("message")?;
    let role = message.tag("role")?;
    let content = message.field("content")?;
    if role == "toolResult" {
        return Ok(vec![tool_result(&message, &content)?]);
    }
    let mut updates = vec![];
    if !matches!(role.as_str(), "user" | "assistant") {
        return Ok(updates);
    }
    for block in pi_blocks(&content)?.iter() {
        let block = block.cast::<PyDict>()?;
        updates.push(match (role.as_str(),block.tag("type")?.as_str()) {
            ("user","text"|"image")=>{
                let id=PyString::new(py,"msg_").add(entry.field("id")?.str()?)?;
                row!(py,"sessionUpdate"=>"user_message_chunk","messageId"=>id,"content"=>block)
            },
            ("assistant","text")=>row!(py,"sessionUpdate"=>"agent_message_chunk","content"=>block),
            ("assistant","thinking")=>text("agent_thought_chunk",block.get_or("thinking","")?)?,
            ("assistant","toolCall")=>row!(py,"sessionUpdate"=>"tool_call","toolCallId"=>block.field("id")?,
                "title"=>block.get_or("name","Tool")?,"rawInput"=>block.get_or("arguments",PyDict::new(py))?),
            _=>continue
        });
    }
    Ok(updates)
}

#[pyfunction]
fn pi_prompt<'py>(prompt: &List<'py>) -> PyResult<Dict<'py>> {
    let py = prompt.py();
    let (texts, images) = (PyList::empty(py), PyList::empty(py));
    for block in prompt.iter() {
        match block.cast::<PyDict>()?.tag("type")?.as_str() {
            "text" => texts.append(acp_text(&block)?)?,
            "image" => images.append(block)?,
            _ => {}
        }
    }
    Ok(row!(py,"message"=>PyString::new(py,"\n").call_method1("join",(texts,))?,"images"=>images))
}

#[pyfunction]
fn pi_usage<'py>(stats: &Dict<'py>) -> PyResult<Dict<'py>> {
    let py = stats.py();
    let current = stats.object("contextUsage")?;
    let cost = row!(py,"amount"=>stats.field("cost")?,"currency"=>"USD");
    Ok(
        row!(py,"sessionUpdate"=>"usage_update","used"=>current.field("tokens")?,
        "size"=>current.field("contextWindow")?,"cost"=>cost),
    )
}

#[pyfunction]
fn pi_dialog<'py>(frame: &Dict<'py>, target: &Obj<'py>) -> PyResult<Dict<'py>> {
    let py = frame.py();
    let method = frame.tag("method")?;
    let title = prefix(
        &default_text(&frame.field("title")?, "Pi Coding Agent")?,
        200,
    )?;
    let (rpc, params) = if method == "confirm" {
        let input = row!(py,"message"=>frame.get_or("message","")?);
        let tool = row!(py,"title"=>title,"rawInput"=>input);
        let options = vec![
            row!(py,"kind"=>"allow_once","optionId"=>"yes"),
            row!(py,"kind"=>"reject_once","optionId"=>"no"),
        ];
        (
            "session/request_permission",
            row!(py,"sessionId"=>target,"toolCall"=>tool,"options"=>options),
        )
    } else {
        let schema = row!(py,"type"=>"string","title"=>title);
        if method == "select" {
            let choices = frame
                .array("options")?
                .iter()
                .take(40)
                .filter(|v| v.is_instance_of::<PyString>())
                .collect::<Vec<_>>();
            schema.set_item("enum", choices)?;
        } else if method == "editor" {
            schema.set_item("x-studio-editor", true)?;
            schema.set_item(
                "default",
                prefix(&default_text(&frame.field("prefill")?, "")?, 2000)?,
            )?;
        }
        let requested = row!(py,"properties"=>row!(py,"value"=>schema));
        (
            "elicitation/create",
            row!(py,"sessionId"=>target,"mode"=>"form","requestedSchema"=>requested),
        )
    };
    Ok(row!(py,"id"=>frame.field("id")?,"method"=>rpc,"params"=>params))
}

#[pyfunction]
fn pi_response<'py>(frame: &Dict<'py>, method: &str) -> PyResult<Dict<'py>> {
    let py = frame.py();
    let result = frame.object("result")?;
    let response = row!(py,"type"=>"extension_ui_response","id"=>frame.as_any().get_item("id")?);
    let outcome = result.object("outcome")?;
    if method == "confirm" && outcome.field("outcome")?.eq("selected")? {
        response.set_item("confirmed", outcome.field("optionId")?.eq("yes")?)?;
    } else if result.field("action")?.eq("accept")? {
        response.set_item("value", result.object("content")?.get_or("value", "")?)?;
    } else {
        response.set_item("cancelled", true)?;
    }
    Ok(response)
}

type Event<'py> = (Obj<'py>, Option<Dict<'py>>, Option<&'static str>);

#[pyfunction]
fn pi_event<'py>(
    frame: &Dict<'py>,
    spent: &Dict<'py>,
    stop_reason: &Obj<'py>,
) -> PyResult<Event<'py>> {
    let py = frame.py();
    let mut stop = stop_reason.clone();
    let mut done = None;
    let kind = frame.tag("type")?;
    let update = match kind.as_str() {
        "message_update" => {
            let event = frame.object("assistantMessageEvent")?;
            match event.tag("type")?.as_str() {
                "text_delta" => Some(text("agent_message_chunk", event.get_or("delta", "")?)?),
                "thinking_delta" => Some(text("agent_thought_chunk", event.get_or("delta", "")?)?),
                _ => None,
            }
        }
        "tool_execution_start" => Some(
            row!(py,"sessionUpdate"=>"tool_call","toolCallId"=>frame.field("toolCallId")?,
            "title"=>frame.get_or("toolName","Tool")?,"rawInput"=>frame.get_or("args",PyDict::new(py))?),
        ),
        "tool_execution_end" => {
            let row = tool_result(frame, &frame.object("result")?.field("content")?)?;
            row.set_item("title", frame.get_or("toolName", "Tool")?)?;
            Some(row)
        }
        "message_end" => {
            let message = frame.object("message")?;
            if message.field("role")?.eq("assistant")? {
                stop = message.field("stopReason")?;
                let raw = message.object("usage")?;
                for (key, source) in [
                    ("inputTokens", "input"),
                    ("outputTokens", "output"),
                    ("cachedInputTokens", "cacheRead"),
                    ("cache_creation_input_tokens", "cacheWrite"),
                    ("totalTokens", "totalTokens"),
                ] {
                    let value = raw.field(source)?;
                    if value.is_exact_instance_of::<PyInt>() && value.ge(0)? {
                        spent.set_item(key, spent.get_or(key, 0)?.add(value)?)?;
                    }
                }
            }
            None
        }
        // После ошибки возможна повторная попытка до agent_settled.
        "agent_settled" | "agent_end"
            if kind == "agent_settled" || !frame.contains("willRetry")? =>
        {
            done = Some(
                if frame.field("aborted")?.is_truthy()? || stop.eq("aborted")? {
                    "cancelled"
                } else if stop.eq("error")? {
                    "error"
                } else {
                    "end_turn"
                },
            );
            None
        }
        _ => None,
    };
    Ok((stop, update, done))
}

pub(super) fn register(module: &Bound<'_, PyModule>) -> PyResult<()> {
    expose!(
        module,
        pi_model_id,
        pi_settings,
        pi_blocks,
        pi_title,
        pi_branch,
        pi_updates,
        pi_prompt,
        pi_usage,
        pi_dialog,
        pi_response,
        pi_event
    )
}
