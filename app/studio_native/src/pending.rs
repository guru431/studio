//! Публичные шаги при ожидании решения и повторном открытии истории.
use crate::turn::json;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PySlice, PyString};
type Value<'py> = Bound<'py, PyAny>;
type Dict<'py> = Bound<'py, PyDict>;
type List<'py> = Bound<'py, PyList>;

#[pyfunction]
pub fn pending_arguments<'py>(args: &Dict<'py>, rows: usize, limit: isize) -> PyResult<List<'py>> {
    let py = args.py();
    let slice = PySlice::new(py, 0, limit, 1);
    let out = PyList::empty(py);
    for (key, value) in args.iter().take(rows) {
        let s = if value.is_instance_of::<PyString>() {
            value
        } else {
            json(&value)?
        };
        out.append(PyList::new(
            py,
            [key.str()?.get_item(&slice)?, s.get_item(&slice)?],
        )?)?;
    }
    Ok(out)
}

#[pyfunction]
pub fn question_step<'py>(
    view: &Value<'py>,
    answer: &Value<'py>,
    note: &Value<'py>,
    waiting: bool,
) -> PyResult<Dict<'py>> {
    let py = view.py();
    let q = view.get_item("question")?;
    let result = obj!(py, "question" => &q, "answer" => answer);
    if !note.is_none() {
        result.set_item("note", note)?;
    }
    let out = obj!(py, "kind" => "ask", "question" => q, "text" => json(&result)?);
    if waiting {
        out.set_item("waiting", true)?;
    }
    Ok(out)
}

#[pyfunction]
pub fn pending_step<'py>(
    view: &Value<'py>,
    waiting: bool,
    memory: &str,
    words: &Bound<'py, PyString>,
) -> PyResult<Dict<'py>> {
    let py = view.py();
    let out = if view.contains("memory_text")? {
        obj!(py, "kind" => "memory", "action" => "save", "text" => memory)
    } else {
        let tool = view.get_item("tool")?;
        let text = if waiting {
            let args = py
                .get_type::<PyDict>()
                .call1((view.get_item("arguments")?,))?;
            words.call_method1("format", (&tool, json(&args)?))?
        } else {
            words.clone().into_any()
        };
        obj!(py, "kind" => "mcp", "server" => view.get_item("server")?, "tool" => tool, "text" => text)
    };
    out.set_item(if waiting { "waiting" } else { "refused" }, true)?;
    Ok(out)
}

#[pyfunction]
pub fn expire_steps<'py>(steps: &List<'py>) -> PyResult<Option<List<'py>>> {
    let out = PyList::empty(steps.py());
    let mut changed = false;
    for step in steps {
        let step = step.cast_into::<PyDict>()?;
        if step
            .get_item("waiting")?
            .is_some_and(|v| v.is_truthy().unwrap_or(false))
        {
            changed = true;
            let stored = step.copy()?;
            stored.del_item("waiting")?;
            if matches!(
                step.as_any().get_item("kind")?.extract::<&str>()?,
                "mcp" | "memory"
            ) {
                stored.set_item("refused", true)?;
            }
            out.append(stored)?;
        } else {
            out.append(step)?;
        }
    }
    Ok(changed.then_some(out))
}
