//! Метаданные опубликованных сборок и адреса из снимка компьютера.
use crate::computers::{computer_snapshot, text};
use crate::schema::{at, is, items};
use crate::text::trim;
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyInt, PyString};
use regex::{Regex, bytes};
use std::sync::LazyLock;

type Value<'py> = Bound<'py, PyAny>;

static VERSION: LazyLock<Regex> =
    LazyLock::new(|| Regex::new(r"^[0-9]{1,5}(?:\.[0-9]{1,5}){2}$").unwrap());

fn hex(s: &str, len: usize) -> bool {
    s.len() == len && s.bytes().all(|b| matches!(b, b'0'..=b'9' | b'a'..=b'f'))
}

#[pyfunction]
pub fn android_manifest(data: &Value<'_>, size: u64) -> bool {
    let Ok(fields) = data.cast::<PyDict>() else {
        return false;
    };
    let integer = |key, min: i32| {
        at(data, &[key])
            .is_some_and(|n| n.is_exact_instance_of::<PyInt>() && n.ge(min).unwrap_or(false))
    };
    fields.len() == 8
        && fields.contains("sha256").unwrap_or(false)
        && is(data, &["package"], "studio.agent.android")
        && at(data, &["size"]).is_some_and(|n| n.eq(size).unwrap_or(false))
        && text(data, "version").is_some_and(|v| VERSION.is_match(&v))
        && integer("version_code", 1)
        && integer("min_api", 30)
        && text(data, "revision").is_some_and(|s| hex(&s, 40))
        && text(data, "certificate_sha256").is_some_and(|s| hex(&s, 64))
}

#[pyfunction]
pub fn agent_zip_release<'py>(
    py: Python<'py>,
    source: &[u8],
    digest: &str,
    size: u64,
) -> PyResult<Bound<'py, PyDict>> {
    static LINE: LazyLock<bytes::Regex> =
        LazyLock::new(|| bytes::Regex::new(r#"(?m)^VERSION = "([0-9.]+)"\r?$"#).unwrap());
    let version = LINE
        .captures(source)
        .and_then(|caps| std::str::from_utf8(caps.get(1)?.as_bytes()).ok())
        .filter(|s| VERSION.is_match(s))
        .ok_or_else(|| PyValueError::new_err("version"))?;
    Ok(obj!(py, "version"=>version, "sha256"=>digest, "size"=>size))
}

#[pyfunction]
pub fn approved_digest(source: &str) -> PyResult<&str> {
    let digest = trim(source);
    if hex(digest, 64) {
        Ok(digest)
    } else {
        Err(PyValueError::new_err(()))
    }
}

// Сохраняем правила is_global и каноническую запись IPv6 текущей версии Python.
fn ip<'py>(
    parse: &Value<'py>,
    value: &Value<'py>,
    external: bool,
) -> PyResult<Option<Bound<'py, PyString>>> {
    if !value.is_instance_of::<PyString>() || value.len()? > 80 {
        return Ok(None);
    }
    let address = match parse.call1((value,)) {
        Ok(v) => v,
        Err(e) if e.is_instance_of::<PyValueError>(parse.py()) => return Ok(None),
        Err(e) => return Err(e),
    };
    if external && !address.getattr("is_global")?.is_truthy()? {
        return Ok(None);
    }
    Ok(Some(address.str()?))
}

#[pyfunction]
pub fn computer_details<'py>(
    data: &Bound<'py, PyDict>,
    connection_ip: &Value<'py>,
) -> PyResult<Bound<'py, PyDict>> {
    let py = data.py();
    let result = computer_snapshot(data)?;
    let parse = py.import("ipaddress")?.getattr("ip_address")?;
    let mut external = match data.get_item("external_ip")? {
        Some(value) => ip(&parse, &value, true)?,
        None => None,
    };
    if external.is_none() {
        external = ip(&parse, connection_ip, true)?;
    }
    result.set_item("external_ip", external)?;
    let internal = PyDict::new(py);
    for value in items(data.get_item("internal_ips")?).take(128) {
        if let Some(address) = ip(&parse, &value, false)? {
            internal.set_item(address, py.None())?;
        }
    }
    result.set_item("internal_ips", internal.keys())?;
    Ok(result)
}
