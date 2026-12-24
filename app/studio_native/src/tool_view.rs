//! Представление шагов и карточек чата. Данные для модели остаются вне ответа страницы.
use crate::phrases::compact;
use crate::schema::{at, is, items};
use crate::text::trim;
use pyo3::prelude::*;
use pyo3::types::{PyBool, PyDict, PyList, PyString, PyTuple};
use std::fmt::Write;

type Value<'py> = Bound<'py, PyAny>;
type Dict<'py> = Bound<'py, PyDict>;

fn nonempty(v: &Value<'_>, limit: usize) -> Option<String> {
    if v.len().ok()? > limit {
        return None;
    }
    let s = trim(v.extract().ok()?);
    (!s.is_empty()).then(|| s.to_owned())
}

#[pyfunction]
pub fn todo_items<'py>(
    args: &Value<'py>,
    maximum: usize,
    length: usize,
    statuses: &Bound<'py, PyTuple>,
) -> PyResult<Option<Bound<'py, PyList>>> {
    let Some(rows) = at(args, &["items"])
        .and_then(|v| v.cast_into::<PyList>().ok())
        .filter(|v| v.len() <= maximum)
    else {
        return Ok(None);
    };
    let out = PyList::empty(args.py());
    for row in rows.iter() {
        let text = at(&row, &["text"]).and_then(|v| nonempty(&v, length));
        let status = at(&row, &["status"]).filter(|v| statuses.contains(v).unwrap_or_default());
        let (Some(text), Some(status)) = (text, status) else {
            return Ok(None);
        };
        out.append(obj!(args.py(),"text"=>text,"status"=>status))?;
    }
    Ok(Some(out))
}

#[pyfunction]
pub fn question_card<'py>(
    args: &Value<'py>,
    max_question: usize,
    count: usize,
    max_option: usize,
) -> PyResult<Option<Dict<'py>>> {
    let py = args.py();
    let Some(question) = at(args, &["question"]).and_then(|v| nonempty(&v, max_question)) else {
        return Ok(None);
    };
    let allow = match at(args, &["allow_text"]) {
        None => true,
        Some(v) if v.is_exact_instance_of::<PyBool>() => v.is_truthy()?,
        _ => return Ok(None),
    };
    let mut options = vec![];
    if let Some(raw) = at(args, &["options"]) {
        let Ok(list) = raw.cast::<PyList>() else {
            return Ok(None);
        };
        if list.len() > count {
            return Ok(None);
        }
        for v in list.iter() {
            let Some(label) = nonempty(&v, max_option) else {
                return Ok(None);
            };
            options.push(label);
        }
    }
    Ok(Some(
        obj!(py,"server"=>py.None(),"tool"=>"ask_user","arguments"=>PyList::empty(py),
        "question"=>question,"options"=>&options,"allow_text"=>allow||options.is_empty()),
    ))
}

#[pyfunction]
pub fn public_step<'py>(step: &Dict<'py>) -> PyResult<Dict<'py>> {
    let py = step.py();
    let out = step.copy()?;
    for key in ["text", "sid", "stamp", "files"] {
        if out.contains(key)? {
            out.del_item(key)?;
        }
    }
    if is(step, &["kind"], "part") && !step.contains("part")? {
        if let Some(text) = step
            .get_item("text")?
            .filter(|v| v.is_instance_of::<PyString>())
        {
            out.set_item("text", text)?;
        }
    }
    if let Some(files) = step
        .get_item("files")?
        .filter(|v| v.is_instance_of::<PyList>())
    {
        let entries = PyList::empty(py);
        for f in items(Some(files)) {
            let Ok(file) = f.cast::<PyDict>() else {
                continue;
            };
            let entry = PyDict::new(py);
            for k in ["name", "mime"] {
                if let Some(value) = file.get_item(k)? {
                    entry.set_item(k, value)?;
                } else {
                    entry.set_item(k, "")?;
                }
            }
            if file.contains("path")? {
                entry.set_item("has_path", true)?;
            }
            for k in ["project_media_id", "preview_kind"] {
                if let Some(value) = file
                    .get_item(k)?
                    .filter(|v| v.is_truthy().unwrap_or_default())
                {
                    entry.set_item(k, value)?;
                }
            }
            entries.append(entry)?;
        }
        out.set_item("files", entries)?;
    }
    Ok(out)
}

#[pyfunction]
pub fn web_asked<'py>(args: &Value<'py>, key: &str, limit: usize) -> PyResult<Dict<'py>> {
    let out = PyDict::new(args.py());
    if let Some(v) = at(args, &[key]) {
        if let Ok(s) = v.extract::<&str>() {
            let s = trim(s);
            if !s.is_empty() {
                out.set_item(key, s.chars().take(limit).collect::<String>())?;
            }
        }
    }
    Ok(out)
}

#[pyfunction]
pub fn web_label(args: &Value<'_>, key: &str, youtube: bool, limit: usize) -> String {
    let Some(s) = at(args, &[key])
        .and_then(|v| v.extract::<&str>().ok().map(compact))
        .filter(|s| !s.is_empty())
    else {
        return String::new();
    };
    let prefix = if youtube { "субтитры " } else { "" };
    prefix.chars().chain(s.chars()).take(limit).collect()
}

#[pyfunction]
pub fn tool_history(steps: &Value<'_>, text: &Value<'_>) -> PyResult<String> {
    let mut out = String::new();
    for step in steps.try_iter()? {
        let step = step?;
        let kind = step.get_item("kind")?;
        let value = text.call1((step,))?;
        write!(out, "<web kind=\"{kind}\">\n{value}\n</web>\n\n").unwrap();
    }
    Ok(out)
}
