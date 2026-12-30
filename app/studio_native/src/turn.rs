//! Подготовка контекста и текста навыка. Загрузка истории выполняется через переданный расчёт.
use crate::{
    context::estimate_tokens, dialogs::skill_mark, history::excerpt_candidates, text::trim,
};
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PySet, PyString};
type Value<'py> = Bound<'py, PyAny>;
type List<'py> = Bound<'py, PyList>;
type Dict<'py> = Bound<'py, PyDict>;

pub(super) fn json<'py>(v: &Value<'py>) -> PyResult<Value<'py>> {
    crate::agent_json::json_encode(v, false, true, false, None, None)
}

/// Запрос к модели: системное сообщение `system` первым.
#[pyfunction]
pub fn system_messages<'py>(system: &str, messages: &Value<'py>) -> PyResult<List<'py>> {
    let py = messages.py();
    let out = PyList::new(py, [obj!(py, "role" => "system", "content" => system)])?;
    for message in messages.try_iter()? {
        out.append(message?)?;
    }
    Ok(out)
}

#[pyfunction]
pub fn spec_tokens(specs: &Value<'_>, ratio: f64) -> PyResult<usize> {
    if !specs.is_truthy()? {
        return Ok(0);
    }
    if ratio <= 0. {
        return Err(PyValueError::new_err("ratio"));
    }
    Ok((json(specs)?.len()? as f64 / ratio).ceil() as usize)
}

#[pyfunction]
pub fn excerpt_plan<'py>(
    docs: &List<'py>,
    system: &str,
    budget: Option<i64>,
    guess: &Value<'py>,
    ratio: f64,
    extra: i64,
    inline: i64,
) -> PyResult<(Bound<'py, PySet>, Value<'py>)> {
    choose_excerpts(
        docs,
        system,
        budget,
        |cut| guess.call1((cut,)),
        ratio,
        extra,
        inline,
    )
}

pub(super) fn choose_excerpts<'py>(
    docs: &List<'py>,
    system: &str,
    budget: Option<i64>,
    guess: impl Fn(&Bound<'py, PySet>) -> PyResult<Value<'py>>,
    ratio: f64,
    extra: i64,
    inline: i64,
) -> PyResult<(Bound<'py, PySet>, Value<'py>)> {
    let py = docs.py();
    let candidates = excerpt_candidates(docs, budget.map_or(inline, |n| inline.min(n)), ratio)?;
    let cut = PySet::empty(py)?;
    let Some(budget) = budget else {
        for id in candidates {
            cut.add(id)?;
        }
        let messages = guess(&cut)?;
        return Ok((cut, messages));
    };
    let mut messages = guess(&cut)?;
    for id in candidates {
        let wrapped = system_messages(system, &messages)?;
        let tokens = estimate_tokens(py, &wrapped, ratio)?;
        if tokens as i128 + extra as i128 <= budget as i128 {
            break;
        }
        cut.add(id)?;
        messages = guess(&cut)?;
    }
    Ok((cut, messages))
}

#[pyfunction]
pub fn skill_text(head: &str, text: &str) -> String {
    if trim(text).is_empty() {
        head.into()
    } else {
        format!("{head}\n\n{text}")
    }
}

#[pyfunction]
pub fn skill_message<'py>(
    text: &str,
    found: &Value<'py>,
    edit: &Value<'py>,
) -> PyResult<Option<(String, Value<'py>)>> {
    let py = found.py();
    let (head, mark) = if !found.is_none() {
        let head = found.get_item("text")?;
        let mark = obj!(py, "name" => found.get_item("name")?, "chars" => head.len()?,
            "parts" => found.get_item("parts")?);
        (head.extract::<String>()?, mark)
    } else {
        if edit.is_none() {
            return Ok(None);
        }
        let Some(mark) = skill_mark(&edit.get_item("skill")?)? else {
            return Ok(None);
        };
        let count = mark
            .as_any()
            .get_item("chars")?
            .extract::<usize>()
            .unwrap_or(usize::MAX);
        (
            edit.get_item("content")?
                .extract::<&str>()?
                .chars()
                .take(count)
                .collect(),
            mark,
        )
    };
    Ok(Some((skill_text(&head, text), json(&mark)?)))
}

#[pyfunction]
pub fn chat_layer(
    pages: Vec<(Bound<'_, PyString>, bool)>,
    limit: usize,
) -> PyResult<(usize, String)> {
    let wanted = pages.iter().filter(|(_, scan)| *scan).count();
    if wanted > 0 {
        return Ok((wanted, String::new()));
    }
    let mut text = String::new();
    let mut count = 0;
    for (layer, _) in pages {
        let n = layer.len()?;
        if n == 0 {
            continue;
        }
        count += n + if text.is_empty() { 0 } else { 2 };
        if count > limit {
            return Err(PyValueError::new_err("long"));
        }
        if !text.is_empty() {
            text.push_str("\n\n");
        }
        text.push_str(layer.to_str()?);
    }
    Ok((0, text))
}

#[pyfunction]
pub fn knowledge_spec<'py>(
    base: &Dict<'py>,
    bases: &Value<'py>,
    instructions: &Value<'py>,
) -> PyResult<Dict<'py>> {
    let mut names = vec![];
    for item in bases.try_iter()? {
        let item = item?;
        names.push(format!(
            "{} — {}",
            item.get_item("id")?,
            item.get_item("name")?
        ));
    }
    if names.is_empty() {
        return Ok(base.clone());
    }
    let spec = base
        .py()
        .import("copy")?
        .call_method1("deepcopy", (base,))?
        .cast_into::<PyDict>()?;
    let function = spec.as_any().get_item("function")?;
    let mut desc = format!(
        "{} Базы: {}.",
        function.get_item("description")?,
        names.join("; ")
    );
    if instructions.is_truthy()? {
        desc.push('\n');
        desc.push_str(instructions.extract::<&str>()?);
    }
    function.set_item("description", desc)?;
    Ok(spec)
}
