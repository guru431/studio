//! Подготовка кругов ответа и отдельных частей, распознавание вызовов и завершение потоков.
use crate::response::usage_detail;
use crate::sqlite::Obj;
use crate::streaming::offered_calls;
use crate::text::word;
use crate::tool_execution::turn_part_start;
use crate::turn::spec_tokens;
use crate::turn_cycles::{round_free_images, round_request, round_tools};
use pyo3::IntoPyObjectExt;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PySlice, PyString};

type List<'py> = Bound<'py, PyList>;
type Handlers<'py> = (Obj<'py>, Obj<'py>, Obj<'py>, Obj<'py>);

// Python re.I сопоставляет с ASCII также четыре не-ASCII буквы.
fn folded(text: &str) -> String {
    text.chars()
        .map(|c| match c {
            'İ' | 'ı' => 'i',
            'ſ' => 's',
            'K' => 'k',
            _ => c.to_ascii_lowercase(),
        })
        .collect()
}

pub(super) fn context_refusal(text: &str) -> bool {
    let text = folded(text);
    [
        "context length",
        "context_length",
        "context window",
        "maximum context",
        "too many tokens",
        "prompt is too long",
        "input is too long",
    ]
    .iter()
    .any(|phrase| text.contains(phrase))
}

// Сопоставляем только целые слова в одной строке вне границ объектов JSON.
// Интервал измеряется в знаках, в том числе в сообщениях с нелатинским текстом.
fn usage_refusal(text: &str, marks: &[String], rejected: &[String]) -> bool {
    let folded = folded(text);
    for line in folded.split(['\r', '\n', '{', '}']) {
        let mut last = [None, None];
        let mut previous_word = false;
        for (index, (offset, ch)) in line.char_indices().enumerate() {
            let start = !previous_word && word(ch);
            previous_word = word(ch);
            if !start {
                continue;
            }
            let tail = &line[offset..];
            for (kind, words) in [marks, rejected].into_iter().enumerate() {
                let Some(found) = words.iter().find(|s| {
                    tail.strip_prefix(s.as_str())
                        .is_some_and(|rest| !rest.chars().next().is_some_and(word))
                }) else {
                    continue;
                };
                if last[1 - kind].is_some_and(|end| (end..=end + 48).contains(&index)) {
                    return true;
                }
                last[kind] = Some(index + found.len());
            }
        }
    }
    false
}

#[pyfunction]
pub(super) fn dialog_usage_refused(
    response: &Obj<'_>,
    upstream: &Obj<'_>,
    marks: Vec<String>,
    rejected: Vec<String>,
) -> PyResult<bool> {
    let py = response.py();
    if !matches!(
        response.getattr("status_code")?.extract::<i64>()?,
        400 | 422
    ) {
        return Ok(false);
    }
    let body = upstream.call_method1("json_body", (response,))?;
    let detail = body.call_method1("get", ("detail",))?;
    if let Ok(items) = detail.cast::<PyList>() {
        return usage_detail(items, marks);
    }
    let words = if body.is_truthy()? {
        upstream.call_method("message", (response,), Some(&obj!(py,"body"=>body)))?
    } else {
        response
            .getattr("text")?
            .get_item(PySlice::new(py, 0, 300, 1))?
    };
    Ok(words.is_truthy()?
        && usage_refusal(
            &words.cast::<PyString>()?.to_string_lossy(),
            &marks,
            &rejected,
        ))
}

fn active_tools<'py>(task: &Obj<'py>) -> PyResult<Obj<'py>> {
    let tools = task.getattr("tools")?;
    if tools.is_truthy()? && !task.call_method0("_web_on")?.is_truthy()? {
        let empty = PyList::empty(task.py());
        task.setattr("tools", &empty)?;
        return Ok(empty.into_any());
    }
    Ok(tools)
}

#[pyfunction]
pub(super) fn dialog_stream_offer<'py>(
    task: &Obj<'py>,
    rounds: &Obj<'py>,
    web: &Obj<'py>,
    native: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    let extra = web.call1((active_tools(task)?,))?;
    let mcp = task.getattr("mcp")?;
    let extra = if mcp.is_truthy()? {
        extra.add(mcp.getattr("specs")?)?
    } else {
        extra
    };
    let builtin = if task.getattr("builtin_off")?.is_truthy()? {
        PyList::empty(task.py()).into_any()
    } else {
        native.call1((task,))?
    };
    rounds.call_method1("offer", (task, extra, builtin))
}

#[pyfunction]
pub(super) fn dialog_stream_tools<'py>(
    task: &Obj<'py>,
    offer: bool,
    mut calls: List<'py>,
    mut text: Obj<'py>,
    ending: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    let py = task.py();
    let continuing = task.getattr("recovery")?.eq("continue")?;
    task.call_method1("_recovery", (py.None(),))?;
    // Текст допускается только после проверки локальной модели и маршрута Cleaner.
    if offer && calls.is_empty() {
        let reply = task.call_method1("_fallback_calls", (&text, ending))?;
        calls = reply.get_item(1)?.cast_into()?;
        if !calls.is_empty() {
            let cleaned = reply.get_item(0)?;
            task.getattr("answer")?
                .call_method1("replace_tail", (text.len()?, &cleaned))?;
            text = cleaned;
            task.setattr("fresh", true)?;
            task.call_method1(
                "put",
                ("replace", obj!(py,"text"=>task.getattr("content")?)),
            )?;
            task.call_method0("_save")?;
        }
    }
    let before = round_tools(task, offer, &calls, ending)?;
    (continuing, calls, text, before).into_bound_py_any(py)
}

#[pyfunction]
pub(super) fn dialog_part_begin<'py>(
    task: &Obj<'py>,
    title: &Obj<'py>,
    total: f64,
    ordinary: f64,
    now: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    let (step, tool, event) = turn_part_start(task, title, total, ordinary)?;
    task.call_method1("_step", (&step,))?;
    task.setattr("fresh", true)?;
    task.call_method1("put", ("tool", tool))?;
    task.call_method1("put", ("part", event))?;
    let started = now.call0()?;
    let saved = (
        task.getattr("messages")?,
        task.getattr("seen")?,
        task.getattr("spec_size")?,
        task.getattr("part_deadline")?,
    );
    (step, started, saved).into_bound_py_any(task.py())
}

#[pyfunction]
pub(super) fn dialog_part_request<'py>(
    task: &Obj<'py>,
    rounds: usize,
    maximum: usize,
    specs_for: &Obj<'py>,
    api_id: &Obj<'py>,
    local: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    active_tools(task)?;
    let specs = if rounds < maximum {
        specs_for.call1((task,))?.cast_into::<PyList>()?
    } else {
        PyList::empty(task.py())
    };
    task.setattr(
        "spec_size",
        spec_tokens(&specs, task.getattr("ratio")?.extract()?)?,
    )?;
    let model = api_id.call1((task.getattr("conn")?, "chat", task.getattr("model")?))?;
    let payload = round_request(task, &specs, &model, local, false, None)?;
    (specs, payload).into_bound_py_any(task.py())
}

#[pyfunction]
pub(super) fn dialog_part_decision<'py>(
    task: &Obj<'py>,
    specs: &List<'py>,
    mut calls: List<'py>,
    mut text: Obj<'py>,
    ending: &Obj<'py>,
    chat: &Obj<'py>,
    local: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    let py = task.py();
    if ending.is(chat.getattr("BUSY")?) {
        let action = if round_free_images(task, local)? {
            "release"
        } else {
            "wait"
        };
        return (action, py.None(), calls, text).into_bound_py_any(py);
    }
    if ending.is(chat.getattr("TOO_LONG")?) {
        let note = if task.call_method0("_answer_limit_too_big")?.is_truthy()? {
            "PARAM_TOO_BIG"
        } else {
            "TOO_LONG_WORDS"
        };
        return ("stop", chat.getattr(note)?, calls, text).into_bound_py_any(py);
    }
    if !specs.is_empty() && calls.is_empty() {
        let reply = task.call_method1("_fallback_calls", (&text, ending))?;
        calls = offered_calls(specs, reply.get_item(1)?.cast()?)?;
        if !calls.is_empty() {
            text = reply.get_item(0)?;
        }
    }
    // Не исполняем структурный вызов при обрыве или отсечении по длине.
    if !specs.is_empty() && !calls.is_empty() && !ending.is_none() && !ending.eq("length")? {
        return ("tools", py.None(), calls, text).into_bound_py_any(py);
    }
    let words = if ending.is_none() {
        Some(chat.getattr("CUT_OFF")?)
    } else {
        None
    };
    ("stop", words, calls, text).into_bound_py_any(py)
}

#[pyfunction]
pub(super) fn dialog_cancelled_stream(
    task: &Obj<'_>,
    interrupted: &Obj<'_>,
    finish: &Obj<'_>,
    ended: &Obj<'_>,
) -> PyResult<()> {
    let status = if task.getattr("shutdown")?.is_truthy()? {
        "error"
    } else {
        "stopped"
    };
    let thought = task.call_method0("thought_out")?;
    let metrics = task.call_method0("metrics")?;
    let mut content = task.getattr("content")?;
    if task.getattr("shutdown")?.is_truthy()? {
        content = content.add(interrupted)?;
    }
    let args = (
        task.getattr("message_id")?,
        task.getattr("chat_id")?,
        content,
        status,
        thought.get_item(0)?,
        thought.get_item(1)?,
    );
    if finish.call(args, Some(metrics.cast()?))?.is_truthy()? {
        task.call_method1(
            "put",
            (
                "done",
                ended.call1((status, thought.get_item(1)?, metrics))?,
            ),
        )?;
    }
    Ok(())
}

#[pyfunction]
pub(super) fn dialog_gateway_status<'py>(
    task: &Obj<'py>,
    response: &Obj<'py>,
    routed: bool,
    silent: bool,
    part: bool,
    send_usage: bool,
    handlers: Handlers<'py>,
) -> PyResult<&'static str> {
    let (refusal, forget, failure, usage_refused) = handlers;
    let status = response.getattr("status_code")?.extract::<i64>()?;
    if routed {
        let own = refusal.call1((response,))?;
        if !own.is_none() {
            if status == 404 && own.get_item(0)?.eq("chat")? {
                forget.call1((task.getattr("conn")?, "chat", task.getattr("chat_id")?))?;
                task.setattr("cleaner_chat", task.py().None())?;
            }
            return Ok("cleaner");
        }
        if !(silent || part) {
            task.call_method1("_cleaner_request", (response,))?;
        }
    }
    if status == 503
        && task.call_method0("_card_gateway")?.is_truthy()?
        && !failure.call1((response,))?.is_truthy()?
    {
        return Ok("busy");
    }
    if send_usage && usage_refused.call1((response,))?.is_truthy()? {
        return Ok("usage");
    }
    Ok(if status == 400 { "bad" } else { "other" })
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(dialog_usage_refused, m)?)?;
    m.add_function(wrap_pyfunction!(dialog_stream_offer, m)?)?;
    m.add_function(wrap_pyfunction!(dialog_stream_tools, m)?)?;
    m.add_function(wrap_pyfunction!(dialog_part_begin, m)?)?;
    m.add_function(wrap_pyfunction!(dialog_part_request, m)?)?;
    m.add_function(wrap_pyfunction!(dialog_part_decision, m)?)?;
    m.add_function(wrap_pyfunction!(dialog_cancelled_stream, m)?)?;
    m.add_function(wrap_pyfunction!(dialog_gateway_status, m)?)?;

    Ok(())
}
