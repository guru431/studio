//! Один разбор элементов app-server для живого потока и загруженной истории.
use super::progress::{AGENTS_MAX, codex_children};
use super::*;
use pyo3::types::PyBool;

#[pyfunction]
fn codex_search<'py>(item: &Dict<'py>) -> PyResult<(Dict<'py>, Obj<'py>)> {
    let py = item.py();
    let action = item.object("action")?;
    let data = PyDict::new(py);
    let query = item.field("query")?;
    let query = if query.is_instance_of::<PyString>() && query.is_truthy()? {
        query
    } else {
        action.field("query")?
    };
    for (key, value) in [
        ("query", query),
        ("url", action.field("url")?),
        ("pattern", action.field("pattern")?),
        ("action", action.field("type")?),
    ] {
        if value.is_instance_of::<PyString>() && value.is_truthy()? {
            data.set_item(key, value)?;
        }
    }
    if let Ok(queries) = action.field("queries")?.cast_into::<PyList>() {
        let valid = queries
            .iter()
            .take(20)
            .filter(|v| v.is_instance_of::<PyString>())
            .collect::<Vec<_>>();
        data.set_item("queries", valid)?;
    }
    if data.is_empty() {
        data.set_item("query", "")?;
    }
    let rows = PyList::empty(py);
    let clip = crate::values::agent_module(py, "events")?.getattr("clip")?;
    for result in item.array("results")?.iter().take(20) {
        let Ok(result) = result.cast::<PyDict>() else {
            continue;
        };
        let lines = PyList::empty(py);
        for (key, size) in [("title", 300), ("url", 2048), ("snippet", 500)] {
            let value = result.field(key)?;
            if value.is_instance_of::<PyString>() && value.is_truthy()? {
                lines.append(clip.call1((value, size))?)?;
            }
        }
        if !lines.is_empty() {
            rows.append(PyString::new(py, "\n").call_method1("join", (lines,))?)?;
        }
    }
    Ok((
        data,
        PyString::new(py, "\n\n").call_method1("join", (rows,))?,
    ))
}

fn step<'py>(item: &Dict<'py>, support: &Messages<'py>) -> PyResult<Option<Dict<'py>>> {
    let py = item.py();
    let kind = item.tag("type")?;
    let string = |s: &str| PyString::new(py, s).into_any();
    let (tool, input, text) = match kind.as_str() {
        "commandExecution" => {
            let input = row!(py,"command"=>item.field("command")?,"cwd"=>item.field("cwd")?);
            let output = item.field("aggregatedOutput")?;
            (
                string("Shell"),
                input.into_any(),
                if output.is_instance_of::<PyString>() {
                    output
                } else {
                    string("")
                },
            )
        }
        "fileChange" => {
            let input = row!(py,"changes"=>item.get_or("changes",PyList::empty(py))?);
            (string("Edit"), input.into_any(), string(""))
        }
        "mcpToolCall" | "dynamicToolCall" => {
            let output = first(
                [
                    item.field("result")?,
                    item.field("contentItems")?,
                    item.field("error")?,
                ],
                string(""),
            )?;
            (
                item.get_or("tool", &kind)?,
                item.get_or("arguments", PyDict::new(py))?,
                json_text(&output)?,
            )
        }
        "webSearch" => {
            let (input, output) = codex_search(item)?;
            (string("WebSearch"), input.into_any(), output)
        }
        "collabAgentToolCall" => {
            let input = row!(py,"prompt"=>item.get_or("prompt","")?);
            (item.get_or("tool", "Agent")?, input.into_any(), string(""))
        }
        _ => return Ok(None),
    };
    let status = item.tag("status")?;
    let exit = item.field("exitCode")?;
    let mut failed = matches!(status.as_str(), "failed" | "declined");
    if kind == "commandExecution" {
        failed |= !exit.is_none() && !exit.eq(0)?;
    }
    if kind == "dynamicToolCall" {
        failed |= item.field("success")?.is(PyBool::new(py, false));
    }
    if kind == "mcpToolCall" {
        failed |= !item.field("error")?.is_none();
    }
    let step = row!(py,"id"=>item.as_any().get_item("id")?,"tool"=>tool,"input"=>support.clip(&input)?,
        "text"=>support.clip(&text)?,"error"=>failed);
    match status.as_str() {
        _ if failed => step.set_item("status", "failed")?,
        "inProgress" => step.set_item("status", "running")?,
        "completed" => step.set_item("status", "completed")?,
        _ => {}
    }
    for (key, value) in [
        ("duration_ms", item.field("durationMs")?),
        ("exit_code", exit),
    ] {
        if value.is_exact_instance_of::<PyInt>() {
            step.set_item(key, value)?;
        }
    }
    if kind == "commandExecution" {
        if text.len()?
            > crate::values::agent_module(py, "limits")?
                .getattr("CLIP")?
                .extract::<usize>()?
        {
            step.set_item("output_truncated", true)?;
        }
        let pid = item.field("processId")?;
        if pid.is_instance_of::<PyString>() {
            step.set_item("process_id", prefix(&pid, 200)?)?;
        }
    } else if kind == "collabAgentToolCall" {
        let children = codex_children(PyList::new(py, [item])?.as_any(), None, Some(AGENTS_MAX))?;
        step.set_item("agents", children)?;
    } else if kind == "fileChange" && status == "completed" {
        let changes = support
            .diffs
            .call_method1("codex", (item.field("changes")?,))?;
        if changes.is_truthy()? {
            step.set_item("changes", changes)?;
        }
    }
    Ok(Some(
        support
            .events
            .call_method1("bound", (step,))?
            .cast_into::<PyDict>()?,
    ))
}

#[pyfunction]
pub(super) fn codex_step<'py>(item: &Dict<'py>) -> PyResult<Option<Dict<'py>>> {
    step(item, &Messages::new(item.py())?)
}

#[pyfunction]
pub(super) fn codex_spawned<'py>(thread: &Dict<'py>) -> PyResult<(Obj<'py>, Option<Obj<'py>>)> {
    let sub = thread.object("source")?.object("subAgent")?;
    let spawn = first([sub.field("thread_spawn")?], sub.field("threadSpawn")?)?
        .cast_into::<PyDict>()
        .unwrap_or_else(|_| PyDict::new(thread.py()));
    let parent = first(
        [
            thread.field("parentThreadId")?,
            spawn.field("parent_thread_id")?,
        ],
        spawn.field("parentThreadId")?,
    )?;
    for value in [
        thread.field("agentNickname")?,
        spawn.field("agent_nickname")?,
        thread.field("agentRole")?,
        spawn.field("agent_role")?,
        spawn.field("agent_path")?,
    ] {
        if value.is_instance_of::<PyString>() {
            let name = value.call_method0("strip")?;
            if name.is_truthy()? {
                return Ok((parent, Some(prefix(&name, 200)?)));
            }
        }
    }
    Ok((parent, None))
}

fn seconds(value: Obj<'_>, scale: u64) -> Option<f64> {
    if !value.is_exact_instance_of::<PyInt>() {
        return None;
    }
    let stamp = value.extract::<u64>().ok()?;
    (stamp > 0 && stamp <= 8_640_000_000_000 * scale).then_some(stamp as f64 / scale as f64)
}

fn user_message<'py>(
    item: &Dict<'py>,
    support: &Messages<'py>,
    first: bool,
    started: Option<f64>,
) -> PyResult<Dict<'py>> {
    let py = item.py();
    let time = seconds(item.field("startedAtMs")?, 1000)
        .or(seconds(item.field("completedAtMs")?, 1000))
        .or(if first { started } else { None });
    let content = item.array("content")?;
    let chunks = PyList::empty(py);
    for block in content.iter() {
        let Ok(block) = block.cast::<PyDict>() else {
            continue;
        };
        if block.field("type")?.eq("text")? {
            chunks.append(block.get_or("text", "")?)?;
        }
    }
    let text = PyString::new(py, "\n").call_method1("join", (chunks,))?;
    let images = support.images.call_method1("references", (content,))?;
    let message = row!(py,"id"=>item.as_any().get_item("id")?,"role"=>"user","text"=>text,"steps"=>PyList::empty(py),"time"=>time);
    if images.is_truthy()? {
        message.set_item("images", images)?;
    }
    if !first {
        message.set_item("forkable", false)?;
    }
    Ok(message)
}

#[pyfunction]
pub(super) fn codex_history<'py>(turns: &Obj<'py>) -> PyResult<List<'py>> {
    let py = turns.py();
    let support = Messages::new(py)?;
    let out = PyList::empty(py);
    for turn in turns.try_iter()? {
        let turn = turn?.cast_into::<PyDict>()?;
        let started = seconds(turn.field("startedAt")?, 1);
        let completed = seconds(turn.field("completedAt")?, 1);
        let items = turn.array("items")?;
        let mut answer: Option<Dict<'py>> = None;
        let mut latest: f64 = 0.;
        for (index, item) in items.iter().enumerate() {
            let item = item.cast::<PyDict>()?;
            let kind = item.tag("type")?;
            if kind == "userMessage" {
                out.append(user_message(item, &support, index == 0, started)?)?;
                answer = None;
                latest = 0.;
                continue;
            }
            let tool = step(item, &support)?;
            let text = item.field("text")?;
            let visible = kind == "agentMessage" && text.is_truthy()?;
            if tool.is_none() && !visible {
                continue;
            }
            let message = if let Some(row) = &answer {
                row.clone()
            } else {
                let row = row!(py,"id"=>item.as_any().get_item("id")?,"role"=>"assistant","text"=>"","steps"=>PyList::empty(py),"time"=>py.None());
                out.append(&row)?;
                answer = Some(row.clone());
                row
            };
            if let Some(stamp) = seconds(item.field("completedAtMs")?, 1000) {
                latest = latest.max(stamp);
                message.set_item("time", latest)?;
            }
            if let Some(tool) = tool {
                support
                    .timeline
                    .call_method1("append_step", (&message, tool))?;
            }
            if visible {
                let text = if message.field("text")?.is_truthy()? {
                    PyString::new(py, "\n\n").add(text)?
                } else {
                    text
                };
                let kw = row!(py,"block"=>item.field("id")?,"phase"=>item.field("phase")?);
                support
                    .timeline
                    .call_method("append_text", (message, text), Some(&kw))?;
            }
        }
        if let Some(message) = answer {
            if let Some(time) = completed {
                message.set_item("time", time)?;
            }
            let agents = codex_children(&items, None, Some(AGENTS_MAX))?;
            if !agents.is_empty() {
                message.set_item("progress", row!(py,"agents"=>agents))?;
            }
        }
    }
    support.compact(&out)?;
    Ok(out)
}

// Для отката годится только последний завершённый ход с единственным первым запросом.
#[pyfunction]
pub(super) fn codex_editable_prompt<'py>(
    thread: &Dict<'py>,
) -> PyResult<Option<(Obj<'py>, Obj<'py>)>> {
    let turns = thread.array("turns")?;
    let mode = thread.field("historyMode")?;
    if turns.is_empty() || !(mode.is_none() || mode.eq("paginated")?) {
        return Ok(None);
    }
    let turn = turns.get_item(turns.len() - 1)?.cast_into::<PyDict>()?;
    let tid = turn.field("id")?;
    if !tid.is_truthy()?
        || !matches!(
            turn.tag("status")?.as_str(),
            "completed" | "failed" | "interrupted"
        )
    {
        return Ok(None);
    }
    let mut result = None;
    for (index, item) in turn.array("items")?.iter().enumerate() {
        let item = item.cast::<PyDict>()?;
        if item.field("type")?.eq("userMessage")? {
            let id = item.field("id")?;
            if index != 0 || !id.is_truthy()? {
                return Ok(None);
            }
            result = Some((tid.clone(), id));
        }
    }
    Ok(result)
}

#[pyfunction(signature=(text,images,*,queued=false))]
fn codex_input<'py>(text: &Obj<'py>, images: &Obj<'py>, queued: bool) -> PyResult<List<'py>> {
    let py = text.py();
    let result = PyList::empty(py);
    let template = PyString::new(py, "data:{};base64,{}");
    for image in images.try_iter()? {
        let image = image?;
        let url =
            template.call_method1("format", (image.get_item("mime")?, image.get_item("data")?))?;
        result.append(row!(py,"type"=>"image","url"=>url))?;
    }
    if text.call_method0("strip")?.is_truthy()? {
        let block = row!(py,"type"=>"text","text"=>text);
        if queued {
            result.insert(0, block)?;
        } else {
            result.append(block)?;
        }
    }
    Ok(result)
}

pub(super) fn register(module: &Bound<'_, PyModule>) -> PyResult<()> {
    expose!(
        module,
        codex_search,
        codex_input,
        codex_step,
        codex_spawned,
        codex_history,
        codex_editable_prompt
    )
}
