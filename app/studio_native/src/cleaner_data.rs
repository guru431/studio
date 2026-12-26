//! Запросы, события и представление результатов Cleaner.
use crate::schema::{at, is};
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PySlice, PyString};

type Value<'py> = Bound<'py, PyAny>;
type Dict<'py> = Bound<'py, PyDict>;

#[pyfunction]
pub fn cleaner_text_messages(messages: &Value<'_>) -> PyResult<bool> {
    for msg in messages.try_iter()? {
        if !msg?
            .call_method1("get", ("content",))?
            .is_instance_of::<PyString>()
        {
            return Ok(false);
        }
    }
    Ok(true)
}

#[pyfunction]
pub fn cleaner_payload<'py>(
    model: &Value<'py>,
    messages: &Value<'py>,
    rules: &Value<'py>,
    local: bool,
) -> PyResult<Dict<'py>> {
    let py = messages.py();
    if local {
        return Ok(obj!(py, "messages" => messages));
    }
    let rules = py.get_type::<PyList>().call1((rules,))?;
    Ok(obj!(py, "model" => model, "messages" => messages, "rules" => rules))
}

#[pyfunction]
pub fn cleaner_preview_fields<'py>(shown: &Dict<'py>, local: bool) -> PyResult<Dict<'py>> {
    if !at(shown, &["messages"]).is_some_and(|v| v.is_instance_of::<PyList>()) {
        return Err(PyValueError::new_err(
            "Cleaner вернул неверный предпросмотр",
        ));
    }
    if local
        && !["model", "url"].iter().all(|key| {
            at(shown, &["destination", key]).is_some_and(|v| v.is_instance_of::<PyString>())
        })
    {
        return Err(PyValueError::new_err(
            "Cleaner не показал назначение локального запроса",
        ));
    }
    let fields = PyDict::new(shown.py());
    for key in [
        "messages",
        "counts",
        "deliverable",
        "blocked",
        "leaks",
        "replacements",
        "destination",
        "route",
    ] {
        fields.set_item(key, shown.get_item(key)?)?;
    }
    Ok(fields)
}

#[pyfunction]
pub fn cleaner_event<'py>(
    kind: &Value<'py>,
    line: &Bound<'py, PyString>,
    maximum: usize,
) -> PyResult<(Value<'py>, Option<Dict<'py>>)> {
    let py = line.py();
    let len = line.len()?;
    if len > maximum {
        return Err(PyValueError::new_err("Ответ Cleaner слишком длинный"));
    }
    let tail = |start| line.get_item(PySlice::new(py, start, len as isize, 1));
    if line.call_method1("startswith", ("event: ",))?.is_truthy()? {
        return Ok((tail(7)?, None));
    }
    if !line.call_method1("startswith", ("data: ",))?.is_truthy()? {
        return Ok((kind.clone(), None));
    }
    // Сохраняем обработку Unicode и чисел стандартного декодера Studio.
    let data = py
        .import("json")?
        .call_method1("loads", (tail(6)?,))
        .map_err(|err| {
            if err.is_instance_of::<PyValueError>(py) {
                PyValueError::new_err("Cleaner оборвал ответ")
            } else {
                err
            }
        })?;
    let data = data
        .cast_into::<PyDict>()
        .map_err(|_| PyValueError::new_err("Cleaner вернул неверный ответ"))?;
    Ok((kind.clone(), Some(data)))
}

#[pyfunction]
pub fn cleaner_translation<'py>(
    kind: &Value<'py>,
    data: &Dict<'py>,
) -> PyResult<(Option<Value<'py>>, Option<Value<'py>>)> {
    let text = data
        .get_item("text")?
        .filter(|v| v.is_instance_of::<PyString>());
    if kind.eq("done")? && !is(data, &["status"], "done") {
        let error = match data.get_item("error")? {
            Some(v) if v.is_truthy()? => v,
            _ => PyString::new(data.py(), "Перевод оборвался").into_any(),
        };
        return Ok((text, Some(error)));
    }
    Ok((text, None))
}

#[pyfunction]
pub fn cleaner_manual_status<'py>(
    py: Python<'py>,
    address: &str,
    allowed: bool,
    legacy: Option<&str>,
) -> PyResult<Dict<'py>> {
    if address.is_empty() {
        return Ok(
            obj!(py, "configured" => legacy.is_some(), "base_url" => legacy.unwrap_or_default()),
        );
    }
    Ok(
        obj!(py, "configured" => allowed, "base_url" => address, "automatic" => true,
        "legacy_base_url" => legacy.unwrap_or_default()),
    )
}

#[pyfunction]
pub fn cleaner_manual_chats<'py>(
    access: &Dict<'py>,
    items: &Value<'py>,
    origin: Option<&str>,
) -> PyResult<Dict<'py>> {
    let py = access.py();
    let out = obj!(py, "items" => items, "configured" => access.as_any().get_item("configured")?,
        "automatic" => access.call_method1("get", ("automatic", false))?);
    if let Some(value) = origin {
        out.set_item("workspace_origin", value)?;
    }
    Ok(out)
}

#[pyfunction]
pub fn cleaner_manual_view<'py>(
    result: &Dict<'py>,
    address: &str,
    chat_id: &str,
) -> PyResult<Dict<'py>> {
    let out = result.copy()?;
    out.set_item("url", format!("{address}/chats/{chat_id}"))?;
    Ok(out)
}
