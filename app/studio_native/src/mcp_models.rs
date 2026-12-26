//! Модели разделов по объявлениям MCP. Правила доступа и выбор источника проверяет сервер.
use crate::contracts::clean;
use crate::generation::sampling_catalog;
use crate::models::context_size;
use crate::schema::{
    at, chat_controls, field_limits, is, items, model_catalog, thinking_field, valid_model_id,
};
use crate::text::trim;
use pyo3::prelude::*;
use pyo3::types::{PyBool, PyDict, PyList, PyString};
use std::collections::HashSet;

type Value<'py> = Bound<'py, PyAny>;
type Dict<'py> = Bound<'py, PyDict>;
type List<'py> = Bound<'py, PyList>;

#[pyfunction]
pub fn section_card<'py>(
    tool: &Dict<'py>,
    schema: &Dict<'py>,
    files: &Dict<'py>,
    jobs: bool,
    seconds: &Value<'py>,
    cap: &Value<'py>,
) -> PyResult<Dict<'py>> {
    let py = tool.py();
    let seconds = if !cap.is_none() && (!seconds.is_truthy()? || seconds.gt(cap)?) {
        cap
    } else {
        seconds
    };
    let limits = if seconds.is_truthy()? {
        Some(obj!(py, "max_seconds" => seconds))
    } else {
        None
    };
    Ok(obj!(py, "name" => tool.as_any().get_item("name")?,
        "title" => clean(tool.get_item("title")?, 160)?,
        "description" => clean(tool.get_item("description")?, 2000)?,
        "files" => files, "schema" => schema, "jobs" => jobs, "limits" => limits))
}

fn model_property<'py>(tool: &Value<'py>) -> Dict<'py> {
    at(tool, &["schema", "properties", "model"])
        .and_then(|v| v.cast_into().ok())
        .unwrap_or_else(|| PyDict::new(tool.py()))
}

#[pyfunction]
pub fn section_candidates<'py>(
    section: &str,
    tools: &List<'py>,
) -> PyResult<(List<'py>, List<'py>)> {
    let candidates = PyList::empty(tools.py());
    let describers = PyList::empty(tools.py());
    for tool in tools {
        let prop = model_property(&tool);
        let name = tool.get_item("name")?;
        let name = name.extract::<&str>()?;
        if prop.is_empty() && matches!(name, "image_describe" | "describe_image") {
            describers.append(&tool)?;
        }
        if section == "photo"
            && !matches!(
                name,
                "image_generate" | "image_edit" | "generate_image" | "edit_image"
            )
        {
            continue;
        }
        if (is(&prop, &["type"], "string") || section == "ocr" && prop.is_empty())
            && !prop.contains("enum")?
            && !prop.contains("const")?
            && !prop.contains("default")?
        {
            candidates.append(tool)?;
        }
    }
    Ok((candidates, describers))
}

fn assign(tools: &List<'_>, choices: &List<'_>) -> PyResult<()> {
    if !choices.is_empty() {
        for tool in tools {
            tool.set_item("models", choices)?;
        }
    }
    Ok(())
}

#[pyfunction]
pub fn section_declarations<'py>(
    section: &str,
    candidates: &List<'py>,
    describers: &List<'py>,
    data: &Value<'py>,
    limit: usize,
    maximum: usize,
) -> PyResult<()> {
    let py = data.py();
    let choices = PyList::empty(py);
    if section != "photo" {
        let service = match section {
            "transcribe" => "asr",
            "speech" => "tts",
            "translate" => "llm",
            name => name,
        };
        let Some(info) = at(data, &["services", service]) else {
            return Ok(());
        };
        let ids = at(&info, &["models"]).and_then(|v| v.cast_into::<PyList>().ok());
        if let Some(ids) = ids {
            let ordered = PyDict::new(py);
            for name in ids.iter().take(maximum) {
                if valid_model_id(&name, limit)? {
                    ordered.set_item(name, py.None())?;
                }
            }
            return assign(candidates, &ordered.keys());
        }
        if let Some(name) = at(&info, &["model"]) {
            if maximum != 0 && valid_model_id(&name, limit)? {
                choices.append(name)?;
            }
        }
        return assign(candidates, &choices);
    }
    if let Some(name) = at(data, &["services", "vision", "model"]) {
        if maximum != 0 && valid_model_id(&name, limit)? {
            assign(describers, &PyList::new(py, [name])?)?;
        }
    }
    let Some(images) = at(data, &["declarations", "images"]) else {
        return Ok(());
    };
    let video =
        at(data, &["services", "video", "model_limits"]).and_then(|v| v.cast_into::<PyDict>().ok());
    for (name, _) in model_catalog(py, &images, limit, maximum)? {
        if let Some(video) = &video {
            if video.contains(&name)? {
                continue;
            }
        }
        choices.append(name)?;
    }
    assign(candidates, &choices)
}

#[pyfunction]
pub fn mcp_model_modes<'py>(
    entries: &Dict<'py>,
    tool: &Dict<'py>,
) -> PyResult<(Dict<'py>, Option<List<'py>>)> {
    let py = entries.py();
    let modes = PyDict::new(py);
    for (name, item) in entries {
        let mode = at(&item, &["mode"])
            .filter(|v| v.is_truthy().unwrap_or(false))
            .or_else(|| at(&item, &["model_info", "mode"]));
        let mode = mode
            .as_ref()
            .and_then(|v| v.extract::<&str>().ok())
            .map(trim)
            .filter(|v| !v.is_empty())
            .map(str::to_lowercase);
        modes.set_item(name, mode)?;
    }
    let prop = model_property(tool);
    let allowed = match prop
        .get_item("const")?
        .filter(|v| v.is_instance_of::<PyString>())
    {
        Some(id) => Some(PyList::new(py, [id])?),
        None => prop
            .get_item("enum")?
            .and_then(|v| v.cast_into::<PyList>().ok()),
    };
    Ok((modes, allowed))
}

#[pyfunction]
pub fn mcp_model_choices<'py>(
    models: &Dict<'py>,
    tool: &Dict<'py>,
    allowed: Option<&List<'py>>,
    chosen: &Value<'py>,
    managing: bool,
    has_services: bool,
    services: (HashSet<String>, HashSet<String>, bool),
) -> PyResult<List<'py>> {
    let prop = model_property(tool);
    let default = prop.get_item("default")?;
    let (chat, other, split) = services;
    let selectable = !has_services && is(&prop, &["type"], "string");
    let out = PyList::empty(models.py());
    for (name, mode) in models {
        let selected = !chosen.is_none() && chosen.contains(&name)?;
        if !managing && !chosen.is_none() && !selected {
            continue;
        }
        let eligible = if let Some(ids) = allowed {
            ids.contains(&name)? && (mode.is_none() || mode.eq("chat")?)
        } else if mode.is_none() {
            let id = name.extract::<&str>()?;
            chat.contains(id)
                || !other.contains(id)
                    && (split
                        || default
                            .as_ref()
                            .is_some_and(|d| d.eq(&name).unwrap_or(false))
                        || selectable && (managing || selected))
        } else {
            mode.eq("chat")?
        };
        if eligible {
            out.append(name)?;
        }
    }
    Ok(out)
}

#[pyfunction]
pub fn mcp_model_parameters<'py>(
    entries: &Dict<'py>,
    tool: &Dict<'py>,
    choices: &List<'py>,
    mut sampling: Vec<String>,
    fields: Vec<String>,
) -> PyResult<(Dict<'py>, Dict<'py>)> {
    let py = entries.py();
    let props = PyDict::new(py);
    sampling.push("reasoning_effort".into());
    for key in sampling {
        if let Some(field) = at(tool, &["schema", "properties", &key]) {
            props.set_item(
                key,
                obj!(py, "supported" => true, "default" => at(&field, &["default"])),
            )?;
        }
    }
    let defaults = sampling_catalog(&props)?;
    let windows = PyDict::new(py);
    let params = PyDict::new(py);
    for name in choices {
        let item = entries.as_any().get_item(&name)?;
        let merged = defaults.copy()?;
        if let Some(raw) = at(&item, &["parameters"]) {
            merged.update(sampling_catalog(&raw)?.as_mapping())?;
        }
        params.set_item(&name, merged)?;
        windows.set_item(name, context_size(&item, fields.clone()))?;
    }
    let out = tool.copy()?;
    out.set_item("model_parameters", params)?;
    Ok((out, windows))
}

#[pyfunction]
pub fn mcp_image_budget(messages: &Value<'_>, maximum: usize, total: usize) -> PyResult<bool> {
    let mut remaining = total;
    for message in messages.try_iter()? {
        for part in items(Some(message?.get_item("content")?)) {
            if part.get_item("type")?.eq("image_url")? {
                let size = part.get_item("image_url")?.get_item("url")?.len()?;
                if size > maximum || size > remaining {
                    return Ok(false);
                }
                remaining -= size;
            }
        }
    }
    Ok(true)
}

fn output_budget<'py>(
    props: &Value<'py>,
    options: &Dict<'py>,
    output: i64,
    bounds: (f64, usize, usize),
) -> PyResult<Option<Value<'py>>> {
    let py = props.py();
    let Some(prop) = at(props, &["max_tokens"]).filter(|p| is(p, &["type"], "integer")) else {
        return Ok(None);
    };
    let Some(limits) = field_limits(py, &prop, bounds.0, bounds.1, bounds.2)? else {
        return Ok(None);
    };
    if !limits.as_any().get_item("enum")?.is_none() {
        return Ok(None);
    }
    let Some(max) = limits.get_item("max")?.filter(|v| !v.is_none()) else {
        return Ok(None);
    };
    let min = limits
        .get_item("min")?
        .filter(|v| !v.is_none())
        .map(|v| v.extract::<f64>())
        .transpose()?
        .unwrap_or(1.)
        .max(1.);
    let ceiling = output.min(max.extract::<f64>()?.floor() as i64);
    let budget = match options.get_item("max_tokens")? {
        Some(v) if v.lt(ceiling)? => v,
        _ => ceiling.into_pyobject(py)?.into_any(),
    };
    Ok(budget.ge(min)?.then_some(budget))
}

#[pyfunction]
pub fn mcp_chat_options<'py>(
    tool: &Dict<'py>,
    model: &str,
    options: &Dict<'py>,
    sampling: Vec<String>,
    continuing: bool,
    output: i64,
    bounds: (f64, usize, usize),
) -> PyResult<Dict<'py>> {
    let py = tool.py();
    let supported = |key: &str| {
        !at(tool, &["model_parameters", model, key, "supported"])
            .is_some_and(|v| v.is(PyBool::new(py, false)))
    };
    let out = PyDict::new(py);
    for key in sampling {
        if let Some(value) = options.get_item(&key)?.filter(|_| supported(&key)) {
            out.set_item(key, value)?;
        }
    }
    let props = at(tool, &["schema", "properties"]).unwrap_or_else(|| PyDict::new(py).into_any());
    let controls = chat_controls(py, tool)?;
    if controls.as_any().get_item("mcp_ok")?.is_truthy()? {
        if let Some(tools) = options
            .get_item("tools")?
            .filter(|v| v.is_truthy().unwrap_or(false))
        {
            out.set_item("tools", tools)?;
            if props.contains("tool_choice")? {
                out.set_item("tool_choice", "auto")?;
            }
        }
    }
    let effort = "reasoning_effort";
    let levels = controls.as_any().get_item("effort_levels")?;
    if let Some(level) = options.get_item(effort)? {
        if levels.contains(&level)? && supported(effort) {
            out.set_item(effort, level)?;
        }
    }
    if let Some(thinking) = options
        .get_item("thinking")?
        .and_then(|v| v.extract::<bool>().ok())
    {
        if controls.as_any().get_item("thinking_ok")?.is_truthy()? {
            if let Some(key) = thinking_field(&props)? {
                out.set_item(key, thinking)?;
                if !thinking && out.contains(effort)? {
                    out.del_item(effort)?;
                }
            } else if !thinking {
                out.set_item(effort, "none")?;
            } else if !out.contains(effort)? {
                if levels.contains("medium")? {
                    out.set_item(effort, "medium")?;
                } else {
                    out.set_item(effort, levels.get_item(0)?)?;
                }
            }
        }
    }
    if let Some(budget) = output_budget(&props, options, output, bounds)? {
        out.set_item("max_tokens", budget)?;
    }
    if continuing
        && !options.contains("thinking")?
        && is(&props, &[effort, "type"], "string")
        && items(at(&props, &[effort, "enum"])).any(|item| item.eq("none").unwrap_or(false))
    {
        out.set_item(effort, "none")?;
    }
    Ok(out)
}
