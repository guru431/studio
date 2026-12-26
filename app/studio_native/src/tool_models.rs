//! Параметры моделей, пресеты и профили Studio CLI. Ключи и права остаются на сервере.
use crate::schema::{at, is};
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PyTuple};

type Value<'py> = Bound<'py, PyAny>;
type Dict<'py> = Bound<'py, PyDict>;

#[pyfunction]
pub fn model_text<'py>(value: &Value<'py>) -> PyResult<Value<'py>> {
    if !value
        .extract::<&str>()
        .is_ok_and(|s| s.bytes().all(|b| b >= 32))
    {
        return Err(PyValueError::new_err("недопустимые знаки"));
    }
    Ok(value.clone())
}

#[pyfunction]
pub fn model_voices<'py>(value: &Dict<'py>) -> PyResult<Dict<'py>> {
    for (key, label) in value.iter() {
        if !(1..=100).contains(&key.len()?) || !(1..=100).contains(&label.len()?) {
            return Err(PyValueError::new_err(
                "ID и подпись голоса — от 1 до 100 знаков",
            ));
        }
    }
    for (key, label) in value.iter() {
        model_text(&key)?;
        model_text(&label)?;
    }
    Ok(value.clone())
}

#[pyfunction]
pub fn model_api_id<'py>(options: &Dict<'py>, model: &Value<'py>) -> PyResult<Value<'py>> {
    let Some(item) = options.get_item(model)? else {
        return Ok(model.clone());
    };
    match item.cast::<PyDict>()?.get_item("api_id")? {
        Some(id) if id.is_truthy()? => Ok(id),
        _ => Ok(model.clone()),
    }
}

#[pyfunction]
pub fn model_operation<'py>(
    options: &Dict<'py>,
    format: &Value<'py>,
) -> PyResult<Option<Value<'py>>> {
    for (model, item) in options.iter() {
        if item.call_method1("get", ("format",))?.eq(format)? {
            return Ok(Some(model));
        }
    }
    Ok(None)
}

#[pyfunction]
pub fn provider_profile<'py>(
    s06: &Value<'py>,
    kind: &Value<'py>,
    base_url: &Value<'py>,
    profiles: &Dict<'py>,
) -> PyResult<Value<'py>> {
    let py = profiles.py();
    if s06.is_truthy()? {
        return Ok("s06".into_pyobject(py)?.into_any());
    }
    if kind.eq("srvllm")? {
        return Ok("srvllm".into_pyobject(py)?.into_any());
    }
    let host = py
        .import("httpx")?
        .call_method1("URL", (base_url,))?
        .getattr("host")?;
    profiles.call_method1("get", (host, "compatible"))
}

#[pyfunction]
pub fn preset_items<'py>(rows: &Value<'py>) -> PyResult<Bound<'py, PyList>> {
    let py = rows.py();
    let result = PyList::empty(py);
    let load = py.import("json")?.getattr("loads")?;
    for item in rows.try_iter()? {
        let row = item?;
        result.append(obj!(py, "id" => row.get_item("id")?, "name" => row.get_item("name")?,
            "params" => load.call1((row.get_item("params")?,))?, "created" => row.get_item("created")?))?;
    }
    Ok(result)
}

fn valid_cli_model(value: &Value<'_>) -> bool {
    value.extract::<&str>().is_ok_and(|s| {
        (1..=300).contains(&s.len())
            && s.as_bytes()[0].is_ascii_alphanumeric()
            && s.bytes()
                .all(|b| b.is_ascii_alphanumeric() || b"._:[]/@+-".contains(&b))
    })
}

#[pyfunction]
pub fn cli_config_error(
    data: &Value<'_>,
    models: &Dict<'_>,
    efforts: &Value<'_>,
) -> PyResult<Option<&'static str>> {
    const INVALID: &str = "Проверьте модель и усилие Studio CLI";
    let vision = data.get_item("vision_model")?;
    if !efforts.contains(data.get_item("effort")?)?
        || !valid_cli_model(&data.get_item("model")?)
        || !vision.is_none() && !valid_cli_model(&vision)
    {
        return Ok(Some(INVALID));
    }
    for (key, value) in data.get_item("aliases")?.cast::<PyDict>()?.iter() {
        if key.eq("model")?
            || !models.contains(&key)?
            || value.is_truthy()? && !valid_cli_model(&value)
        {
            return Ok(Some(INVALID));
        }
    }
    let context = data.get_item("context")?;
    if data.get_item("compact")?.ge(&context)? || data.get_item("output")?.gt(&context)? {
        return Ok(Some(
            "Порог сжатия должен быть меньше контекста, а ответ должен помещаться в контекст",
        ));
    }
    Ok(None)
}

#[pyfunction]
pub fn cli_profile<'py>(data: &Value<'py>, models: &Dict<'py>) -> PyResult<Dict<'py>> {
    let py = data.py();
    let env = PyDict::new(py);
    let aliases = data.get_item("aliases")?.cast_into::<PyDict>()?;
    let model = data.get_item("model")?;
    for (name, key) in models.iter() {
        let alias = aliases
            .get_item(name)?
            .filter(|v| v.is_truthy().unwrap_or(false));
        env.set_item(key, alias.as_ref().unwrap_or(&model))?;
    }
    for (name, key) in [
        ("context", "CLAUDE_CODE_MAX_CONTEXT_TOKENS"),
        ("output", "CLAUDE_CODE_MAX_OUTPUT_TOKENS"),
        ("compact", "CLAUDE_CODE_AUTO_COMPACT_WINDOW"),
        ("effort", "CLAUDE_CODE_EFFORT_LEVEL"),
    ] {
        env.set_item(key, data.get_item(name)?.str()?)?;
    }
    let flag = |name: &str| data.get_item(name)?.extract::<bool>();
    env.set_item(
        "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC",
        if flag("disable_traffic")? { "1" } else { "0" },
    )?;
    env.set_item("DISABLE_TELEMETRY", flag("disable_telemetry")?.to_string())?;
    env.set_item(
        "DISABLE_COST_WARNINGS",
        flag("disable_cost_warnings")?.to_string(),
    )?;
    env.set_item("API_TIMEOUT_MS", data.get_item("timeout_ms")?.str()?)?;
    Ok(obj!(py, "env" => env))
}

#[pyfunction]
pub fn cli_android_profile<'py>(
    data: &Value<'py>,
    effort: &Value<'py>,
    vision: &Value<'py>,
) -> PyResult<Dict<'py>> {
    let profile = PyDict::new(data.py());
    for name in ["model", "context", "output", "compact", "timeout_ms"] {
        profile.set_item(name, data.get_item(name)?)?;
    }
    profile.set_item(
        "effort",
        if effort.is_truthy()? {
            effort.clone()
        } else {
            data.get_item("effort")?
        },
    )?;
    profile.set_item(
        "vision_model",
        if vision.eq("main")? {
            data.get_item("model")?
        } else {
            vision.clone()
        },
    )?;
    Ok(profile)
}

#[pyfunction]
pub fn cli_catalog<'py>(
    model: &Value<'py>,
    effort: &Value<'py>,
    context: &Value<'py>,
    efforts: &Bound<'py, PyTuple>,
) -> PyResult<Dict<'py>> {
    let py = model.py();
    let entry = obj!(py, "id" => model, "label" => model);
    Ok(
        obj!(py, "models" => PyList::new(py, [entry])?, "efforts" => PyList::new(py, efforts.iter())?,
            "defaults" => obj!(py, "model" => model, "effort" => effort), "context" => context),
    )
}

#[pyfunction]
pub fn cli_probe_content<'py>(status: u16, body: &Value<'py>) -> PyResult<Value<'py>> {
    if status == 200 && is(body, &["type"], "message") {
        if let Some(content) = at(body, &["content"]).filter(|v| v.is_instance_of::<PyList>()) {
            return Ok(content);
        }
    }
    let warning = if matches!(status, 401 | 403) {
        "auth"
    } else {
        "model"
    };
    Ok(warning.into_pyobject(body.py())?.into_any())
}
