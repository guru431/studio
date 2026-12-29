//! Единая проверка контекста ходов API и MCP, возобновление и вызовы инструментов.
use crate::dialog_turns::{pending_resume_fields, turn_parameters};
use crate::sqlite::Obj;
use crate::tool_execution::turn_call_guard;
use crate::turn_start::turn_budget_check;
use crate::turn_text::TurnText;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PySet};
type Dict<'py> = Bound<'py, PyDict>;
type List<'py> = Bound<'py, PyList>;
type Set<'py> = Bound<'py, PySet>;
type Pair<'py> = (Obj<'py>, Obj<'py>);
type Triple<'py> = (Obj<'py>, Obj<'py>, Obj<'py>);
type Four<'py> = (Obj<'py>, Obj<'py>, Obj<'py>, Obj<'py>);
type Budget = (Option<i64>, f64, i64, i64);
type Context<'py> = (Set<'py>, bool, List<'py>, Dict<'py>, Option<i128>);
type Guard<'py> = (Obj<'py>, Obj<'py>, Option<Dict<'py>>);

#[pyfunction]
pub(super) fn turn_context_plan<'py>(
    source: Triple<'py>,
    target: Triple<'py>,
    state: Triple<'py>,
    budget: Budget,
    handlers: Four<'py>,
    api: Option<Triple<'py>>,
) -> PyResult<Context<'py>> {
    let (uid, chat, mid) = source;
    let (conn, model, protected) = target;
    let (system, scans, kinds) = state;
    let (knowledge, images, excerpts, summarize) = handlers;
    let py = uid.py();
    let mcp = conn.is_none();
    let cleaner = !mcp && conn.getattr("cleaner")?.is_truthy()?;
    let waiting = scans.is_truthy()?;
    let kbs = !(cleaner || mcp && waiting)
        && knowledge
            .call_method1("chat_kbs", (&uid, &chat))?
            .is_truthy()?;
    if waiting {
        // Скан ещё не готов. Снимок будет собран перед обращением к модели.
        return Ok((
            PySet::empty(py)?,
            false,
            PyList::empty(py),
            PyDict::new(py),
            None,
        ));
    }
    let (cut, messages): (Set<'py>, List<'py>) =
        if let Some((compose, maximum, _)) = api.as_ref().filter(|_| cleaner) {
            let messages = compose
                .call1((&chat, &mid, &model, maximum.call1((&conn,))?))?
                .cast_into::<PyList>()?;
            knowledge.call_method1(
                "release",
                (knowledge.call_method1("big_attachments", (&chat,))?,),
            )?;
            (PySet::empty(py)?, messages)
        } else {
            let cap = images.call1((&conn, &model))?;
            let vectors = knowledge.call_method(
                "vectors_for",
                (&conn,),
                Some(&obj!(py,"protected"=>protected.is_truthy()?)),
            )?;
            let options = obj!(py,"vectors"=>vectors);
            if !mcp {
                options.set_item("ratio", budget.1)?;
                options.set_item("extra", budget.2)?;
            }
            excerpts
                .call(
                    (&uid, &chat, &mid, &model, cap, &system, budget.0, kbs),
                    Some(&options),
                )?
                .extract()?
        };
    let search = !cut.is_empty() || kbs;
    let known = match api {
        Some((_, _, links)) if kinds.is_truthy()? => {
            links.call1((&chat,))?.cast_into::<PyDict>()?
        }
        _ => PyDict::new(py),
    };
    let (wrapped, tokens) =
        turn_budget_check(system.extract()?, &messages, &conn, budget, mcp, &summarize)?;
    let result = if !mcp {
        messages
    } else if search {
        PyList::empty(py)
    } else {
        wrapped
    };
    Ok((cut, search, result, known, tokens))
}

#[pyfunction]
pub(super) fn turn_resume_options<'py>(
    message: &Obj<'py>,
    payload: &Dict<'py>,
    response: Triple<'py>,
    row: &Obj<'py>,
    target: Triple<'py>,
    handlers: Pair<'py>,
) -> PyResult<Dict<'py>> {
    let (conn, model, tool) = target;
    let (options, parameters) = handlers;
    let (kind, action, answer) = response;
    let (thinking, reasoning): Pair<'py> = options.call1((&conn, &model, row, tool))?.extract()?;
    let profile = if conn.is_none() {
        PyDict::new(message.py())
    } else {
        parameters.call1((&conn, &model))?.cast_into::<PyDict>()?
    };
    let (sampling, params) = turn_parameters(
        &profile,
        &row.get_item("sampling")?,
        reasoning.cast()?,
        false,
    )?;
    let resumed = pending_resume_fields(message, payload, &kind, &action, &answer)?;
    let content = resumed.call_method1("pop", ("content",))?;
    let thought = resumed.as_any().get_item("reasoning")?;
    resumed.set_item("answer", TurnText::new(content.extract()?))?;
    resumed.set_item("reasoning", TurnText::new(thought.extract()?))?;
    resumed.set_item("thinking", thinking)?;
    resumed.set_item("params", params)?;
    resumed.set_item("sampling", sampling)?;
    Ok(resumed)
}

#[pyfunction]
pub(super) fn turn_prepare_call<'py>(
    task: &Obj<'py>,
    calls: &List<'py>,
    index: usize,
    position: usize,
    lookups: Pair<'py>,
    address: Pair<'py>,
    labels: Triple<'py>,
) -> PyResult<Guard<'py>> {
    let call = calls.get_item(index)?;
    task.setattr("rest", calls.get_slice(index + 1, calls.len()))?;
    task.setattr("index", position)?;
    let kind = lookups
        .0
        .call_method1("get", (call.getattr("name")?, "unknown"))?;
    let key = task.call_method1("_seen_key", (&call,))?;
    let blocked = turn_call_guard(task, &call, &key, &kind, address, lookups.1.cast()?, labels)?;
    Ok((kind, key, blocked))
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(turn_context_plan, m)?)?;
    m.add_function(wrap_pyfunction!(turn_resume_options, m)?)?;
    m.add_function(wrap_pyfunction!(turn_prepare_call, m)?)?;
    Ok(())
}
