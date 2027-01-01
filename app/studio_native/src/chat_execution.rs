//! Круг ответа. Границы срока, повторы шлюза, выбор инструмента и продолжение карточки.
use crate::async_task::{Task, Value};
use crate::dialog_stream_flow::dialog_gateway_status;
use crate::requests::sane_strings;
use crate::sqlite::Obj;
use crate::tool_execution::{turn_confirm_view, turn_resume_tools};
use crate::turn_controls::{
    turn_builtin_action, turn_mcp_action, turn_tool_response, turn_web_action,
};
use crate::turn_cycles::{refused_usage, round_refusal};
use crate::turn_preparation::turn_prepare_call;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PySlice};

type Dict<'py> = Bound<'py, PyDict>;
type List<'py> = Bound<'py, PyList>;
type Pair<'py> = (Obj<'py>, Obj<'py>);
type Triple<'py> = (Obj<'py>, Obj<'py>, Obj<'py>);
type Gateway<'py> = Option<(Option<Obj<'py>>, Option<Obj<'py>>, List<'py>, &'static str)>;
pub(super) enum Action<'py> {
    Stop(Obj<'py>),
    Pause(Dict<'py>),
    Mcp(Obj<'py>, Option<Dict<'py>>, Option<Obj<'py>>),
    Part(Obj<'py>),
    Builtin(Obj<'py>),
    Web(Obj<'py>, Option<Obj<'py>>),
    Done(Obj<'py>, Dict<'py>),
}

pub(super) fn deadline(
    task: &Obj<'_>,
    part: bool,
    now: &Obj<'_>,
    parts: &Obj<'_>,
) -> PyResult<Option<String>> {
    if part {
        let stamp = now.call0()?;
        let limit = task.getattr("deadline")?;
        let partial = task.getattr("part_deadline")?;
        if stamp.gt(if partial.lt(&limit)? {
            &partial
        } else {
            &limit
        })? {
            return Ok(Some(parts.getattr("TIME")?.extract()?));
        }
    }
    if now.call0()?.gt(task.getattr("deadline")?)? {
        return Ok(Some(task.call_method0("_cut_time")?.extract()?));
    }
    Ok(None)
}

pub(super) fn log<'py>(
    task: &Obj<'py>,
    limits: &Obj<'py>,
    text: &str,
    detail: Option<Obj<'py>>,
) -> PyResult<()> {
    let py = task.py();
    let prefix = PySlice::new(py, 0, 8, 1);
    let chat = task.getattr("chat_id")?.get_item(&prefix)?;
    let message = task.getattr("message_id")?.get_item(prefix)?;
    let logger = limits.getattr("log")?;
    if let Some(value) = detail {
        logger.call_method1("info", (text, chat, message, value))?;
    } else {
        logger.call_method1("info", (text, chat, message))?;
    }
    Ok(())
}

#[pyfunction]
pub(super) fn chat_gateway_refusal<'py>(
    task: &Obj<'py>,
    response: &Obj<'py>,
    flags: (bool, bool, bool),
    offer: (bool, bool),
    recipient: &Obj<'py>,
    providers: Triple<'py>,
    helpers: Pair<'py>,
) -> PyResult<Gateway<'py>> {
    let py = task.py();
    let (routed, silent, part) = flags;
    let (offer, builtin) = offer;
    let (route, upstream, profiles) = providers;
    let (limits, usage) = helpers;
    let send_usage = usage.get_item(0)?.is_truthy()?;
    let handlers = (
        route.getattr("refusal")?,
        route.getattr("forget")?,
        upstream.getattr("deployment_failure")?,
        usage.get_item(1)?,
    );
    let state = dialog_gateway_status(task, response, routed, silent, part, send_usage, handlers)?;
    let empty = PyList::empty(py);
    let conn = task.getattr("conn")?;
    match state {
        "cleaner" => {
            log(
                task,
                &limits,
                "чат %s: ответ %s — ход через Cleaner: код %d",
                Some(response.getattr("status_code")?),
            )?;
            return Ok(Some((
                Some(route.call_method1("words", (response,))?),
                None,
                empty,
                "",
            )));
        }
        "busy" => return Ok(Some((None, Some(limits.getattr("BUSY")?), empty, ""))),
        "usage" => {
            let cid = conn.getattr("id")?;
            refused_usage(
                limits.getattr("NO_USAGE")?.cast()?,
                &cid,
                recipient,
                limits.getattr("CONTEXT_KEEP")?.extract()?,
            )?;
            log(
                task,
                &limits,
                "чат %s: ответ %s — подключение %d не приняло stream_options",
                Some(cid),
            )?;
            return Ok(None);
        }
        "bad" => {
            let (reason, words, ending) = round_refusal(
                task,
                response.getattr("text")?.extract()?,
                offer,
                builtin,
                &profiles,
                &limits,
            )?;
            let info = match reason {
                Some("length") => Some("чат %s: ответ %s — шлюз отказал по длине контекста"),
                Some("effort") => {
                    Some("чат %s: ответ %s — подключение не приняло уровень рассуждения")
                }
                Some("profile") => {
                    Some("чат %s: ответ %s — подключение не приняло параметр профиля")
                }
                _ => None,
            };
            if let Some(text) = info {
                log(task, &limits, text, None)?;
            }
            if reason.is_some() {
                return Ok(Some((words, ending, empty, "")));
            }
        }
        _ => {}
    }
    let error = upstream.call_method1("gateway_error", (response, conn))?;
    Ok(Some((Some(error), None, empty, "")))
}

#[pyfunction]
pub(super) fn chat_gateway_failure<'py>(
    task: &Obj<'py>,
    error: &Obj<'py>,
    routed: bool,
    seconds: &Obj<'py>,
    providers: Triple<'py>,
) -> PyResult<Obj<'py>> {
    let py = task.py();
    let (route, upstream, http) = providers;
    if error.is_instance(&upstream.getattr("UpstreamRefused")?)? {
        if routed
            && !matches!(
                error.getattr("reason")?.extract::<&str>(),
                Ok("changed" | "token")
            )
        {
            return route.getattr("UNLISTED");
        }
        return upstream.call_method1("refused_words", (error, task.getattr("conn")?));
    }
    let name = error.get_type().getattr("__name__")?;
    let words = if error.is_instance(&http.getattr("TimeoutException")?)? {
        let service = if routed { "Cleaner" } else { "шлюз" };
        format!("{service} не ответил за {seconds} с")
    } else if routed && error.is_instance(&http.getattr("ConnectError")?)? {
        return route.getattr("DOWN");
    } else if routed {
        format!("связь с Cleaner оборвалась: {name}")
    } else {
        format!("шлюз недоступен: {name}")
    };
    Ok(words.into_pyobject(py)?.into_any())
}

pub(super) fn chat_next_call<'py>(
    task: &Obj<'py>,
    calls: &List<'py>,
    index: usize,
    position: usize,
    modules: Triple<'py>,
) -> PyResult<Action<'py>> {
    let py = task.py();
    let app = py.import("chat_stream")?;
    let (tools, pending, parts) = modules;
    if !task.getattr("protected")?.is_truthy()?
        && app
            .getattr("protected_policy")?
            .call_method1(
                "dialog",
                (task.getattr("user_id")?, task.getattr("chat_id")?),
            )?
            .is_truthy()?
    {
        task.call_method0("_protect")?;
    }
    let in_part = !task.getattr("part")?.is_none();
    if let Some(words) = deadline(
        task,
        in_part,
        &app.getattr("clock")?.getattr("NOW")?,
        &parts,
    )? {
        return Ok(Action::Stop(words.into_pyobject(py)?.into_any()));
    }
    let web = app.getattr("web")?;
    let limits = app.getattr("chat_limits")?;
    let mcp = app.getattr("mcp_client")?;
    let kinds = tools.getattr("KIND_OF")?;
    let labels = (
        pending.getattr("GONE")?,
        mcp.getattr("URL_REFUSED")?,
        parts.getattr("NEEDS_CONFIRM")?,
    );
    let address = (web.getattr("args_of")?, mcp.getattr("has_url")?);
    let (kind, key, blocked) = turn_prepare_call(
        task,
        calls,
        index,
        position,
        (web.getattr("NAMES")?, kinds.clone()),
        address,
        labels,
    )?;
    if let Some(step) = blocked {
        return Ok(Action::Done(key, step));
    }
    let call = calls.get_item(index)?;
    let name = call.getattr("name")?;
    let server = task.getattr("mcp")?;
    let enabled = !task.getattr("builtin_off")?.is_truthy()?;
    if server.is_truthy()? && server.getattr("calls")?.contains(&name)? {
        let hint = server.call_method1("confirm_hint", (name,))?;
        let (event, step, ask) = turn_mcp_action(
            task,
            &call,
            position,
            &hint,
            &app.getattr("mcp_sources")?.getattr("confirm_needed")?,
            &web.getattr("args_of")?,
            &limits,
        )?;
        if let Some((server, tool)) = ask {
            let args = pending.call_method1("arguments_view", (call.getattr("arguments")?,))?;
            let view = turn_confirm_view(&server, &tool, &args, &hint)?;
            return Ok(Action::Pause(view));
        }
        task.call_method1("put", ("tool", event))?;
        let contract = if step.is_none() && call.is(&task.getattr("confirmed")?) {
            Some(task.getattr("confirmed_contract")?)
        } else {
            None
        };
        return Ok(Action::Mcp(key, step, contract));
    }
    if name.eq("run_part")?
        && !in_part
        && enabled
        && tools
            .call_method1("parts_offered", (task.getattr("chat_id")?,))?
            .is_truthy()?
    {
        return Ok(Action::Part(key));
    }
    if enabled && tools.getattr("NAMES")?.contains(&name)? {
        let (event, step) = turn_builtin_action(&name, &kinds.get_item(&name)?, position, &limits)?;
        task.call_method1("put", ("tool", event))?;
        return Ok(match step {
            Some(step) => Action::Done(key, step),
            None => Action::Builtin(key),
        });
    }
    let (event, step) = turn_web_action(task, &call, &kind, position, &web, &limits)?;
    if let Some(event) = event {
        task.call_method1("put", ("tool", event))?;
        let primary = if server.is_truthy()? && !server.getattr("web_search_name")?.is_none() {
            Some(server.getattr("search")?)
        } else {
            None
        };
        return Ok(Action::Web(key, primary));
    }
    Ok(Action::Done(
        key,
        step.ok_or_else(|| pyo3::exceptions::PyRuntimeError::new_err("missing tool step"))?,
    ))
}

#[pyfunction]
pub(super) fn chat_resume_calls<'py>(
    task: &Obj<'py>,
    resume: &Dict<'py>,
    call_type: &Obj<'py>,
    step_for: &Obj<'py>,
    for_model: &Obj<'py>,
) -> PyResult<(List<'py>, usize)> {
    let mcp = task.getattr("mcp")?;
    let available = if mcp.is_truthy()? {
        mcp.getattr("calls")?.cast_into::<PyDict>()?
    } else {
        PyDict::new(task.py())
    };
    let calls = turn_resume_tools(task, resume, &available, call_type)?;
    let index = resume.as_any().get_item("index")?.extract()?;
    let action = resume.as_any().get_item("action")?;
    if action.eq("run")? {
        return Ok((calls, index));
    }
    let args = resume.as_any();
    let step = step_for.call1((
        args.get_item("kind")?,
        action,
        args.get_item("answer")?,
        args.get_item("view")?,
    ))?;
    let call = calls.get_item(0)?;
    let key = task.call_method1("_seen_key", (&call,))?;
    task.getattr("seen")?.call_method1("add", (key,))?;
    task.call_method1("_step", (&step,))?;
    turn_tool_response(task, &call, &step, for_model)?;
    Ok((calls.get_slice(1, calls.len()), index + 1))
}

/// Успешный вызов не повторяется, даже если его результат пришлось сократить.
/// Защита источника включается и при исключении, включая остановку пользователем.
#[pyfunction]
pub(crate) fn chat_call_mcp(
    task: Value,
    call: Value,
    key: Value,
    step: Value,
    contract: Value,
) -> Task {
    Task::new(move |io| async move {
        let result = if Python::attach(|py| step.is_none(py)) {
            let reply = io
                .wait(|py| {
                    let server = task.bind(py).getattr("mcp")?;
                    let args = (call.getattr(py, "name")?, call.getattr(py, "arguments")?);
                    server.call_method(
                        "call",
                        args,
                        Some(&obj!(py, "confirmed_contract"=>contract)),
                    )
                })
                .await;
            Python::attach(|py| {
                let step = sane_strings(reply?.bind(py).cast()?)?;
                if !step.contains("error")? {
                    task.bind(py).getattr("seen")?.call_method1("add", (key,))?;
                }
                task.call_method1(py, "_fit", (step,))
            })
        } else {
            Ok(step)
        };
        Python::attach(|py| -> PyResult<()> {
            let task = task.bind(py);
            if !task.getattr("protected")?.is_truthy()?
                && task
                    .getattr("mcp")?
                    .call_method0("reached_protected")?
                    .is_truthy()?
            {
                task.call_method0("_protect")?;
            }
            Ok(())
        })?;
        let step = result?;
        io.wait(|py| {
            py.import("mcp_files")?
                .call_method1("keep_results", (&task, &step))
        })
        .await?;
        Ok(step)
    })
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(chat_call_mcp, m)?)?;
    m.add_function(wrap_pyfunction!(chat_gateway_refusal, m)?)?;
    m.add_function(wrap_pyfunction!(chat_gateway_failure, m)?)?;
    m.add_function(wrap_pyfunction!(chat_resume_calls, m)?)?;
    Ok(())
}
