//! Серверная сторона hello. Ограничения имён и возможностей общие с формами настроек.
use crate::schema::{at, is};
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyBool, PyDict, PyInt, PyList, PyString, PyTuple};

type Value<'py> = Bound<'py, PyAny>;
type Dict<'py> = Bound<'py, PyDict>;
type List<'py> = Bound<'py, PyList>;

fn bad() -> PyErr {
    PyValueError::new_err("hello")
}

fn required<'py>(row: &Value<'py>, key: &str) -> PyResult<Value<'py>> {
    at(row, &[key]).ok_or_else(bad)
}

fn bounded<'py>(s: Value<'py>, limit: usize) -> PyResult<Value<'py>> {
    if s.is_instance_of::<PyString>() && s.len()? <= limit {
        Ok(s)
    } else {
        Err(bad())
    }
}

fn array<'py>(row: &Value<'py>, key: &str, limit: usize) -> PyResult<List<'py>> {
    required(row, key)?
        .cast_into::<PyList>()
        .ok()
        .filter(|v| v.len() <= limit)
        .ok_or_else(bad)
}

fn check(pattern: &Value<'_>, value: &Value<'_>) -> PyResult<()> {
    if !value.is_instance_of::<PyString>() || pattern.call_method1("fullmatch", (value,))?.is_none()
    {
        return Err(bad());
    }
    Ok(())
}

fn efforts<'py>(row: &Value<'py>, rule: &Value<'py>) -> PyResult<List<'py>> {
    let known = rule.cast::<PyTuple>().ok();
    let raw = array(
        row,
        "efforts",
        if known.is_some() { usize::MAX } else { 100 },
    )?;
    let levels = PyDict::new(row.py());
    for v in raw.iter() {
        if let Some(known) = known {
            if !v.is_instance_of::<PyString>() || !known.contains(&v)? {
                return Err(bad());
            }
        } else {
            check(rule, &v)?;
        }
        levels.set_item(v, row.py().None())?;
    }
    Ok(levels.keys())
}

fn settings<'py>(catalog: &Value<'py>, reasons: &Bound<'py, PyTuple>) -> PyResult<Dict<'py>> {
    let py = catalog.py();
    let row = required(catalog, "settings")?;
    let profile = required(&row, "profile")?;
    if !profile.is_none() && !profile.eq("web")? && !profile.eq("desktop")? {
        return Err(bad());
    }
    let applied = PyList::empty(py);
    for v in array(&row, "applied", 100)?.iter() {
        applied.append(bounded(v, 100)?)?;
    }
    let skipped = PyList::empty(py);
    for v in array(&row, "skipped", 100)?.iter() {
        let reason = required(&v, "reason")?;
        if !reasons.contains(&reason)? {
            return Err(bad());
        }
        skipped.append(obj!(py,"name"=>bounded(required(&v,"name")?,100)?,"reason"=>reason))?;
    }
    Ok(obj!(py,"profile"=>profile,"applied"=>applied,"skipped"=>skipped))
}

fn catalog<'py>(raw: &Value<'py>, engine: &str, rules: &Value<'py>) -> PyResult<Option<Dict<'py>>> {
    let py = raw.py();
    let (maximum, pattern, allowed, default_limit) =
        rules.extract::<(usize, Value<'_>, Value<'_>, usize)>()?;
    let levels = efforts(raw, &allowed)?;
    let models = PyList::empty(py);
    for row in array(raw, "models", maximum)?.iter() {
        let id = required(&row, "id")?;
        check(&pattern, &id)?;
        let item = obj!(py,"id"=>id,"label"=>bounded(required(&row,"label")?,100)?);
        if engine == "codex" && at(&row, &["efforts"]).is_some() {
            let own = efforts(&row, &allowed)?;
            for e in own.iter() {
                if !levels.contains(&e)? {
                    levels.append(e)?;
                }
            }
            item.set_item("efforts", own)?;
        }
        models.append(item)?;
    }
    if engine == "antigravity" && models.is_empty() {
        return Ok(None);
    }
    let version = if engine == "claude" {
        "cc_version"
    } else {
        "version"
    };
    let result = PyDict::new(py);
    result.set_item(version, bounded(required(raw, version)?, 64)?)?;
    result.set_item("models", models)?;
    result.set_item("efforts", levels)?;
    if let Some(defaults) = at(raw, &["defaults"]).and_then(|v| v.cast_into::<PyDict>().ok()) {
        let kept = PyDict::new(py);
        for (k, v) in defaults.iter() {
            if matches!(
                k.extract::<&str>().ok(),
                Some("access" | "model" | "effort")
            ) && (v.is_none() || v.is_instance_of::<PyString>() && v.len()? <= default_limit)
            {
                kept.set_item(k, v)?;
            }
        }
        result.set_item("defaults", kept)?;
    }
    Ok(Some(result))
}

#[pyfunction]
pub fn bridge_hello<'py>(
    frame: &Value<'py>,
    flags: &Bound<'py, PyTuple>,
    catalogs: &Dict<'py>,
    features: &Dict<'py>,
    reasons: &Bound<'py, PyTuple>,
    version: &Value<'py>,
) -> PyResult<Dict<'py>> {
    let v = required(frame, "v")?;
    let pin = required(frame, "has_pin")?;
    if !is(frame, &["t"], "hello")
        || !v.is_exact_instance_of::<PyInt>()
        || !v.eq(1)?
        || !pin.is_exact_instance_of::<PyBool>()
    {
        return Err(bad());
    }
    let result = catalog(frame, "claude", &required(catalogs, "claude")?)?.ok_or_else(bad)?;
    result.set_item(
        "projects_root",
        bounded(required(frame, "projects_root")?, 1024)?,
    )?;
    result.set_item("has_pin", pin)?;
    if let Some(platform) = at(frame, &["platform"]) {
        if !matches!(
            platform.extract::<&str>().ok(),
            Some("win32" | "darwin" | "linux" | "android")
        ) {
            return Err(bad());
        }
        result.set_item("platform", platform)?;
    }
    if let Some(agent) = at(frame, &["agent_version"]) {
        check(version, &agent)?;
        result.set_item("agent_version", agent)?;
    }
    for key in flags.iter() {
        if let Some(value) = at(frame, &[key.extract()?]) {
            if !value.is_exact_instance_of::<PyBool>() {
                return Err(bad());
            }
            result.set_item(key, value)?;
        }
    }
    if let Some(install) = at(frame, &["studio_install"]) {
        if !matches!(
            install.extract::<&str>().ok(),
            Some("available" | "outdated" | "installing" | "ready" | "error")
        ) {
            return Err(bad());
        }
        result.set_item("studio", install.eq("ready")?)?;
        result.set_item("studio_install", install)?;
    }
    if let Some(limits) = at(frame, &["limits"]) {
        let number = |k| {
            at(&limits, &[k])
                .filter(|v| v.is_exact_instance_of::<PyInt>())
                .and_then(|v| v.extract::<u8>().ok())
                .ok_or_else(bad)
        };
        let (images, attachments) = (number("images")?, number("attachments")?);
        if images == 0 || images > attachments || attachments > 100 {
            return Err(bad());
        }
        result.set_item(
            "limits",
            obj!(frame.py(),"images"=>images,"attachments"=>attachments),
        )?;
    }
    for (name, rules) in catalogs.iter() {
        let engine = name.extract::<&str>()?;
        if engine == "claude" {
            continue;
        }
        let Some(raw) = at(frame, &[engine]) else {
            continue;
        };
        let Some(entry) = catalog(&raw, engine, &rules)? else {
            continue;
        };
        if engine == "deepseek" {
            entry.set_item("settings", settings(&raw, reasons)?)?;
        }
        if let (Some(allowed), Some(list)) = (
            features.get_item(engine)?,
            at(&raw, &["features"]).and_then(|v| v.cast_into::<PyList>().ok()),
        ) {
            let provided = list.get_slice(0, list.len().min(32));
            let keep = PyList::empty(frame.py());
            for item in allowed.try_iter()? {
                let item = item?;
                if provided.contains(&item)? {
                    keep.append(item)?;
                }
            }
            entry.set_item("features", keep)?;
        }
        result.set_item(engine, entry)?;
    }
    Ok(result)
}
