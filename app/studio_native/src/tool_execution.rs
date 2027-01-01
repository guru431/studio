//! Продолжение запроса, допуск вызовов инструментов и результаты отдельных частей.
use crate::conversation::resumed_calls;
use crate::text::word;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PySet, PySlice, PyString};

type Value<'py> = Bound<'py, PyAny>;
type Dict<'py> = Bound<'py, PyDict>;
type List<'py> = Bound<'py, PyList>;
type Words<'py> = (Value<'py>, Value<'py>, Value<'py>);

#[pyfunction]
pub(crate) fn turn_call_guard<'py>(
    task: &Value<'py>,
    call: &Value<'py>,
    key: &Value<'py>,
    kind: &Value<'py>,
    address: (Value<'py>, Value<'py>),
    kinds: &Dict<'py>,
    labels: Words<'py>,
) -> PyResult<Option<Dict<'py>>> {
    let py = task.py();
    let (gone, refused, confirmation) = labels;
    for pair in task.getattr("gone")?.try_iter()? {
        let pair = pair?;
        // Совпадение id из ответа модели не переносит согласие на следующий вызов.
        if pair.get_item(0)?.is(call) {
            let target = pair.get_item(1)?;
            return Ok(Some(
                obj!(py,"kind"=>"mcp","server"=>target.get_item(0)?,"tool"=>target.get_item(1)?,"error"=>gone),
            ));
        }
    }
    let name = call.getattr("name")?;
    let mcp = task.getattr("mcp")?;
    let remote = if mcp.is_truthy()? {
        mcp.getattr("calls")?.cast::<PyDict>()?.get_item(&name)?
    } else {
        None
    };
    if task.getattr("seen")?.contains(key)? && !task.call_method1("_polls", (call,))?.is_truthy()? {
        let tool = if let Some(spec) = remote {
            spec.get_item(1)?
        } else {
            name
        };
        return Ok(Some(obj!(py,"kind"=>"duplicate","tool"=>tool)));
    }
    let blocked = |spec: &Value<'py>, words: &Value<'py>| -> PyResult<Dict<'py>> {
        Ok(
            obj!(py,"kind"=>"mcp","server"=>spec.get_item(2)?,"tool"=>spec.get_item(1)?,"error"=>words),
        )
    };
    if task.getattr("protected")?.is_truthy()? {
        let raw = call.getattr("arguments")?;
        let args = address.0.call1((&raw,))?;
        let args = if args.is_truthy()? { args } else { raw };
        if address.1.call1((args,))?.is_truthy()? {
            if let Some(spec) = &remote {
                return Ok(Some(blocked(spec, &refused)?));
            }
            let label = kinds.get_item(&name)?.unwrap_or_else(|| kind.clone());
            return Ok(Some(obj!(py,"kind"=>label,"error"=>refused)));
        }
    }
    if !task.getattr("part")?.is_none() {
        if let Some(spec) = &remote {
            let hint = mcp.call_method1("confirm_hint", (name,))?;
            if hint.is_truthy()? && !hint.call_method1("get", ("confirm",))?.is_none() {
                return Ok(Some(blocked(spec, &confirmation)?));
            }
        }
    }
    Ok(None)
}

#[pyfunction]
pub(super) fn turn_confirm_view<'py>(
    server: &Value<'py>,
    tool: &Value<'py>,
    arguments: &Value<'py>,
    hint: &Value<'py>,
) -> PyResult<Dict<'py>> {
    let py = server.py();
    Ok(
        obj!(py,"server"=>server,"tool"=>tool,"arguments"=>arguments,
        "question"=>hint.get_item("confirm")?.get_item("message")?,"options"=>PyList::empty(py),"allow_text"=>false),
    )
}

#[pyfunction]
pub(super) fn turn_fit_builtin<'py>(
    name: &str,
    step: &Dict<'py>,
    fit: &Value<'py>,
) -> PyResult<Dict<'py>> {
    let kind = step.as_any().get_item("kind")?;
    let table = kind.eq("table")?;
    if !(table
        || kind.eq("knowledge")?
        || matches!(name, "list_files" | "list_jobs" | "job_status"))
    {
        return Ok(step.clone());
    }
    let fitted = fit.call1((step,))?.cast_into::<PyDict>()?;
    if table
        && !fitted.contains("error")?
        && !fitted
            .as_any()
            .call_method1("get", ("text",))?
            .eq(step.as_any().call_method1("get", ("text",))?)?
    {
        return Ok(
            obj!(step.py(),"kind"=>"table","error"=>"Сводка не помещается в контекст. Сузьте фильтр или число групп."),
        );
    }
    Ok(fitted)
}

#[pyfunction]
pub(super) fn turn_record_call<'py>(
    step: &Dict<'py>,
    seen: &Bound<'py, PySet>,
    key: &Value<'py>,
) -> PyResult<Value<'py>> {
    if !step.contains("error")? {
        let kind = step.as_any().get_item("kind")?;
        if !kind.eq("duplicate")? && !kind.eq("mcp")? {
            seen.add(key)?;
        }
    }
    step.as_any()
        .call_method1("pop", ("images", step.py().None()))
}

#[pyfunction]
pub(super) fn turn_image_name(step: &Dict<'_>) -> PyResult<String> {
    let name = step.as_any().call_method1("get", ("tool",))?;
    if !name.is_truthy()? {
        return Ok("mcp".to_owned());
    }
    Ok(name
        .str()?
        .to_str()?
        .chars()
        .take(60)
        .map(|c| {
            if word(c) || matches!(c, '.' | '-') {
                c
            } else {
                '_'
            }
        })
        .collect())
}

#[pyfunction]
pub(super) fn turn_resume_state(task: &Value<'_>, resume: &Dict<'_>) -> PyResult<()> {
    let py = task.py();
    let data = resume.as_any();
    task.setattr("rounds", data.get_item("rounds")?)?;
    task.setattr(
        "seen",
        py.get_type::<PySet>().call1((data.get_item("seen")?,))?,
    )?;
    task.setattr("parts", data.call_method1("get", ("parts", 0))?)?;
    task.setattr(
        "part_round",
        data.call_method1("get", ("part_round", false))?,
    )?;
    let images = data.call_method1("get", ("images",))?;
    let images = if images.is_truthy()? {
        py.get_type::<PyList>().call1((images,))?
    } else {
        PyList::empty(py).into_any()
    };
    task.setattr("round_images", images)
}

#[pyfunction]
pub(super) fn turn_resume_tools<'py>(
    task: &Value<'py>,
    resume: &Dict<'py>,
    available: &Dict<'py>,
    call_type: &Value<'py>,
) -> PyResult<List<'py>> {
    let calls = PyList::empty(task.py());
    let missing = task.getattr("gone")?;
    for entry in resumed_calls(resume, available)? {
        let call = call_type.call1((entry.get_item(0)?, entry.get_item(1)?, entry.get_item(2)?))?;
        let gone = entry.get_item(3)?;
        if !gone.is_none() {
            missing.cast::<PyList>()?.append((&call, gone))?;
        }
        calls.append(call)?;
    }
    if resume.as_any().get_item("action")?.eq("run")? {
        let first = calls.get_item(0)?;
        let name = resume.as_any().get_item("call")?.get_item("name")?;
        let targets = resume.as_any().get_item("targets")?;
        let target = targets.cast::<PyDict>()?.get_item(name)?;
        let mut contract = None;
        if let Some(target) = target {
            if target.len()? > 3 {
                contract = Some(target.get_item(3)?);
            }
        }
        task.setattr("confirmed", first)?;
        task.setattr("confirmed_contract", contract)?;
    }
    Ok(calls)
}

#[pyfunction]
pub(super) fn turn_parts_extend(task: &Value<'_>, total: f64, ordinary: f64) -> PyResult<()> {
    if !task.getattr("long")?.is_truthy()? {
        task.setattr("long", true)?;
        let deadline = task.getattr("deadline")?.extract::<f64>()?;
        if deadline.is_finite() {
            task.setattr("deadline", deadline + (total - ordinary))?;
        }
    }
    Ok(())
}

#[pyfunction]
pub(super) fn turn_part_start<'py>(
    task: &Value<'py>,
    title: &Value<'py>,
    total: f64,
    ordinary: f64,
) -> PyResult<(Dict<'py>, Dict<'py>, Dict<'py>)> {
    let py = task.py();
    let n = task.getattr("parts")?.add(1)?;
    task.setattr("parts", &n)?;
    task.setattr("part_round", true)?;
    turn_parts_extend(task, total, ordinary)?;
    let step = obj!(py,"kind"=>"part","n"=>&n,"title"=>title,"state"=>"running","ms"=>0,"text"=>"");
    let tool = obj!(py,"kind"=>"part","label"=>title);
    let event = obj!(py,"n"=>n,"title"=>title,"state"=>"running");
    Ok((step, tool, event))
}

#[pyfunction]
pub(super) fn turn_part_result<'py>(
    text: &Value<'py>,
    error: &Value<'py>,
    maximum: isize,
    empty: &Value<'py>,
    fit: &Value<'py>,
) -> PyResult<(Value<'py>, Value<'py>)> {
    let py = text.py();
    let result = text
        .call_method0("strip")?
        .get_item(PySlice::new(py, 0, maximum, 1))?;
    if !error.is_none() {
        return Ok((error.clone(), result));
    }
    if !result.is_truthy()? {
        return Ok((empty.clone(), result));
    }
    let fitted = fit.call1((obj!(py,"kind"=>"part","text"=>result),))?;
    Ok((
        fitted.call_method1("get", ("error",))?,
        fitted.call_method1("get", ("text", ""))?,
    ))
}

#[pyfunction]
pub(super) fn turn_part_finish<'py>(
    step: &Dict<'py>,
    result: &Value<'py>,
    error: &Value<'py>,
    seconds: f64,
) -> PyResult<Dict<'py>> {
    let state = if error.is_none() { "done" } else { "error" };
    let ms = step
        .py()
        .import("builtins")?
        .call_method1("round", (seconds * 1000.,))?;
    step.set_item("ms", &ms)?;
    step.set_item("state", state)?;
    if error.is_none() {
        step.set_item("text", result)?;
    } else {
        step.set_item("error", error)?;
    }
    Ok(
        obj!(step.py(),"n"=>step.as_any().get_item("n")?,"title"=>step.as_any().get_item("title")?,"state"=>state,"ms"=>ms),
    )
}

#[pyfunction]
pub(super) fn turn_part_error<'py>(
    parsed: &Value<'py>,
    task: &Value<'py>,
    maximum: &Value<'py>,
    errors: Words<'py>,
) -> PyResult<Option<Value<'py>>> {
    if parsed.is_none() {
        return Ok(Some(errors.0));
    }
    if task.getattr("part_round")?.is_truthy()? {
        return Ok(Some(errors.1));
    }
    if task.getattr("parts")?.ge(maximum)? {
        return Ok(Some(errors.2.call_method1("format", (maximum,))?));
    }
    Ok(None)
}

#[pyfunction]
pub(super) fn turn_memory_text<'py>(
    args: &Dict<'py>,
    maximum: usize,
) -> PyResult<Option<Value<'py>>> {
    if let Some(value) = args
        .get_item("text")?
        .filter(|v| v.is_instance_of::<PyString>())
    {
        let n = value.call_method0("strip")?.len()?;
        if n > 0 && n <= maximum {
            return Ok(Some(value));
        }
    }
    Ok(None)
}

#[pyfunction]
pub(super) fn turn_memory_refusal<'py>(
    empty: bool,
    absent: &Value<'py>,
    missing: &Value<'py>,
) -> PyResult<Dict<'py>> {
    let (note, text) = if empty {
        (
            absent,
            format!("{absent} Сообщи, что удалять нечего, и не повторяй вызов."),
        )
    } else {
        (
            missing,
            format!(
                "{missing} Повтори вызов только с точным номером нужной записи из блока памяти. Если нужной записи там нет, сообщи, что ничего не удалено."
            ),
        )
    };
    Ok(obj!(note.py(),"kind"=>"memory","action"=>"forget","note"=>note,"text"=>text))
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(turn_call_guard, m)?)?;
    m.add_function(wrap_pyfunction!(turn_confirm_view, m)?)?;
    m.add_function(wrap_pyfunction!(turn_fit_builtin, m)?)?;
    m.add_function(wrap_pyfunction!(turn_record_call, m)?)?;
    m.add_function(wrap_pyfunction!(turn_image_name, m)?)?;
    m.add_function(wrap_pyfunction!(turn_resume_state, m)?)?;
    m.add_function(wrap_pyfunction!(turn_resume_tools, m)?)?;
    m.add_function(wrap_pyfunction!(turn_parts_extend, m)?)?;
    m.add_function(wrap_pyfunction!(turn_part_start, m)?)?;
    m.add_function(wrap_pyfunction!(turn_part_result, m)?)?;
    m.add_function(wrap_pyfunction!(turn_part_finish, m)?)?;
    m.add_function(wrap_pyfunction!(turn_part_error, m)?)?;
    m.add_function(wrap_pyfunction!(turn_memory_text, m)?)?;
    m.add_function(wrap_pyfunction!(turn_memory_refusal, m)?)?;
    Ok(())
}
