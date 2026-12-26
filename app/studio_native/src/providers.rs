//! Карточки подключений, параметры шлюза и профили. Доступ проверяет вызывающая сторона.
use crate::schema::{at, items};
use pyo3::exceptions::{PyRecursionError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PyString, PyTuple};

type Value<'py> = Bound<'py, PyAny>;
type Dict<'py> = Bound<'py, PyDict>;

fn ordered<'py>(
    order: &Bound<'py, PyTuple>,
    selected: &Value<'py>,
) -> PyResult<Bound<'py, PyList>> {
    let result = PyList::empty(order.py());
    for section in order.iter() {
        if selected.contains(&section)? {
            result.append(section)?;
        }
    }
    Ok(result)
}

#[pyfunction]
pub fn connection_view<'py>(
    conn: &Value<'py>,
    base_url: &Value<'py>,
    order: &Bound<'py, PyTuple>,
    accepts: &Value<'py>,
    dropped: bool,
    hint: &Value<'py>,
) -> PyResult<Dict<'py>> {
    Ok(obj!(conn.py(),
        "id" => conn.getattr("id")?, "name" => conn.getattr("name")?,
        "kind" => conn.getattr("kind")?, "base_url" => base_url,
        "sections" => ordered(order, &conn.getattr("sections")?)?, "accepts" => accepts,
        "proxied" => conn.getattr("proxied")?, "dropped" => dropped, "token_hint" => hint,
        "cleaner" => conn.getattr("cleaner")?, "s06" => conn.getattr("s06")?,
        "via_cleaner" => conn.getattr("via_cleaner")?, "routed" => conn.getattr("routed")?))
}

#[pyfunction]
pub fn connection_sections<'py>(
    wanted: &Value<'py>,
    supported: &Value<'py>,
    order: &Bound<'py, PyTuple>,
) -> PyResult<Bound<'py, PyList>> {
    for section in wanted.try_iter()? {
        if !supported.contains(section?)? {
            let allowed = ordered(order, supported)?.extract::<Vec<String>>()?;
            return Err(PyValueError::new_err(format!(
                "разделы — {}",
                allowed.join(", ")
            )));
        }
    }
    ordered(order, wanted)
}

#[pyfunction]
pub fn moved_options<'py>(options: &Dict<'py>) -> PyResult<Dict<'py>> {
    let py = options.py();
    let out = PyDict::new(py);
    for (section, catalog) in options.iter() {
        let kept = PyDict::new(py);
        for (model, item) in catalog.cast::<PyDict>()?.iter() {
            let entry = item.cast::<PyDict>()?.copy()?;
            for name in ["local", "transcript"] {
                if entry.contains(name)? {
                    entry.del_item(name)?;
                }
            }
            kept.set_item(model, entry)?;
        }
        out.set_item(section, kept)?;
    }
    Ok(out)
}

#[pyfunction]
pub fn gateway_parameters<'py>(
    rows: &Value<'py>,
    model: &Value<'py>,
    catalogue: &Value<'py>,
) -> PyResult<Value<'py>> {
    let py = rows.py();
    for row in items(Some(rows.clone())) {
        if !at(&row, &["model_group"]).is_some_and(|group| group.eq(model).unwrap_or(false)) {
            continue;
        }
        let Some(value) = at(&row, &["custom_metadata", "generation_parameters"]) else {
            continue;
        };
        if !value.is_instance_of::<PyString>() || value.len()? > 4096 {
            continue;
        }
        let result = py
            .import("json")?
            .call_method1("loads", (value,))
            .and_then(|params| catalogue.call1((params,)));
        match result {
            Err(err)
                if err.is_instance_of::<PyValueError>(py)
                    || err.is_instance_of::<PyRecursionError>(py) =>
            {
                break;
            }
            other => return other,
        }
    }
    Ok(PyDict::new(py).into_any())
}

#[pyfunction]
pub fn profile_models<'py>(value: &Dict<'py>, maximum: usize, limit: usize) -> PyResult<Dict<'py>> {
    if value.len() > maximum {
        return Err(PyValueError::new_err(format!(
            "не больше {maximum} моделей"
        )));
    }
    for (name, _) in value.iter() {
        if !(1..=limit).contains(&name.len()?) {
            return Err(PyValueError::new_err(format!(
                "имя модели — от 1 до {limit} знаков"
            )));
        }
        if !name.extract::<&str>().is_ok_and(|s| !s.contains('\0')) {
            return Err(PyValueError::new_err("недопустимые знаки"));
        }
    }
    Ok(value.clone())
}

#[pyfunction]
pub fn profile_view<'py>(row: &Value<'py>, provider: &Value<'py>) -> PyResult<Dict<'py>> {
    let py = row.py();
    if !row.is_truthy()? {
        return Ok(obj!(py, "system_text" => "", "params" => PyDict::new(py),
            "suggestions" => PyList::empty(py), "model_params" => PyDict::new(py),
            "provider" => provider));
    }
    let json = py.import("json")?;
    let load = |name: &str| json.call_method1("loads", (row.get_item(name)?,));
    Ok(
        obj!(py, "system_text" => row.get_item("system_text")?, "params" => load("params")?,
        "suggestions" => load("suggestions")?, "model_params" => load("model_params")?,
        "provider" => provider),
    )
}

#[pyfunction]
pub fn profile_values<'py>(data: &Value<'py>) -> PyResult<Option<Bound<'py, PyTuple>>> {
    let py = data.py();
    let text = data.get_item("system_text")?.call_method0("strip")?;
    let params = data.get_item("params")?;
    let suggestions = data.get_item("suggestions")?;
    let per_model = PyDict::new(py);
    for (name, kept) in data.get_item("model_params")?.cast::<PyDict>()?.iter() {
        if kept.is_truthy()? {
            per_model.set_item(name, kept)?;
        }
    }
    if !text.is_truthy()?
        && !params.is_truthy()?
        && !suggestions.is_truthy()?
        && per_model.is_empty()
    {
        return Ok(None);
    }
    let json = py.import("json")?;
    let utf8 = obj!(py, "ensure_ascii" => false);
    PyTuple::new(
        py,
        [
            text,
            json.call_method1("dumps", (params,))?,
            json.call_method("dumps", (suggestions,), Some(&utf8))?,
            json.call_method("dumps", (per_model,), Some(&utf8))?,
        ],
    )
    .map(Some)
}

#[pyfunction]
pub fn saved_params<'py>(row: &Value<'py>, model: &Value<'py>) -> PyResult<Dict<'py>> {
    let py = row.py();
    if row.is_none() {
        return Ok(PyDict::new(py));
    }
    let json = py.import("json")?;
    let load = |name: &str| {
        json.call_method1("loads", (row.get_item(name)?,))?
            .cast_into::<PyDict>()
            .map_err(PyErr::from)
    };
    let own = if model.is_none() {
        None
    } else {
        load("model_params")?.get_item(model)?
    };
    let params = load("params")?;
    if let Some(own) = own {
        params.update(own.cast::<PyDict>()?.as_mapping())?;
    }
    Ok(params)
}

#[pyfunction]
pub fn effort_params<'py>(provider: &str, level: &Value<'py>) -> PyResult<Dict<'py>> {
    let py = level.py();
    Ok(if provider == "openai" {
        obj!(py, "reasoning_effort" => level)
    } else {
        obj!(py, "reasoning" => obj!(py, "effort" => level))
    })
}
