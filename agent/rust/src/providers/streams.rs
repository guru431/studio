//! Потоки Codex и ACP. Эмиссия, работа с Future и таймер вывода принадлежат циклу моста.
use super::progress::{AGENTS_MAX, codex_children};
use super::*;
use pyo3::types::PyBool;

struct Live<'a, 'py> {
    runner: &'a Obj<'py>,
    turn: &'a Obj<'py>,
}

fn find_step<'py>(steps: &List<'py>, id: &Obj<'py>) -> PyResult<Option<Dict<'py>>> {
    for step in steps.iter() {
        let step = step.cast_into::<PyDict>()?;
        if step.field("id")?.eq(id)? {
            return Ok(Some(step));
        }
    }
    Ok(None)
}

impl<'py> Live<'_, 'py> {
    fn send(&self, kind: &str, data: &Dict<'py>) -> PyResult<()> {
        let event = row!(self.turn.py(),"k"=>kind);
        event.update(data.as_mapping())?;
        self.runner.call_method1("_send", (self.turn, event))?;
        Ok(())
    }

    fn activity(&self, state: &str) -> PyResult<()> {
        self.runner.call_method1("_activity", (self.turn, state))?;
        Ok(())
    }

    fn add_text(&self, event: &Dict<'py>) -> PyResult<()> {
        let feed = self.turn.getattr("feed")?;
        feed.setattr("text", feed.getattr("text")?.add(event.field("text")?)?)?;
        self.send("text", event)
    }

    fn steps(&self) -> PyResult<List<'py>> {
        Ok(self
            .turn
            .getattr("feed")?
            .getattr("steps")?
            .cast_into::<PyList>()?)
    }

    fn publish_step(
        &self,
        step: &Dict<'py>,
        previous: Option<&Dict<'py>>,
        completed: bool,
        codex: bool,
    ) -> PyResult<()> {
        let py = self.turn.py();
        if let Some(old) = previous {
            old.update(step.as_mapping())?;
        } else {
            self.steps()?.append(step)?;
            let info = step.copy()?;
            info.del_item("text")?;
            info.del_item("error")?;
            self.send("step", &info)?;
        }
        if !completed {
            self.runner
                .call_method1("_activity", (self.turn, "tool", step.field("tool")?))?;
            return Ok(());
        }
        if codex {
            if let Some(old) = previous {
                old.call_method1("pop", ("progress_message", py.None()))?;
            }
            // Итог несёт весь вывод, снимаем отложенную отправку этой команды.
            self.runner
                .call_method1("_output_done", (self.turn, step.field("id")?))?;
            self.send("result", step)?;
        } else {
            let result = row!(py,"id"=>step.field("id")?,"text"=>step.field("text")?,"error"=>step.field("error")?);
            let changes = step.field("changes")?;
            if changes.is_truthy()? && !step.field("error")?.is_truthy()? {
                result.set_item("changes", changes)?;
            }
            self.send("result", &result)?;
        }
        self.activity("thinking")
    }

    fn codex_usage(&self, params: &Dict<'py>) -> PyResult<()> {
        let py = params.py();
        let data = params.object("tokenUsage")?;
        let total = usage::token_usage(&data.field("total")?)?;
        let client = self.turn.getattr("client")?;
        if !client.is_none() {
            let active = client.getattr("turn")?;
            if active.is_truthy()? && params.field("turnId")?.eq(active)? {
                let counted = client.getattr("accounted_tokens")?.cast_into::<PyDict>()?;
                let delta = usage::codex_increment(&data, total.as_ref(), &counted)?;
                self.runner
                    .call_method1("_add_turn_tokens", (self.turn, delta))?;
            }
        }
        let current = usage::provider_context(
            &data.object("last")?.field("totalTokens")?,
            &data.field("modelContextWindow")?,
            total.as_ref().map(Bound::as_any),
        )?;
        let previous = self
            .turn
            .getattr("context")?
            .cast_into::<PyDict>()
            .unwrap_or_else(|_| PyDict::new(py))
            .copy()?;
        let result = if let Some(current) = current {
            let cache = previous.call_method1("pop", ("cache", py.None()))?;
            if !current.eq(previous)? {
                let model = crate::values::get(&self.turn.getattr("settings")?, "model")?;
                current.set_item(
                    "cache",
                    row!(py,"updated_at"=>self.runner.call_method0("now")?,"model"=>model),
                )?;
            } else if cache.is_truthy()? {
                current.set_item("cache", cache)?;
            }
            current
        } else if let Some(total) = total {
            previous.set_item("usage", total)?;
            previous
        } else {
            return Ok(());
        };
        self.turn.setattr("context", &result)?;
        self.send("context", &result)
    }

    fn codex_output(&self, method: &str, params: &Dict<'py>) -> PyResult<()> {
        let Some(step) = find_step(&self.steps()?, &params.field("itemId")?)? else {
            return Ok(());
        };
        let py = params.py();
        let delta = params.field("delta")?;
        if method.ends_with("outputDelta") && delta.is_instance_of::<PyString>() {
            let text = step.field("text")?.add(delta)?;
            let limit = crate::values::agent_module(py, "limits")?
                .getattr("CLIP")?
                .extract::<usize>()?;
            let truncated = text.len()? > limit || step.field("output_truncated")?.is_truthy()?;
            let start = text.len()?.saturating_sub(limit);
            step.set_item(
                "text",
                text.get_item(PySlice::new(py, start as isize, isize::MAX, 1))?,
            )?;
            step.set_item("output_truncated", truncated)?;
            self.runner
                .call_method1("_step_output", (self.turn, step))?;
            return Ok(());
        }
        let (key, value) = if method.ends_with("terminalInteraction") {
            let pid = params.get_or("processId", "")?.str()?;
            ("process_id", prefix(&pid, 200)?)
        } else {
            let message = params.field("message")?;
            if !message.is_instance_of::<PyString>() {
                return Ok(());
            }
            ("progress_message", prefix(&message, 500)?)
        };
        step.set_item(key, &value)?;
        let event = row!(py,"id"=>step.field("id")?);
        event.set_item(key, value)?;
        self.send("step_update", &event)
    }

    fn codex_item(&self, item: &Dict<'py>, completed: bool) -> PyResult<()> {
        let py = item.py();
        let kind = item.tag("type")?;
        match kind.as_str() {
            "collabAgentToolCall" | "subAgentActivity" => {
                let progress = self.turn.getattr("progress")?.cast_into::<PyDict>()?;
                let old = progress.array("agents")?;
                let agents = codex_children(
                    PyList::new(py, [item])?.as_any(),
                    Some(&old),
                    Some(AGENTS_MAX),
                )?;
                progress.set_item("agents", &agents)?;
                self.send("progress", &row!(py,"agents"=>agents))?;
            }
            "reasoning" => return self.activity("thinking"),
            "agentMessage" => {
                if completed {
                    return Ok(());
                }
                let phase = item.field("phase")?;
                self.turn.setattr("message_phase", &phase)?;
                self.activity("responding")?;
                let text = self.turn.getattr("feed")?.getattr("text")?;
                if text.is_truthy()? && !text.call_method1("endswith", ("\n",))?.is_truthy()? {
                    let event = row!(py,"text"=>"\n\n","block"=>item.field("id")?);
                    if phase.is_truthy()? {
                        event.set_item("phase", phase)?;
                    }
                    self.add_text(&event)?;
                }
                return Ok(());
            }
            _ => {}
        }
        let Some(step) = codex::codex_step(item)? else {
            return Ok(());
        };
        let old = find_step(&self.steps()?, &step.field("id")?)?;
        let keep_output = kind == "commandExecution" && item.field("aggregatedOutput")?.is_none();
        if let Some(previous) = old.as_ref().filter(|_| keep_output) {
            step.set_item("text", previous.field("text")?)?;
            if previous.field("output_truncated")?.is_truthy()? {
                step.set_item("output_truncated", true)?;
            }
        }
        self.publish_step(&step, old.as_ref(), completed, true)
    }

    fn acp_thought(&self, update: &Dict<'py>) -> PyResult<()> {
        let py = update.py();
        self.activity("thinking")?;
        let steps = self.steps()?;
        let thought = match find_step(&steps, PyString::new(py, "thought").as_any())? {
            Some(step) => step,
            None => {
                let row = row!(py,"id"=>"thought","tool"=>"Рассуждения","input"=>PyDict::new(py),"text"=>"","error"=>false);
                steps.append(&row)?;
                self.send("step", &row)?;
                row
            }
        };
        let text = thought
            .field("text")?
            .add(acp::acp_text(&update.field("content")?)?)?;
        let text = crate::values::agent_module(py, "events")?.call_method1("clip", (text,))?;
        thought.set_item("text", text)?;
        self.send("result", &thought)
    }
}

#[pyfunction]
fn codex_notification<'py>(
    runner: &Obj<'py>,
    turn: &Obj<'py>,
    method: &str,
    params: &Dict<'py>,
) -> PyResult<()> {
    let py = turn.py();
    let live = Live { runner, turn };
    match method {
        "thread/tokenUsage/updated" => live.codex_usage(params)?,
        "item/agentMessage/delta" => {
            live.activity("responding")?;
            let event = row!(py,"text"=>params.get_or("delta","")?);
            let block = params.field("itemId")?;
            if block.is_truthy()? {
                event.set_item("block", block)?;
            }
            let phase = turn
                .getattr_opt("message_phase")?
                .unwrap_or_else(|| py.None().into_bound(py));
            if phase.is_truthy()? {
                event.set_item("phase", phase)?;
            }
            live.add_text(&event)?;
        }
        "turn/diff/updated" | "turn/plan/updated" => {
            let update = if method == "turn/diff/updated" {
                let Ok(patch) = params.field("diff")?.cast_into::<PyString>() else {
                    return Ok(());
                };
                row!(py,"changes"=>progress::codex_patch(&patch)?)
            } else {
                let Ok(rows) = params.field("plan")?.cast_into::<PyList>() else {
                    return Ok(());
                };
                row!(py,"plan"=>progress::codex_plan(&rows)?)
            };
            turn.getattr("progress")?
                .call_method1("update", (&update,))?;
            live.send("progress", &update)?;
        }
        "item/commandExecution/outputDelta"
        | "item/mcpToolCall/progress"
        | "item/commandExecution/terminalInteraction" => live.codex_output(method, params)?,
        "item/reasoning/summaryTextDelta" | "item/reasoning/textDelta" => {
            live.activity("thinking")?
        }
        "item/started" | "item/completed" => {
            live.codex_item(&params.object("item")?, method == "item/completed")?
        }
        "serverRequest/resolved" => {
            let id = params.field("requestId")?;
            let asks = turn.getattr("asks")?.cast_into::<PyDict>()?.copy()?;
            for (rid, ask) in asks.iter() {
                if ask
                    .getattr("data")?
                    .get_item("frame")?
                    .get_item("id")?
                    .eq(&id)?
                {
                    runner.call_method1("_settle", (turn, rid, py.None()))?;
                }
            }
        }
        _ => {}
    }
    Ok(())
}

#[pyfunction]
fn acp_notification<'py>(runner: &Obj<'py>, turn: &Obj<'py>, update: &Dict<'py>) -> PyResult<()> {
    let py = turn.py();
    let live = Live { runner, turn };
    let child = runner.call_method1(
        "_child_of",
        (
            update,
            turn.getattr("client")?.getattr("session")?,
            turn.getattr("opencode_children")?,
        ),
    )?;
    if child.is(PyBool::new(py, false)) {
        return Ok(());
    }
    if child.is_truthy()? {
        runner.call_method1("_child", (turn, child))?;
        return Ok(());
    }
    let kind = update.tag("sessionUpdate")?;
    match kind.as_str() {
        "agent_message_chunk" => {
            live.activity("responding")?;
            let parts = turn
                .getattr("feed")?
                .getattr("timeline")?
                .cast_into::<PyList>()?;
            let (delta, block) = acp::acp_chunk(update, Some(&parts))?;
            let event = row!(py,"text"=>delta);
            if let Some(block) = block {
                event.set_item("block", block)?;
            }
            live.add_text(&event)?;
        }
        "tool_call" | "tool_call_update"
            if update.field("toolCallId")?.is_instance_of::<PyString>() =>
        {
            let old = find_step(&live.steps()?, &update.field("toolCallId")?)?;
            let step = acp::acp_step(update, old.as_ref())?;
            let completed = matches!(update.tag("status")?.as_str(), "completed" | "failed");
            live.publish_step(&step, old.as_ref(), completed, false)?;
        }
        "agent_thought_chunk" => live.acp_thought(update)?,
        "usage_update" => {
            let previous = turn.getattr("context")?.cast_into::<PyDict>().ok();
            let current = usage::acp_context(update, previous.as_ref())?;
            if let Some(value) = current.filter(|v| !v.is_empty()) {
                turn.setattr("context", &value)?;
                live.send("context", &value)?;
            }
        }
        "config_option_update" | "available_commands_update" => {
            let settings = turn
                .getattr("settings")?
                .cast_into::<PyDict>()
                .unwrap_or_else(|_| PyDict::new(py))
                .copy()?;
            if kind == "config_option_update" {
                let fields = runner.call_method1("_settings", (turn, update))?;
                settings.update(fields.cast::<PyDict>()?.as_mapping())?;
            } else {
                settings.set_item("commands", opencode::opencode_commands(update)?)?;
            }
            turn.setattr("settings", &settings)?;
            live.send("settings", &settings)?;
        }
        _ => {
            runner.call_method1("_progress", (turn, update))?;
        }
    }
    Ok(())
}

#[pyfunction(signature=(rpc,target,child=None,known=None))]
fn acp_drain<'py>(
    rpc: &Obj<'py>,
    target: &Obj<'py>,
    child: Option<&Obj<'py>>,
    known: Option<&Dict<'py>>,
) -> PyResult<List<'py>> {
    let py = rpc.py();
    let known = known.cloned().unwrap_or_else(|| PyDict::new(py));
    let inbox = rpc.getattr("inbox")?;
    let updates = PyList::empty(py);
    while !inbox.call_method0("empty")?.is_truthy()? {
        let frame = inbox.call_method0("get_nowait")?;
        let Ok(frame) = frame.cast::<PyDict>() else {
            continue;
        };
        if !frame.field("method")?.eq("session/update")? {
            continue;
        }
        let params = frame.object("params")?;
        if !params.field("sessionId")?.eq(target)? {
            continue;
        }
        let update = params.get_or("update", PyDict::new(py))?;
        if let Some(check) = child {
            let meta = check.call1((&update, target, &known))?;
            if meta.is_truthy()? {
                let id = meta.get_item("id")?;
                let row = known
                    .get_item(&id)?
                    .and_then(|v| v.cast_into::<PyDict>().ok())
                    .unwrap_or_else(|| PyDict::new(py))
                    .copy()?;
                row.update(meta.cast::<PyDict>()?.as_mapping())?;
                known.set_item(id, row)?;
            }
            // False означает, что родство не доказано. Только None указывает на родителя.
            if !meta.is_none() {
                continue;
            }
        }
        updates.append(update)?;
    }
    Ok(updates)
}

pub(super) fn register(module: &Bound<'_, PyModule>) -> PyResult<()> {
    expose!(module, codex_notification, acp_notification, acp_drain)
}
