//! Выбор из связей, отобранных сервером, и поля каталога без служебных путей или проб.
use crate::models::wire;
use crate::schema::{at, is, string};
use crate::text::trim;
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList};
use std::collections::HashSet;

type Value<'py> = Bound<'py, PyAny>;
type Dict<'py> = Bound<'py, PyDict>;
type Pair<'py> = (Value<'py>, Value<'py>);

#[pyfunction]
pub fn section_default<'py>(
    eligible: &Value<'py>,
    row: &Value<'py>,
) -> PyResult<Option<Pair<'py>>> {
    select_default(eligible, row, None)
}

pub(super) fn select_default<'py>(
    eligible: &Value<'py>,
    row: &Value<'py>,
    dropped: Option<&Value<'py>>,
) -> PyResult<Option<Pair<'py>>> {
    let mut first = None;
    for link in eligible.try_iter()? {
        let link = link?;
        let conn = link.getattr("connection")?;
        let models = link.getattr("models")?;
        if let Some(check) = dropped {
            if !models.is_truthy()?
                || (conn.getattr("shared")?.is_truthy()? && check.call1((&conn,))?.is_truthy()?)
            {
                continue;
            }
        }
        if !row.is_none()
            && conn.getattr("id")?.eq(row.get_item("connection_id")?)?
            && models.contains(row.get_item("model")?)?
        {
            return Ok(Some((conn, row.get_item("model")?)));
        }
        if first.is_none() && models.is_truthy()? {
            first = Some((conn, models.get_item(0)?));
        }
    }
    Ok(first)
}

#[pyfunction]
pub fn section_pair<'py>(
    available: &Value<'py>,
    chosen: Option<Pair<'py>>,
    connection_id: &Value<'py>,
    model: &Value<'py>,
) -> PyResult<Option<Pair<'py>>> {
    let mut first = None;
    for link in available.try_iter()? {
        let link = link?;
        let conn = link.getattr("connection")?;
        let id = conn.getattr("id")?;
        if !connection_id.is_none() && !id.eq(connection_id)? {
            continue;
        }
        let models = link.getattr("models")?;
        let preferred = match &chosen {
            Some((default, _)) => id.eq(default.getattr("id")?)?,
            None => false,
        };
        let name = match &chosen {
            _ if model.is_truthy()? => model.clone(),
            Some((_, name)) if preferred && !connection_id.is_none() => name.clone(),
            _ if models.is_truthy()? => models.get_item(0)?,
            _ => continue,
        };
        if name.is_truthy()? && models.contains(&name)? {
            if preferred {
                return Ok(Some((conn, name)));
            }
            if first.is_none() {
                first = Some((conn, name));
            }
        }
    }
    Ok(first)
}

#[pyfunction]
pub fn checked_models(models: &Value<'_>, limit: usize, maximum: usize) -> PyResult<Vec<String>> {
    let mut out = Vec::new();
    let mut seen = HashSet::new();
    for model in models.try_iter()? {
        let raw = model?;
        let name = raw.extract::<&str>().map(trim).unwrap_or_default();
        if name.is_empty()
            || name.chars().count() > limit
            || name.chars().any(|c| c < ' ')
            || !seen.insert(name.to_owned())
        {
            return Err(PyValueError::new_err(format!(
                "модель — от 1 до {limit} знаков, без повторов"
            )));
        }
        out.push(name.to_owned());
    }
    if out.len() > maximum {
        return Err(PyValueError::new_err(format!(
            "отмечено больше {maximum} моделей"
        )));
    }
    Ok(out)
}

#[pyfunction]
pub fn section_catalog(options: &Dict<'_>, ids: &Value<'_>) -> PyResult<Vec<String>> {
    let mut out = Vec::new();
    for id in ids.try_iter()? {
        let id = id?.extract::<String>()?;
        if !matches!(
            at(options, &[&id, "format"]).and_then(string).as_deref(),
            Some("description" | "upscale_fast" | "upscale_restore")
        ) {
            out.push(id);
        }
    }
    Ok(out)
}

#[pyfunction]
pub fn slot_models(
    ids: Vec<String>,
    options: &Dict<'_>,
    sibling: &Dict<'_>,
) -> PyResult<Vec<String>> {
    let mut other = HashSet::new();
    for (model, option) in sibling {
        other.insert(wire(&option, model.extract()?));
    }
    for (model, option) in options {
        other.remove(&wire(&option, model.extract()?));
    }
    Ok(ids.into_iter().filter(|id| !other.contains(id)).collect())
}

fn photo_operations(options: &Dict<'_>) -> PyResult<Vec<&'static str>> {
    let mut selected = HashSet::new();
    for (_, option) in options {
        if is(&option, &["format"], "description") {
            if let Some(caps) = at(&option, &["capabilities"]) {
                for cap in ["describe", "translate"] {
                    if caps.contains(cap)? {
                        selected.insert(cap);
                    }
                }
            }
        }
        for op in ["upscale_fast", "upscale_restore"] {
            if is(&option, &["format"], op) {
                selected.insert(op);
            }
        }
    }
    Ok(["describe", "translate", "upscale_fast", "upscale_restore"]
        .into_iter()
        .filter(|op| selected.contains(op))
        .collect())
}

#[pyfunction]
pub fn section_fields<'py>(
    section: &str,
    models: Vec<String>,
    options: &Dict<'py>,
    kind: &str,
    proxied: bool,
    s06: bool,
) -> PyResult<Dict<'py>> {
    let py = options.py();
    let labels = PyDict::new(py);
    let mut strength = Vec::new();
    let mut masks = Vec::new();
    let mut seed = Vec::new();
    let mut russian = Vec::new();
    let details = PyDict::new(py);
    for name in &models {
        if let Some(label) = at(options, &[name, "label"]) {
            if label.is_truthy()? {
                labels.set_item(name, label)?;
            }
        }
        let caps = at(options, &[name, "capabilities"]).filter(|v| !v.is_none());
        let permits = |cap: &str, default| caps.as_ref().map_or(Ok(default), |v| v.contains(cap));
        match section {
            "photo" => {
                if kind == "srvllm" {
                    if permits("strength", false)? {
                        strength.push(name);
                    }
                    if permits("mask", true)? {
                        masks.push(name);
                    }
                    if permits("seed", true)? {
                        seed.push(name);
                    }
                }
                if let Some(sizes) = at(options, &[name, "image_sizes"]) {
                    if sizes.is_truthy()? {
                        details.set_item(name, sizes)?;
                    }
                }
            }
            "video" if options.contains(name)? => {
                details.set_item(name, obj!(py, "native" => is(options, &[name, "format"], "video_native"),
                                              "fixed_seconds" => at(options, &[name, "fixed_seconds"])))?;
            }
            "dictation" | "transcribe" if permits("dictation_ru", false)? => russian.push(name),
            "speech" if kind == "openai" && !s06 => {
                if let Some(voices) = at(options, &[name, "voices"]) {
                    if voices.is_truthy()? {
                        details.set_item(name, voices)?;
                    }
                }
            }
            _ => (),
        }
    }
    let out = obj!(py, "model_labels" => labels);
    match section {
        "photo" => {
            out.set_item("strength_models", strength)?;
            out.set_item("mask_models", masks)?;
            if !details.is_empty() {
                out.set_item("image_sizes", details)?;
            }
            out.set_item("seed_models", seed)?;
            let operations = if kind == "srvllm" && proxied {
                photo_operations(options)?
            } else {
                vec![]
            };
            out.set_item("operations", operations)?;
        }
        "video" => out.set_item("video_options", details)?,
        "dictation" | "transcribe" => out.set_item("russian_only", russian)?,
        "speech" => out.set_item("preset_voices", details)?,
        _ => (),
    }
    Ok(out)
}

#[pyfunction]
pub fn section_caps<'py>(
    granted: &Value<'py>,
    models: Vec<String>,
    options: &Dict<'py>,
) -> PyResult<Dict<'py>> {
    let py = options.py();
    let result = PyDict::new(py);
    for model in granted.try_iter()? {
        let model = model?;
        let names = PyList::empty(py);
        for cap in model.get_item("caps")?.try_iter()? {
            names.append(cap?.get_item("name")?)?;
        }
        result.set_item(model.get_item("id")?, names)?;
    }
    for name in models {
        if let Some(caps) = at(options, &[&name, "capabilities"]) {
            result.set_item(name, caps)?;
        }
    }
    Ok(result)
}
