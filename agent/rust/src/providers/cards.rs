//! Вопросы и подтверждения. Подпись из старой страницы пригодна только при однозначном выборе.
use super::*;
use pyo3::types::{PyBool, PySet};

fn invalid(py: Python<'_>) -> PyErr {
    crate::values::refused(py, "invalid", "")
}

fn label<'py>(choice: &Dict<'py>) -> PyResult<Obj<'py>> {
    Ok(first([choice.field("title")?], choice.field("const")?)?
        .str()?
        .into_any())
}

fn options<'py>(schema: &Dict<'py>) -> PyResult<List<'py>> {
    let choices = schema.array("oneOf")?;
    if !choices.is_empty() {
        return Ok(choices);
    }
    let choices = PyList::empty(schema.py());
    for value in schema.array("enum")?.iter() {
        choices.append(row!(schema.py(),"const"=>&value,"title"=>value.str()?))?;
    }
    Ok(choices)
}

#[pyfunction]
fn acp_form<'py>(params: &Dict<'py>) -> PyResult<(List<'py>, Dict<'py>)> {
    let py = params.py();
    let questions = PyList::empty(py);
    let fields = PyDict::new(py);
    for (key, schema) in params
        .object("requestedSchema")?
        .object("properties")?
        .iter()
    {
        if key.call_method1("endswith", ("_custom",))?.is_truthy()? {
            continue;
        }
        let schema = schema.cast::<PyDict>()?;
        let title = first([schema.field("title")?], key.clone())?;
        let multi = schema.field("type")?.eq("array")?;
        let choices = if multi {
            options(&schema.object("items")?)?
        } else {
            options(schema)?
        };
        let variants = PyList::empty(py);
        for (i, option) in choices.iter().enumerate() {
            let option = option.cast::<PyDict>()?;
            variants.append(row!(py,"id"=>format!("option-{i}"),"label"=>label(option)?,
                "description"=>option.get_or("description","")?))?;
        }
        let field = row!(py,"label"=>&title,"schema"=>schema,"choices"=>choices,"multi"=>multi);
        fields.set_item(&key, field)?;
        let question = row!(py,"id"=>key,"question"=>title,"header"=>py.None(),"multi"=>multi,"options"=>variants);
        if schema.field("x-studio-editor")?.is(PyBool::new(py, true)) {
            question.set_item("editor", true)?;
            question.set_item(
                "prefill",
                prefix(&default_text(&schema.field("default")?, "")?, 2000)?,
            )?;
        }
        questions.append(question)?;
    }
    Ok((questions, fields))
}

fn answer<'py>(
    answers: &Dict<'py>,
    key: &Obj<'py>,
    text: &Obj<'py>,
    rows: &List<'py>,
    source: &str,
) -> PyResult<Obj<'py>> {
    if let Some(value) = answers.get_item(key)?.filter(|v| !v.is_none()) {
        return Ok(value);
    }
    let mut count = 0;
    for row in rows.iter() {
        if row.get_item(source)?.eq(text)? {
            count += 1;
        }
    }
    if count != 1 {
        return Err(invalid(key.py()));
    }
    answers.get_item(text)?.ok_or_else(|| invalid(key.py()))
}

// Массив содержит идентификаторы вариантов, строка "option-0" остаётся текстом.
fn selected<'py>(ids: &List<'py>, choices: &List<'py>, multi: bool) -> PyResult<Obj<'py>> {
    let py = ids.py();
    if !(1..=100).contains(&ids.len()) || (!multi && ids.len() != 1) {
        return Err(invalid(py));
    }
    let by_id = PyDict::new(py);
    for (i, choice) in choices.iter().enumerate() {
        by_id.set_item(
            format!("option-{i}"),
            choice.cast::<PyDict>()?.field("const")?,
        )?;
    }
    let seen = PySet::empty(py)?;
    let values = PyList::empty(py);
    for id in ids.iter() {
        if !id.is_instance_of::<PyString>() || seen.contains(&id)? {
            return Err(invalid(py));
        }
        values.append(by_id.get_item(&id)?.ok_or_else(|| invalid(py))?)?;
        seen.add(id)?;
    }
    if multi {
        Ok(values.into_any())
    } else {
        values.get_item(0)
    }
}

fn by_label<'py>(choices: &List<'py>, value: &Obj<'py>, multi: bool) -> PyResult<Option<Obj<'py>>> {
    let py = choices.py();
    let labels = PyDict::new(py);
    for choice in choices.iter() {
        let choice = choice.cast::<PyDict>()?;
        let values = labels.call_method1("setdefault", (label(choice)?, PyList::empty(py)))?;
        values.call_method1("append", (choice.field("const")?,))?;
    }
    let unique = |key: &Obj<'py>| -> PyResult<Obj<'py>> {
        let options = labels.get_item(key)?.ok_or_else(|| invalid(py))?;
        if options.len()? != 1 {
            return Err(invalid(py));
        }
        options.get_item(0)
    };
    let whole = labels.contains(value)?;
    if !multi {
        return whole.then(|| unique(value)).transpose();
    }
    let parts = value
        .call_method1("split", (", ",))?
        .cast_into::<PyList>()?;
    let mut split = parts.len() > 1;
    for part in parts.iter() {
        if !labels.contains(part)? {
            split = false;
            break;
        }
    }
    // Запятая может быть как частью подписи, так и разделителем. Не угадываем.
    if split == whole {
        return Err(invalid(py));
    }
    let out = PyList::empty(py);
    if whole {
        out.append(unique(value)?)?;
    } else {
        for part in parts.iter() {
            out.append(unique(&part)?)?;
        }
    }
    Ok(Some(out.into_any()))
}

fn scalar<'py>(schema: &Dict<'py>, value: Obj<'py>) -> PyResult<Obj<'py>> {
    let py = value.py();
    let kind = schema.tag("type")?;
    match kind.as_str() {
        "integer" | "number" => {
            let ctor = if kind == "integer" { "int" } else { "float" };
            let result = py
                .import("builtins")?
                .call_method1(ctor, (value,))
                .map_err(|_| invalid(py))?;
            if kind == "number" && !result.extract::<f64>()?.is_finite() {
                return Err(invalid(py));
            }
            Ok(result)
        }
        "boolean" => {
            let lower = value.call_method0("lower")?;
            let yes = lower.eq("true")?;
            if !yes && !lower.eq("false")? {
                return Err(invalid(py));
            }
            Ok(PyBool::new(py, yes).to_owned().into_any())
        }
        _ => Ok(value),
    }
}

fn form_content<'py>(frame: &Dict<'py>, answers: &Dict<'py>) -> PyResult<Dict<'py>> {
    let py = frame.py();
    let fields = frame.as_any().get_item("_fields")?.cast_into::<PyDict>()?;
    let rows = fields.values();
    let properties = frame
        .object("params")?
        .object("requestedSchema")?
        .object("properties")?;
    let content = PyDict::new(py);
    for (key, field) in fields.iter() {
        let field = field.cast::<PyDict>()?;
        let value = answer(answers, &key, &field.field("label")?, &rows, "label")?;
        let choices = field.array("choices")?;
        let multi = field.field("multi")?.is_truthy()?;
        if let Ok(ids) = value.cast::<PyList>() {
            content.set_item(key, selected(ids, &choices, multi)?)?;
            continue;
        }
        let schema = field.object("schema")?;
        if !value.is_instance_of::<PyString>()
            || value.len()? > 2000
            || (!value.is_truthy()? && !schema.field("x-studio-editor")?.is(PyBool::new(py, true)))
        {
            return Err(invalid(py));
        }
        if let Some(choice) = by_label(&choices, &value, multi)? {
            content.set_item(key, choice)?;
        } else if !choices.is_empty() {
            let custom = key.add("_custom")?;
            if !properties.contains(&custom)? {
                return Err(invalid(py));
            }
            content.set_item(custom, value)?;
        } else {
            content.set_item(key, scalar(&schema, value)?)?;
        }
    }
    Ok(content)
}

#[pyfunction]
fn acp_answer<'py>(
    frame: &Dict<'py>,
    event: &Dict<'py>,
    decision: &str,
    answers: &Obj<'py>,
) -> PyResult<Dict<'py>> {
    let py = frame.py();
    if event.field("kind")?.eq("question")? {
        if decision == "deny" {
            return Ok(row!(py,"action"=>"decline"));
        }
        if decision != "allow" {
            return Err(invalid(py));
        }
        let answers = answers.cast::<PyDict>().map_err(|_| invalid(py))?;
        return Ok(row!(py,"action"=>"accept","content"=>form_content(frame,answers)?));
    }
    if !answers.is_none() {
        return Err(invalid(py));
    }
    let kind = match decision {
        "allow" => "allow_once",
        "always" => "allow_always",
        "deny" => "reject_once",
        _ => return Err(invalid(py)),
    };
    for option in frame.object("params")?.array("options")?.iter() {
        if option.cast::<PyDict>()?.field("kind")?.eq(kind)? {
            let outcome = row!(py,"outcome"=>"selected","optionId"=>option.get_item("optionId")?);
            return Ok(row!(py,"outcome"=>outcome));
        }
    }
    if decision != "deny" {
        return Err(invalid(py));
    }
    Ok(row!(py,"outcome"=>row!(py,"outcome"=>"cancelled")))
}

#[pyfunction]
fn codex_questions<'py>(params: &Dict<'py>) -> PyResult<Option<List<'py>>> {
    let py = params.py();
    let seen = PySet::empty(py)?;
    let questions = PyList::empty(py);
    for q in params.array("questions")?.iter() {
        let Ok(q) = q.cast::<PyDict>() else {
            return Ok(None);
        };
        let id = q.field("id")?;
        let question = q.field("question")?;
        if !id.is_instance_of::<PyString>()
            || !(1..=200).contains(&id.len()?)
            || seen.contains(&id)?
            || !question.is_instance_of::<PyString>()
            || !question.is_truthy()?
        {
            return Ok(None);
        }
        seen.add(&id)?;
        let options = first([q.field("options")?], PyList::empty(py).into_any())?;
        questions.append(
            row!(py,"id"=>id,"question"=>question,"header"=>q.field("header")?,
            "multi"=>false,"options"=>options),
        )?;
    }
    Ok((!questions.is_empty()).then_some(questions))
}

#[pyfunction]
fn codex_approval<'py>(
    method: &str,
    params: &Dict<'py>,
    steps: &List<'py>,
    rid: &str,
) -> PyResult<Option<Obj<'py>>> {
    let py = params.py();
    let tool = match method {
        "item/commandExecution/requestApproval" => "Shell",
        "item/fileChange/requestApproval" => "Edit",
        "item/permissions/requestApproval" => "Permissions",
        _ => return Ok(None),
    };
    let data = params.copy()?;
    for key in ["threadId", "turnId", "itemId"] {
        data.call_method1("pop", (key, py.None()))?;
    }
    if tool == "Edit" {
        let id = params.field("itemId")?;
        for step in steps.iter() {
            if step.get_item("id")?.eq(&id)? {
                data.call_method1("update", (step.get_item("input")?,))?;
                break;
            }
        }
    }
    let allowed = params.field("availableDecisions")?;
    let always =
        tool != "Permissions" && (allowed.is_none() || allowed.contains("acceptForSession")?);
    Ok(Some(
        crate::values::agent_module(py, "events")?
            .call_method1("ask_event", (rid, tool, data, always))?,
    ))
}

#[pyfunction]
fn codex_answer<'py>(
    frame: &Dict<'py>,
    event: &Dict<'py>,
    decision: &str,
    answers: &Obj<'py>,
) -> PyResult<Dict<'py>> {
    let py = frame.py();
    let params = frame.object("params")?;
    if event.field("kind")?.eq("question")? {
        if decision != "allow" {
            return Err(invalid(py));
        }
        let answers = answers.cast::<PyDict>().map_err(|_| invalid(py))?;
        let questions = params
            .as_any()
            .get_item("questions")?
            .cast_into::<PyList>()?;
        let result = PyDict::new(py);
        for q in questions.iter() {
            let id = q.get_item("id")?;
            let value = answer(
                answers,
                &id,
                &q.get_item("question")?,
                &questions,
                "question",
            )?;
            if !value.is_instance_of::<PyString>() || !(1..=2000).contains(&value.len()?) {
                return Err(invalid(py));
            }
            result.set_item(id, row!(py,"answers"=>vec![value]))?;
        }
        return Ok(row!(py,"answers"=>result));
    }
    if !answers.is_none() || (decision == "always" && !event.field("always")?.is_truthy()?) {
        return Err(invalid(py));
    }
    if frame
        .field("method")?
        .eq("item/permissions/requestApproval")?
    {
        let permissions = if decision == "allow" {
            params.as_any().get_item("permissions")?
        } else {
            PyDict::new(py).into_any()
        };
        return Ok(row!(py,"permissions"=>permissions,"scope"=>"turn"));
    }
    let result = match decision {
        "allow" => "accept",
        "always" => "acceptForSession",
        "deny" => "decline",
        _ => return Err(invalid(py)),
    };
    Ok(row!(py,"decision"=>result))
}

pub(super) fn register(module: &Bound<'_, PyModule>) -> PyResult<()> {
    expose!(
        module,
        acp_form,
        acp_answer,
        codex_questions,
        codex_approval,
        codex_answer
    )
}
