//! Схемы разделов MCP после проверки доступа, выбор модели и аргументы запроса.
use crate::contracts::clean;
use crate::schema::{at, declared_models, field_limits, is, items};
use pyo3::exceptions::{PyRecursionError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{PyBool, PyDict, PyFloat, PyInt, PyList, PyString};

type Value<'py> = Bound<'py, PyAny>;
type Dict<'py> = Bound<'py, PyDict>;
type Limits = (usize, usize, usize);

fn properties<'py>(tool: &Value<'py>) -> Dict<'py> {
    at(tool, &["schema", "properties"])
        .and_then(|v| v.cast_into().ok())
        .unwrap_or_else(|| PyDict::new(tool.py()))
}

#[pyfunction]
pub fn section_spec<'py>(
    schema: &Dict<'py>,
    file_fields: &Dict<'py>,
    has_upload: bool,
    upscale: bool,
    edit: bool,
    transcribe: bool,
) -> PyResult<Option<(Dict<'py>, Dict<'py>)>> {
    let py = schema.py();
    let props = match schema.get_item("properties")? {
        None => PyDict::new(py),
        Some(v) => match v.cast_into::<PyDict>() {
            Ok(d) => d,
            Err(_) => return Ok(None),
        },
    };
    if props.len() > 128
        || props.iter().any(|(_, v)| !v.is_instance_of::<PyDict>())
        || upscale && (!has_upload || !props.contains("artifact_id")?)
    {
        return Ok(None);
    }
    let mask = edit && is(&props, &["mask_artifact_id", "type"], "string");
    if let Some(required) = schema.get_item("required")? {
        let Ok(required) = required.cast::<PyList>() else {
            return Ok(None);
        };
        for key in required {
            if !key.is_instance_of::<PyString>()
                || !props.contains(&key)?
                || !has_upload
                    && (file_fields.contains(&key)? || mask && key.eq("mask_artifact_id")?)
            {
                return Ok(None);
            }
        }
    }
    let files = PyDict::new(py);
    if has_upload {
        for (k, v) in file_fields {
            if props.contains(&k)? {
                files.set_item(k, v)?;
            }
        }
        if mask {
            files.set_item("mask_artifact_id", "mask")?;
        }
    }
    // Копия без общих вложенных объектов с каталогом. Кодек такой же, как для ответа Python.
    let json = py.import("json")?;
    let kwargs = obj!(py, "ensure_ascii" => false, "allow_nan" => false);
    let encoded = match json.call_method("dumps", (schema,), Some(&kwargs)) {
        Ok(v) => v.call_method1("encode", ("utf-8", "replace"))?,
        Err(e)
            if e.is_instance_of::<PyValueError>(py) || e.is_instance_of::<PyRecursionError>(py) =>
        {
            return Ok(None);
        }
        Err(e) => return Err(e),
    };
    let copy = json
        .call_method1("loads", (encoded,))?
        .cast_into::<PyDict>()?;
    if transcribe && is(&copy, &["properties", "diarization", "type"], "boolean") {
        copy.as_any()
            .get_item("properties")?
            .get_item("diarization")?
            .set_item("default", true)?;
    }
    Ok(Some((copy, files)))
}

#[pyfunction]
pub fn restrict_tools<'py>(
    tools: &Bound<'py, PyList>,
    chosen: &Value<'py>,
    limit: usize,
    maximum: usize,
) -> PyResult<Bound<'py, PyList>> {
    if chosen.is_none() {
        return Ok(tools.clone());
    }
    let result = PyList::empty(tools.py());
    for tool in tools {
        let prop = at(&tool, &["schema", "properties", "model"]).filter(|v| !v.is_none());
        let known = declared_models(&tool, limit, maximum)?;
        if known.is_empty() && prop.is_none() {
            result.append(tool)?;
            continue;
        }
        let models = PyList::empty(tools.py());
        for model in known {
            if chosen.contains(&model)? {
                models.append(model)?;
            }
        }
        if models.is_empty() {
            continue;
        }
        tool.set_item("models", &models)?;
        if let Some(prop) = prop {
            tool.set_item("model_filtered", true)?;
            prop.set_item("enum", &models)?;
            let default = at(&prop, &["default"]);
            if !default.is_some_and(|v| models.contains(v).unwrap_or(false)) {
                prop.set_item("default", models.get_item(0)?)?;
            }
        }
        result.append(tool)?;
    }
    Ok(result)
}

#[pyfunction]
pub fn select_model(tool: &Dict<'_>, args: &Dict<'_>) -> PyResult<()> {
    if tool
        .get_item("model_filtered")?
        .is_some_and(|v| v.is_truthy().unwrap_or(false))
    {
        let prop = properties(tool).as_any().get_item("model")?;
        let model = args.call_method1("setdefault", ("model", prop.get_item("default")?))?;
        if !prop.get_item("enum")?.contains(model)? {
            return Err(PyValueError::new_err(
                "Эта модель MCP недоступна в разделе. Выберите другую модель.",
            ));
        }
    }
    Ok(())
}

fn dictation(values: &Dict<'_>, chosen: Option<&Value<'_>>) -> bool {
    is(values, &["engine"], "dictation")
        || chosen.is_some_and(|v| matches!(v.extract::<&str>(), Ok("dictation" | "gigaam-v3")))
}

#[pyfunction]
pub fn asr_options<'py>(tool: &Dict<'py>, values: &Dict<'py>) -> PyResult<Dict<'py>> {
    let py = tool.py();
    let Some(model) = at(tool, &["schema", "properties", "model"]) else {
        return Ok(PyDict::new(py));
    };
    let Some(options) = at(&model, &["x-studio-asr"]).and_then(|v| v.cast_into::<PyDict>().ok())
    else {
        return Ok(PyDict::new(py));
    };
    let chosen = values
        .get_item("model")?
        .or_else(|| at(&model, &["default"]));
    let found = if dictation(values, chosen.as_ref()) {
        options.get_item("gigaam")?
    } else if let Some(key) = chosen.filter(|v| v.is_instance_of::<PyString>()) {
        options.get_item(key)?
    } else {
        None
    };
    Ok(found
        .and_then(|v| v.cast_into().ok())
        .unwrap_or_else(|| PyDict::new(py)))
}

#[pyfunction]
pub fn media_arguments<'py>(
    section: &str,
    tool: &Dict<'py>,
    values: &Dict<'py>,
    supplied: &Value<'py>,
    limits: Limits,
) -> PyResult<Dict<'py>> {
    let props = properties(tool);
    let args = PyDict::new(tool.py());
    for (key, value) in values {
        if props.contains(&key)? && !supplied.contains(&key)? {
            args.set_item(key, value)?;
        }
    }
    select_model(tool, &args)?;
    if section == "transcribe" && is(&props, &["diarization", "type"], "boolean") {
        let opts = asr_options(tool, &args)?;
        let diarization = opts.get_item("diarization")?;
        if diarization
            .as_ref()
            .is_some_and(|v| v.is(PyBool::new(tool.py(), false)))
            && dictation(&args, args.get_item("model")?.as_ref())
        {
            args.set_item("model", "gigaam")?;
        }
        if !args.contains("diarization")? {
            if let Some(v) = diarization {
                args.set_item("diarization", v)?;
            } else {
                args.set_item(
                    "diarization",
                    !is(&args, &["engine"], "dictation") || args.contains("num_speakers")?,
                )?;
            }
        }
    }
    for key in items(at(tool, &["schema", "required"])) {
        if args.contains(&key)? || supplied.contains(&key)? {
            continue;
        }
        let prop = props.as_any().get_item(&key)?;
        if let Some(value) = at(&prop, &["const"]).or_else(|| at(&prop, &["default"])) {
            args.set_item(key, value)?;
        } else {
            return Err(PyValueError::new_err(format!(
                "Для MCP заполните поле «{}»",
                clean(Some(key), 80)?
            )));
        }
    }
    check_bounds(tool, &args, limits)?;
    Ok(args)
}

fn label(v: &Value<'_>) -> PyResult<String> {
    if v.is_instance_of::<PyFloat>() && v.extract::<f64>()?.fract() == 0.0 {
        return Ok((v.extract::<f64>()? as i64).to_string());
    }
    Ok(v.str()?.to_string())
}

#[pyfunction]
pub fn check_bounds(tool: &Dict<'_>, args: &Dict<'_>, limits: Limits) -> PyResult<()> {
    let (maximum, count, width) = limits;
    let props = properties(tool);
    for (key, value) in args {
        let Some(prop) = props.get_item(&key)? else {
            continue;
        };
        let name = clean(Some(key), 80)?;
        let bad = |detail: &str| PyValueError::new_err(format!("Значение «{name}» — {detail}"));
        let boolean = value.is_instance_of::<PyBool>();
        let float = value.is_instance_of::<PyFloat>();
        if is(&prop, &["type"], "boolean") && !boolean {
            return Err(bad("да или нет"));
        }
        if is(&prop, &["type"], "integer")
            && (boolean || float && value.extract::<f64>()?.fract() != 0.0)
        {
            return Err(bad("целое число"));
        }
        if is(&prop, &["type"], "string") {
            if let Some(max) = at(&prop, &["maxLength"])
                .filter(|v| v.is_exact_instance_of::<PyInt>())
                .and_then(|v| v.extract::<usize>().ok())
                .filter(|n| (1..=maximum).contains(n))
            {
                if !value.is_instance_of::<PyString>() || value.len()? > max {
                    return Err(bad(&format!("строка до {max} знаков")));
                }
            }
        }
        let Some(bounds) = field_limits(tool.py(), &prop, maximum as f64, count, width)? else {
            continue;
        };
        let low = bounds.get_item("min")?.filter(|v| !v.is_none());
        let high = bounds.get_item("max")?.filter(|v| !v.is_none());
        if (low.is_some() || high.is_some())
            && (boolean
                || !(float || value.is_instance_of::<PyInt>())
                || low
                    .as_ref()
                    .map(|n| value.lt(n))
                    .transpose()?
                    .unwrap_or(false)
                || high
                    .as_ref()
                    .map(|n| value.gt(n))
                    .transpose()?
                    .unwrap_or(false))
        {
            let words = match (low, high) {
                (Some(a), Some(b)) => format!("от {} до {}", label(&a)?, label(&b)?),
                (Some(a), None) => format!("не меньше {}", label(&a)?),
                (None, Some(b)) => format!("не больше {}", label(&b)?),
                _ => unreachable!(),
            };
            return Err(bad(&words));
        }
        if let Some(choices) = bounds.get_item("enum")?.filter(|v| !v.is_none()) {
            if boolean || !choices.contains(value)? {
                return Err(bad("не из списка инструмента"));
            }
        }
    }
    Ok(())
}

#[pyfunction]
pub fn history_view<'py>(row: &Value<'py>, details: bool) -> PyResult<Dict<'py>> {
    let py = row.py();
    let out = PyDict::new(py);
    for key in [
        "id", "server", "tool", "model", "prompt", "created", "status", "error",
    ] {
        out.set_item(key, row.get_item(key)?)?;
    }
    out.set_item("active", !row.get_item("remote_id")?.is_none())?;
    out.set_item("server_id", row.get_item("server_id")?)?;
    out.set_item("result", py.None())?;
    if details {
        let raw = row.get_item("result")?;
        if raw.is_truthy()? {
            let result = py.import("json")?.call_method1("loads", (raw,))?;
            if !result.is_none() {
                for key in ["speech_batch", "translate"] {
                    result.call_method1("pop", (key, py.None()))?;
                }
                let pending = result.call_method1("pop", ("retry_artifacts", py.None()))?;
                if pending.is_truthy()? {
                    out.set_item("retry_files", pending.len()?)?;
                }
                out.set_item("result", result)?;
            }
        }
    } else {
        for key in ["has_photo", "has_video"] {
            out.set_item(key, row.get_item(key)?.is_truthy()?)?;
        }
        let retry = row.get_item("retry_files")?;
        if retry.is_truthy()? {
            out.set_item("retry_files", retry)?;
        }
    }
    Ok(out)
}
