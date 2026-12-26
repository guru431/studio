//! Итеративный обход JSON, включая ключи объектов. Оставляем правила re сервера с проверками контекста.
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PyString};
use std::net::Ipv6Addr;
type Value<'py> = Bound<'py, PyAny>;
type Patterns<'py> = (Value<'py>, Value<'py>, Value<'py>, Value<'py>);
type Rules<'py> = (Value<'py>, Value<'py>, Value<'py>);

fn address(text: &Value<'_>, patterns: &Patterns<'_>, rules: &Rules<'_>) -> PyResult<bool> {
    let (direct, ipv6, host, idn) = patterns;
    let (zones, extensions, second) = rules;
    if !direct.call_method1("search", (text,))?.is_none() {
        return Ok(true);
    }
    if text.contains(":")? {
        for found in ipv6.call_method1("finditer", (text,))?.try_iter()? {
            let group = found?.call_method1("group", (1,))?;
            let candidate = group.extract::<&str>()?.trim_end_matches('.');
            // Вердикт ipaddress для смешанной записи сохраняет особенности установленного Python.
            if !candidate.contains('.') && candidate.parse::<Ipv6Addr>().is_ok() {
                return Ok(true);
            }
            if candidate.contains('.') {
                match text
                    .py()
                    .import("ipaddress")?
                    .call_method1("IPv6Address", (candidate,))
                {
                    Ok(_) => return Ok(true),
                    Err(e) if e.is_instance_of::<PyValueError>(text.py()) => (),
                    Err(e) => return Err(e),
                }
            }
        }
    }
    if !text.contains(".")? {
        return Ok(false);
    }
    for found in host.call_method1("finditer", (text,))?.try_iter()? {
        let found = found?;
        let name = found
            .call_method1("group", (1,))?
            .extract::<String>()?
            .to_lowercase();
        let mut labels = name.rsplit('.');
        let zone = labels.next().unwrap_or_default();
        let parent = labels.next().unwrap_or_default();
        if zones.contains(zone)?
            || (found.call_method1("group", (3,))?.is_truthy()? && !extensions.contains(zone)?)
            || (labels.next().is_some() && second.contains(parent)?)
        {
            return Ok(true);
        }
    }
    for found in idn.call_method1("finditer", (text,))?.try_iter()? {
        if !found?
            .call_method1("group", (1,))?
            .call_method0("isascii")?
            .is_truthy()?
        {
            return Ok(true);
        }
    }
    Ok(false)
}

#[pyfunction]
pub fn argument_url(value: &Value<'_>, patterns: Patterns<'_>, rules: Rules<'_>) -> PyResult<bool> {
    let mut pending = vec![value.clone()];
    while let Some(node) = pending.pop() {
        if node.is_instance_of::<PyString>() {
            if address(&node, &patterns, &rules)? {
                return Ok(true);
            }
        } else if let Ok(map) = node.cast::<PyDict>() {
            for (key, value) in map {
                pending.push(key);
                pending.push(value);
            }
        } else if let Ok(list) = node.cast::<PyList>() {
            pending.extend(list.iter());
        }
    }
    Ok(false)
}
