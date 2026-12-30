//! Выдача и сохранение фрагментов ответа, обработка конца круга и ожидание сканов.
use crate::chat_execution::log;
use crate::dialog_output::request_size;
use crate::dialog_rules::{dialog_end_round, dialog_mcp_usage};
use crate::generation::ToolCalls;
use crate::mcp_attachments::mcp_skipped_steps;
use crate::response::{chat_step, token_report};
use crate::sqlite::{Db, Obj};
use crate::stream_round::{mcp_delta, mcp_thought, summary_layout_fits};
use crate::streaming::{accumulate_usage, reply_calls, thought_fragment};
use crate::turn_controls::{
    turn_checkpoint, turn_cleaner_piece, turn_retain_queries, turn_scan_progress,
};
use crate::turn_cycles::round_history;
use crate::turn_text::{TurnText, turn_card_wait, turn_scan_failure};
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PySet, PyString, PyTuple};
type Dict<'py> = Bound<'py, PyDict>;
type Triple<'py> = (Obj<'py>, Obj<'py>, Obj<'py>);
type Handlers<'py> = (Obj<'py>, Obj<'py>, Obj<'py>, Obj<'py>);
type Response<'py> = (Bound<'py, PyString>, Obj<'py>, Dict<'py>, Dict<'py>);

#[pyfunction]
pub(super) fn stream_report<'py>(task: &Obj<'py>, usage: &Dict<'py>) -> PyResult<()> {
    if let Some(total) = token_report(
        task.getattr("usage")?.cast()?,
        usage,
        &task.getattr("reported_tokens")?,
    )? {
        task.setattr("reported_tokens", &total)?;
        task.call_method1("put", ("usage", obj!(task.py(),"tokens"=>total)))?;
    }
    Ok(())
}

#[pyfunction]
pub(super) fn stream_delta<'py>(
    db: &Obj<'py>,
    task: &Obj<'py>,
    text: &Bound<'py, PyString>,
    now: &Obj<'py>,
    every: f64,
) -> PyResult<()> {
    task.getattr("answer")?
        .cast::<TurnText>()?
        .try_borrow_mut()?
        .append(text.to_str()?);
    task.setattr("fresh", true)?;
    task.call_method1("put", ("delta", text))?;
    if let Some(query) = turn_checkpoint(task, now.call0()?.extract()?, every)? {
        db.call_method1("execute", query.cast_into::<PyTuple>()?)?;
    }
    Ok(())
}

#[pyfunction]
fn stream_think<'py>(
    task: &Obj<'py>,
    piece: &Obj<'py>,
    now: f64,
    limits: &Obj<'py>,
    local: &Obj<'py>,
) -> PyResult<&'static str> {
    let (action, shown) = thought_fragment(task, piece, now, limits, local)?;
    if action == "pulse"
        || shown
            .as_ref()
            .map(|value| value.is_truthy())
            .transpose()?
            .unwrap_or(false)
    {
        task.setattr("fresh", true)?;
        task.call_method1("put", ("think", shown))?;
    }
    if matches!(action, "save" | "cut") {
        task.call_method0("_save")?;
    }
    Ok(action)
}

#[pyfunction]
pub(super) fn stream_reasoning<'py>(
    task: &Obj<'py>,
    piece: &Obj<'py>,
    now: f64,
    limits: &Obj<'py>,
    local: &Obj<'py>,
) -> PyResult<Option<Obj<'py>>> {
    let action = stream_think(task, piece, now, limits, local)?;
    match action {
        "loop" | "stop" => {
            log(
                task,
                limits,
                "чат %s: ответ %s — рассуждение сверх предела",
                None,
            )?;
            limits
                .getattr(if action == "loop" {
                    "LOOPED"
                } else {
                    "THINK_LONG"
                })
                .map(Some)
        }
        "cut" => {
            log(
                task,
                limits,
                "чат %s: ответ %s — рассуждение обрезано",
                None,
            )?;
            Ok(None)
        }
        _ => Ok(None),
    }
}

#[pyfunction]
pub(super) fn stream_wait_card<'py>(
    task: &Obj<'py>,
    now: f64,
    holding: bool,
    limits: &Obj<'py>,
    card: &Obj<'py>,
) -> PyResult<Option<Obj<'py>>> {
    let previous = task.getattr("card_wait")?.extract()?;
    let maximum = limits.getattr("WAIT_MAX_SEC")?;
    let Some((timers, elapsed)) = turn_card_wait(previous, now, holding, maximum.extract()?) else {
        log(
            task,
            limits,
            "чат %s: ответ %s — карта занята дольше срока",
            None,
        )?;
        task.setattr("card_wait", task.py().None())?;
        return limits
            .getattr("CARD_BUSY")?
            .call_method1("format", (maximum.floor_div(60)?,))
            .map(Some);
    };
    if previous.is_none() {
        log(task, limits, "чат %s: ответ %s — жду карту", None)?;
    }
    task.setattr("card_wait", timers)?;
    task.setattr("fresh", true)?;
    let info = card.call1(("chat", task.getattr("message_id")?))?;
    let event = obj!(task.py(), "seconds"=>elapsed.round_ties_even() as i64, "card"=>info);
    task.call_method1("put", ("wait", event))?;
    Ok(None)
}

#[pyfunction]
pub(super) fn stream_step<'py>(
    db: &Obj<'py>,
    task: &Obj<'py>,
    step: &Dict<'py>,
) -> PyResult<&'static str> {
    let (encoded, source) = chat_step(
        task.getattr("steps")?.cast()?,
        task.getattr("_encoded_steps")?.cast()?,
        step,
        &task.getattr("part")?,
    )?;
    db.run(
        "UPDATE messages SET tools = ? WHERE id = ? AND status = 'streaming'",
        (encoded, task.getattr("message_id")?),
    )?;
    if let Some(item) = source {
        task.call_method1("put", ("source", item))?;
    }
    Ok(if step.contains("error")? {
        "ошибка"
    } else if step.contains("note")? {
        "заметка"
    } else {
        "ok"
    })
}

#[pyfunction]
pub(super) fn stream_notes<'py>(
    task: &Obj<'py>,
    failed: &Obj<'py>,
    notes: &Obj<'py>,
    uploads: &Obj<'py>,
) -> PyResult<()> {
    if task.getattr("resume")?.is_none() {
        for pair in mcp_skipped_steps(failed, notes, uploads)? {
            task.call_method1("put", ("tool", pair.get_item(0)?))?;
            task.call_method1("_step", (pair.get_item(1)?,))?;
        }
    }
    Ok(())
}

#[pyfunction]
pub(super) fn stream_start_rounds<'py>(
    task: &Obj<'py>,
    now: &Obj<'py>,
    limits: &Obj<'py>,
    controls: &Obj<'py>,
) -> PyResult<Option<Obj<'py>>> {
    task.setattr(
        "deadline",
        now.call0()?.add(limits.getattr("STREAM_TOTAL_SEC")?)?,
    )?;
    let conn = task.getattr("conn")?;
    let key = if conn.is_none() {
        let flags = controls.call1((task.getattr("mcp_model_tool")?,))?;
        task.setattr("builtin_off", !flags.get_item("mcp_ok")?.is_truthy()?)?;
        None
    } else {
        let key = (conn.getattr("id")?, task.getattr("model")?)
            .into_pyobject(task.py())?
            .into_any();
        let stamp = now.call0()?;
        let last = limits
            .getattr("NO_TOOLS")?
            .call_method1("get", (&key, f64::NEG_INFINITY))?;
        if stamp.sub(last)?.lt(limits.getattr("NO_TOOLS_SEC")?)? {
            task.setattr("builtin_off", true)?;
        }
        Some(key)
    };
    round_history(task)?;
    Ok(key)
}

#[pyfunction]
pub(super) fn stream_cleaner_update<'py>(
    db: &Obj<'py>,
    task: &Obj<'py>,
    kind: &str,
    data: &Dict<'py>,
    limits: &Obj<'py>,
) -> PyResult<Option<Obj<'py>>> {
    let (raw, error) = turn_cleaner_piece(task, kind, data, limits)?;
    if let Some(raw) = raw {
        db.run(
            "UPDATE messages SET cleaner_raw = ? WHERE id = ?",
            (&raw, task.getattr("message_id")?),
        )?;
        task.call_method1("put", ("cleaner", obj!(db.py(),"raw"=>raw)))?;
    }
    Ok(error)
}

fn failed<'py>(error: Obj<'py>, text: Obj<'py>) -> PyResult<Obj<'py>> {
    let py = error.py();
    Ok((error, py.None(), PyList::empty(py), text)
        .into_pyobject(py)?
        .into_any())
}

#[pyfunction]
pub(super) fn stream_round_result<'py>(
    task: &Obj<'py>,
    stream: &Obj<'py>,
    usage: &Dict<'py>,
    sent: &Dict<'py>,
    silent: bool,
    calls: &Obj<'py>,
    handlers: Triple<'py>,
) -> PyResult<Obj<'py>> {
    let (note, tool_call, aborted) = handlers;
    if !usage.is_empty() {
        if !silent {
            accumulate_usage(task.getattr("usage")?.cast()?, usage)?;
        }
        if let Some(chars) = request_size(sent)? {
            note.call1((task.getattr("conn")?, task.getattr("model")?, chars, usage))?;
        }
    }
    let ending = stream.getattr("ending")?;
    let text = stream.getattr("text")?;
    if ending.eq("abort")? {
        return failed(aborted, text);
    }
    let none = task.py().None().into_bound(task.py());
    dialog_end_round(
        &ending,
        &calls.call_method0("finish")?,
        &text,
        &none,
        &tool_call,
    )
}

#[pyfunction]
pub(super) fn stream_mcp_result<'py>(
    task: &Obj<'py>,
    response: Response<'py>,
    mode: (bool, bool, f64),
    calls: &Bound<'py, ToolCalls>,
    limits: &Obj<'py>,
    handlers: Triple<'py>,
) -> PyResult<Option<Obj<'py>>> {
    let (text, ending, usage, reply) = response;
    let (silent, part, started) = mode;
    let (now, tool_call, long_thought) = handlers;
    let text = dialog_mcp_usage(task, &text, &usage, &reply, silent, started, &now)?;
    let (too_long, thought) = mcp_thought(
        &reply,
        silent,
        part,
        limits.getattr("REASONING_MAX")?.extract()?,
    )?;
    let stop = |error| failed(error, PyString::new(task.py(), "").into_any()).map(Some);
    if too_long {
        return stop(long_thought);
    }
    if let Some(thought) = thought {
        let error = task.call_method1("_think", (thought,))?;
        task.call_method0("_think_end")?;
        if !error.is_none() {
            return stop(error);
        }
    }
    let (delta, error) = mcp_delta(
        &text,
        task.getattr("answer")?.len()? as isize,
        silent,
        part,
        limits,
    )?;
    if delta.is_truthy()? {
        task.call_method1("_delta", (delta,))?;
    }
    if let Some(error) = error {
        return stop(error.into_pyobject(task.py())?.into_any());
    }
    if ending.eq("abort")? {
        return failed(limits.getattr("MODEL_ABORTED")?, text).map(Some);
    }
    if !reply_calls(calls.try_borrow_mut()?, &reply)? {
        return Ok(None);
    }
    let continuing = task.getattr("recovery")?.eq("continue")?;
    let flag = continuing.into_pyobject(task.py())?;
    dialog_end_round(
        &ending,
        &calls.call_method0("finish")?,
        &text,
        flag.as_any(),
        &tool_call,
    )
    .map(Some)
}

#[pyfunction]
pub(super) fn stream_scan_status<'py>(
    db: &Obj<'py>,
    task: &Obj<'py>,
    query: &Bound<'py, PyTuple>,
    deadline: f64,
    ocr: &Obj<'py>,
    now: &Obj<'py>,
    limits: &Obj<'py>,
) -> PyResult<(&'static str, f64)> {
    let rows = db
        .call_method1("execute", query)?
        .call_method0("fetchall")?
        .cast_into::<PyList>()?;
    let scans = task.getattr("scans")?;
    let label = limits.getattr("SCAN_FAILED")?;
    if let Some(error) = turn_scan_failure(&rows, scans.len()?, label.extract()?)? {
        task.setattr("content", error)?;
        return Ok(("failed", deadline));
    }
    let progress = ocr.call_method1("progress", (scans,))?.extract()?;
    let (deadline, ready) = turn_scan_progress(
        task,
        progress,
        &rows,
        deadline,
        &ocr.getattr("idle")?,
        now,
        limits.getattr("SCAN_IDLE_SEC")?.extract()?,
    )?;
    if ready {
        return Ok(("ready", deadline));
    }
    if now.call0()?.ge(deadline)? {
        task.setattr(
            "content",
            format!("{label}: истекло время ожидания распознавания"),
        )?;
        return Ok(("timeout", deadline));
    }
    Ok(("wait", deadline))
}

#[pyfunction]
pub(super) fn stream_retain_summary<'py>(
    db: &Obj<'py>,
    task: &Obj<'py>,
    summary: Obj<'py>,
    seed: &Obj<'py>,
    turns: &Obj<'py>,
    tokens: usize,
    handlers: Handlers<'py>,
) -> PyResult<Obj<'py>> {
    let (layout, document, human, retain) = handlers;
    if task.getattr("protected")?.is_truthy()? {
        return Ok(summary);
    }
    let conn = task.getattr("conn")?;
    if conn.is_truthy()? && conn.getattr("routed")?.is_truthy()? {
        return Ok(summary);
    }
    let limit = (tokens as f64 * task.getattr("ratio")?.extract::<f64>()?) as usize;
    let tool = task.getattr("mcp_model_tool")?;
    if tool.is_truthy()? && !summary_layout_fits(layout.call1((tool,))?.extract()?, limit) {
        return Ok(summary);
    }
    let chat = task.getattr("chat_id")?;
    let uid = task.getattr("user_id")?;
    let row = db.one(
        "SELECT protected_used FROM chats WHERE id=? AND user_id=?",
        (&chat, &uid),
    )?;
    if row.is_none() || row.get_item(0)?.is_truthy()? {
        return Ok(summary);
    }
    let queries = turn_retain_queries(&chat, &uid)?;
    let docs = PySet::empty(db.py())?;
    let files = db.call_method1("execute", queries.get_item(0)?.cast_into::<PyTuple>()?)?;
    for file in files.try_iter()? {
        let raw = document.call1((file?, db.py().None()))?;
        docs.add(raw.call_method1("rstrip", ("\n",))?)?;
    }
    let user = db
        .call_method1("execute", queries.get_item(1)?.cast_into::<PyTuple>()?)?
        .call_method0("fetchone")?;
    let opening = if user.is_none() {
        PyString::new(db.py(), "").into_any()
    } else {
        human.call1((user,))?
    };
    retain.call1((summary, seed, turns, limit, docs, opening))
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(stream_reasoning, m)?)?;
    m.add_function(wrap_pyfunction!(stream_wait_card, m)?)?;
    m.add_function(wrap_pyfunction!(stream_report, m)?)?;
    m.add_function(wrap_pyfunction!(stream_delta, m)?)?;
    m.add_function(wrap_pyfunction!(stream_think, m)?)?;
    m.add_function(wrap_pyfunction!(stream_step, m)?)?;
    m.add_function(wrap_pyfunction!(stream_notes, m)?)?;
    m.add_function(wrap_pyfunction!(stream_start_rounds, m)?)?;
    m.add_function(wrap_pyfunction!(stream_cleaner_update, m)?)?;
    m.add_function(wrap_pyfunction!(stream_round_result, m)?)?;
    m.add_function(wrap_pyfunction!(stream_mcp_result, m)?)?;
    m.add_function(wrap_pyfunction!(stream_scan_status, m)?)?;
    m.add_function(wrap_pyfunction!(stream_retain_summary, m)?)?;
    Ok(())
}
