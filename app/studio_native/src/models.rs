//! Публичные поля паспорта моделей. Адреса и реквизиты подключения сюда не передаются.
use crate::schema::{at, is, items, string};
use pyo3::prelude::*;
use pyo3::types::{PyBool, PyDict, PyInt, PyList, PyString, PyTuple};
use std::collections::{HashMap, HashSet};
type Dict<'py> = Bound<'py, PyDict>;
type List<'py> = Bound<'py, PyList>;
type Value<'py> = Bound<'py, PyAny>;
type Rules = Vec<(Vec<String>, Vec<String>)>;

fn positive(v: &Value<'_>) -> bool {
    v.is_exact_instance_of::<PyInt>() && v.gt(0).unwrap_or(false)
}

fn window<'py>(raw: &Value<'py>, fields: &[String]) -> Option<Value<'py>> {
    for d in [Some(raw.clone()), at(raw, &["model_info"])]
        .into_iter()
        .flatten()
    {
        for name in fields {
            if let Some(value) = at(&d, &[name]).filter(positive) {
                return Some(value);
            }
        }
    }
    None
}

#[pyfunction]
pub fn context_size<'py>(raw: &Value<'py>, fields: Vec<String>) -> Option<Value<'py>> {
    window(raw, &fields)
}

fn by_name(model: &str, rules: &Rules) -> Vec<String> {
    let name = model.rsplit('/').next().unwrap_or_default().to_lowercase();
    for (patterns, caps) in rules {
        for p in patterns {
            let part = p.trim_matches('*');
            let found = match (p.starts_with('*'), p.ends_with('*')) {
                (true, true) => name.contains(part),
                (false, true) => name.starts_with(part),
                (true, false) => name.ends_with(part),
                (false, false) => name == part,
            };
            if found {
                return caps.clone();
            }
        }
    }
    vec![]
}

#[pyfunction]
pub fn named_capabilities<'py>(
    py: Python<'py>,
    model: &str,
    rules: Rules,
) -> PyResult<Bound<'py, PyTuple>> {
    PyTuple::new(py, by_name(model, &rules))
}

fn metadata(raw: &Value<'_>) -> PyResult<Option<Vec<String>>> {
    let mut list = vec![];
    let mut present = false;
    for (field, cap) in [
        ("input_modalities", "vision"),
        ("output_modalities", "generate"),
    ] {
        if let Some(modes) =
            at(raw, &["architecture", field]).filter(|v| v.is_instance_of::<PyList>())
        {
            present = true;
            if modes.contains("image")? {
                list.push(cap.to_owned());
            }
        }
    }
    Ok(present.then_some(list))
}

#[pyfunction]
pub fn metadata_capabilities<'py>(
    py: Python<'py>,
    raw: &Value<'py>,
) -> PyResult<Option<Bound<'py, PyTuple>>> {
    metadata(raw)?.map(|x| PyTuple::new(py, x)).transpose()
}

fn capability<'py>(py: Python<'py>, name: &str, source: &str) -> PyResult<Dict<'py>> {
    let result = PyDict::new(py);
    result.set_item("name", name)?;
    result.set_item("source", source)?;
    Ok(result)
}

#[pyfunction]
pub fn model_entry<'py>(
    py: Python<'py>,
    raw: &Value<'py>,
    limit: usize,
    fields: Vec<String>,
    rules: Rules,
) -> PyResult<Option<Dict<'py>>> {
    entry(py, raw, limit, &fields, &rules)
}

#[pyfunction]
pub fn passport_entries<'py>(
    data: &Value<'py>,
    limit: usize,
    fields: Vec<String>,
    rules: Rules,
    maximum: usize,
) -> PyResult<List<'py>> {
    let py = data.py();
    let out = PyList::empty(py);
    for raw in items(Some(data.clone())) {
        if out.len() >= maximum {
            break;
        }
        if let Some(model) = entry(py, &raw, limit, &fields, &rules)? {
            out.append(model)?;
        }
    }
    Ok(out)
}

fn entry<'py>(
    py: Python<'py>,
    raw: &Value<'py>,
    limit: usize,
    fields: &[String],
    rules: &Rules,
) -> PyResult<Option<Dict<'py>>> {
    let Some(id) = at(raw, &["id"])
        .and_then(string)
        .filter(|s| !s.is_empty() && s.chars().count() <= limit)
    else {
        return Ok(None);
    };
    let entry = PyDict::new(py);
    entry.set_item("id", &id)?;
    if let Some(n) = window(raw, fields) {
        entry.set_item("context_length", n)?;
    }
    let (caps, source) = match metadata(raw)? {
        Some(found) => (found, "metadata"),
        None => (by_name(&id, rules), "name"),
    };
    let values = PyList::empty(py);
    for name in caps {
        values.append(capability(py, &name, source)?)?;
    }
    entry.set_item("caps", values)?;
    Ok(Some(entry))
}

#[pyfunction]
pub fn model_items<'py>(
    py: Python<'py>,
    data: &Value<'py>,
    fields: Vec<String>,
    catalogue: &Value<'py>,
) -> PyResult<List<'py>> {
    let out = PyList::empty(py);
    for raw in items(Some(data.clone())) {
        let Some(id) = at(&raw, &["id"]).filter(|v| v.is_instance_of::<PyString>()) else {
            continue;
        };
        let item = PyDict::new(py);
        item.set_item("id", id)?;
        if let Some(params) = at(&raw, &["parameters"]) {
            let found = catalogue.call1((params,))?;
            if found.is_truthy()? {
                item.set_item("parameters", found)?;
            }
        }
        if let Some(n) = window(&raw, &fields) {
            item.set_item("context_length", n)?;
        }
        out.append(item)?;
    }
    Ok(out)
}

#[pyfunction]
pub fn resolve_aliases<'py>(
    py: Python<'py>,
    models: &List<'py>,
    services: &Value<'py>,
    catalogue: &Value<'py>,
) -> PyResult<List<'py>> {
    let Some(engine) = items(Some(services.clone())).find(|s| {
        is(s, &["service"], "vllm")
            && at(s, &["available"]).is_some_and(|v| v.cast::<PyBool>().is_ok_and(|b| b.is_true()))
    }) else {
        return Ok(models.clone());
    };
    let alias = at(&engine, &["client_alias"]).and_then(string);
    let active = at(&engine, &["models"]).and_then(|v| v.cast_into::<PyList>().ok());
    let (Some(alias), Some(active)) = (alias, active) else {
        return Ok(models.clone());
    };
    if !active.contains(&alias)? {
        return Ok(models.clone());
    }
    let fast = at(&engine, &["gateway_fast_alias"]).and_then(string);
    let is_alias = |id: &str| id == alias || fast.as_deref() == Some(id);
    if let Some(params) =
        at(&engine, &["model_parameters"]).and_then(|v| v.cast_into::<PyDict>().ok())
    {
        for item in models.iter() {
            if let Some(p) = params.get_item(item.get_item("id")?)? {
                let extra = catalogue.call1((p,))?.cast_into::<PyDict>()?;
                if !extra.is_empty() {
                    let all = at(&item, &["parameters"])
                        .and_then(|d| d.cast_into::<PyDict>().ok())
                        .map(|d| d.copy())
                        .transpose()?
                        .unwrap_or_else(|| PyDict::new(py));
                    all.update(extra.as_mapping())?;
                    item.set_item("parameters", all)?;
                }
            }
        }
    }
    let mut limit = at(&engine, &["limits", "context_window"]).filter(positive);
    if limit.is_none() {
        let mut versions = active.iter().filter_map(string).filter(|s| !is_alias(s));
        if let (Some(id), None) = (versions.next(), versions.next()) {
            limit = models
                .iter()
                .find(|m| is(m, &["id"], &id))
                .and_then(|m| at(&m, &["context_length"]));
        }
    }
    if let Some(limit) = limit.filter(positive) {
        for item in models.iter() {
            if is_alias(item.get_item("id")?.extract()?) {
                item.set_item("context_length", &limit)?;
            }
        }
    }
    Ok(models.clone())
}

pub(super) fn wire(option: &Value<'_>, name: &str) -> String {
    at(option, &["api_id"])
        .and_then(string)
        .filter(|s| !s.is_empty())
        .unwrap_or_else(|| name.to_owned())
}

#[pyfunction]
pub fn discovered_models(options: &Dict<'_>, ids: &Value<'_>) -> PyResult<Vec<String>> {
    let mut aliases = HashMap::new();
    for (key, option) in options.iter() {
        let name = key.extract::<String>()?;
        aliases.insert(wire(&option, &name), name);
    }
    let mut seen = HashSet::new();
    let mut result = vec![];
    for raw in ids.try_iter()? {
        let id = raw?.extract::<String>()?;
        let name = aliases.get(&id).cloned().unwrap_or(id);
        if seen.insert(name.clone()) {
            result.push(name);
        }
    }
    Ok(result)
}

#[pyfunction]
pub fn configured_models<'py>(
    py: Python<'py>,
    config: &Dict<'py>,
    listed: &List<'py>,
    slots: Option<Vec<String>>,
    limit: usize,
) -> PyResult<List<'py>> {
    let out = PyDict::new(py);
    for entry in listed.iter().take(limit) {
        out.set_item(entry.get_item("id")?, entry)?;
    }
    let mut represented = HashSet::new();
    let mut keep = HashSet::new();
    for (section, options) in config.iter() {
        let media = matches!(section.extract::<&str>()?, "photo" | "video");
        for (name, option) in options.cast::<PyDict>()?.iter() {
            let key = name.extract::<String>()?;
            let id = wire(&option, &key);
            keep.insert(key);
            // Операция раздела не заменяет модель чата с тем же API ID.
            if matches!(
                at(&option, &["format"]).and_then(string).as_deref(),
                Some("description" | "upscale_fast" | "upscale_restore")
            ) {
                keep.insert(id.clone());
            }
            let d = PyDict::new(py);
            d.set_item("caps", PyList::empty(py))?;
            if let Some(item) = out.get_item(&id)? {
                d.update(item.cast::<PyDict>()?.as_mapping())?;
            }
            if let Some(item) = out.get_item(&name)? {
                d.update(item.cast::<PyDict>()?.as_mapping())?;
            }
            d.set_item("id", &name)?;
            if let Some(values) = at(&option, &["capabilities"]) {
                let caps = PyDict::new(py);
                for cap in items(d.get_item("caps")?) {
                    caps.set_item(cap.get_item("name")?, cap)?;
                }
                for key in values.try_iter()? {
                    let key = key?;
                    caps.set_item(&key, capability(py, key.extract()?, "catalog")?)?;
                }
                d.set_item("caps", caps.values())?;
            }
            if media
                && slots.as_ref().is_some_and(|s| !s.contains(&id))
                && !at(&option, &["format"]).is_some_and(|s| s.is_truthy().unwrap_or(false))
            {
                d.set_item("absent", true)?;
            }
            out.set_item(name, d)?;
            represented.insert(id);
        }
    }
    // Удаляем служебные ID после переноса метаданных во все их псевдонимы.
    for id in represented.difference(&keep) {
        if out.contains(id)? {
            out.del_item(id)?;
        }
    }
    for id in slots.into_iter().flatten().take(limit) {
        if !represented.contains(&id) && !out.contains(&id)? {
            let entry = PyDict::new(py);
            entry.set_item("id", &id)?;
            entry.set_item("caps", PyList::empty(py))?;
            out.set_item(id, entry)?;
        }
    }
    Ok(out.values())
}

/// Пробный ответ прошёл — у модели возможность `chat` с источником `probe` (или `probe_browser`).
#[pyfunction]
pub fn with_probes<'py>(
    py: Python<'py>,
    entries: &List<'py>,
    probes: &Dict<'py>,
) -> PyResult<List<'py>> {
    let mut have = HashSet::new();
    let out = entries.get_slice(0, entries.len());
    let probe = |p: &Value<'py>| {
        capability(
            py,
            "chat",
            if is(p, &["source"], "browser") {
                "probe_browser"
            } else {
                "probe"
            },
        )
    };
    let ok = |p: &Value<'_>| at(p, &["ok"]).is_some_and(|v| v.is_truthy().unwrap_or(false));
    for d in entries.iter() {
        let id = d.get_item("id")?.extract::<String>()?;
        let caps = PyList::empty(py);
        for c in items(at(&d, &["caps"])) {
            if !matches!(
                at(&c, &["source"]).and_then(string).as_deref(),
                Some("probe" | "probe_browser")
            ) {
                caps.append(c)?;
            }
        }
        if let Some(p) = probes.get_item(&id)?.filter(ok) {
            caps.append(probe(&p)?)?;
        }
        d.set_item("caps", caps)?;
        have.insert(id);
    }
    for (id, p) in probes.iter() {
        if ok(&p) && !have.contains(id.extract::<&str>()?) {
            let extra = PyDict::new(py);
            extra.set_item("id", id)?;
            extra.set_item("caps", PyList::new(py, [probe(&p)?])?)?;
            out.append(extra)?;
        }
    }
    Ok(out)
}
