//! Настройки MCP. На диск и к CLI передаются только проверенные поля.
//! Разбор URL использует тот же urlsplit, что и у вызывающей стороны.
use crate::values::{field, refused};
use pyo3::prelude::*;
use pyo3::types::{PyBool, PyDict, PyList, PyString};
use sha2::{Digest, Sha256};

fn text(value: &Bound<'_, PyAny>, max: usize, empty: bool) -> bool {
    value.is_instance_of::<PyString>()
        && value.len().is_ok_and(|n| n <= max && (empty || n > 0))
        && value
            .extract::<&str>()
            .is_ok_and(|s| !s.bytes().any(|b| b < 32))
}

fn mapping(item: &Bound<'_, PyDict>, key: &str) -> PyResult<bool> {
    let Some(value) = item.get_item(key)? else {
        return Ok(true);
    };
    let Ok(values) = value.cast::<PyDict>() else {
        return Ok(false);
    };
    Ok(values.len() <= 64
        && values.iter().all(|(k, v)| {
            if !text(&k, 128, false) || !text(&v, 8192, true) {
                return false;
            }
            k.extract::<&str>().is_ok_and(|s| {
                !s.contains('=')
                    && (key != "headers"
                        || s.bytes().all(|c| {
                            c.is_ascii_alphanumeric() || b"!#$%&'*+.^_\x60|~-".contains(&c)
                        }))
            })
        }))
}

fn url_ok(url: &Bound<'_, PyAny>) -> PyResult<bool> {
    if !text(url, 8192, false) {
        return Ok(false);
    }
    let u = url
        .py()
        .import("urllib.parse")?
        .call_method1("urlsplit", (url,))?;
    Ok(
        matches!(u.getattr("scheme")?.extract::<&str>(), Ok("http" | "https"))
            && u.getattr("hostname")?.is_truthy()?
            && !u.getattr("port")?.eq(0)?
            && u.getattr("username")?.is_none()
            && u.getattr("password")?.is_none()
            && !u.getattr("fragment")?.is_truthy()?,
    )
}

fn kind(item: &Bound<'_, PyDict>) -> PyResult<String> {
    Ok(match item.get_item("type")? {
        Some(k) => k.extract::<String>().unwrap_or_default(),
        None if item.contains("url")? => "http".into(),
        None => "stdio".into(),
    })
}

fn check_server(item: &Bound<'_, PyDict>, engine: &str) -> PyResult<()> {
    let bad = |msg: &str| refused(item.py(), "invalid", msg);
    let kind = kind(item)?;
    if !matches!(kind.as_str(), "stdio" | "http" | "sse")
        || item
            .get_item("disabled")?
            .is_some_and(|v| !v.is_exact_instance_of::<PyBool>())
    {
        return Err(bad(
            "Тип MCP: stdio, http или sse; disabled — true или false",
        ));
    }
    let known = |allowed: &[&str]| {
        item.keys().iter().all(|k| {
            k.extract::<&str>()
                .is_ok_and(|s| matches!(s, "type" | "disabled") || allowed.contains(&s))
        })
    };
    if kind == "stdio" {
        if !known(&["command", "args", "env"])
            || !text(&field(item, "command")?, 1024, false)
            || item.get_item("args")?.is_some_and(|args| {
                !args
                    .cast::<PyList>()
                    .is_ok_and(|l| l.len() <= 128 && l.iter().all(|v| text(&v, 8192, true)))
            })
            || !mapping(item, "env")?
        {
            return Err(bad(
                "Для stdio задайте command, args (список) и env (объект строк)",
            ));
        }
    } else {
        if !known(&["url", "headers"])
            || !url_ok(&field(item, "url")?).unwrap_or(false)
            || !mapping(item, "headers")?
        {
            return Err(bad(
                "Для HTTP/SSE задайте URL без пароля и headers (объект строк)",
            ));
        }
        if kind == "sse" {
            match engine {
                "codex" => {
                    return Err(bad(
                        "Codex поддерживает stdio и HTTP; для SSE выберите другой движок",
                    ));
                }
                "deepseek" => {
                    return Err(bad(
                        "DeepSeek Harness поддерживает stdio и HTTP; для SSE выберите другой движок",
                    ));
                }
                "antigravity" | "pi" => {
                    return Err(bad("Для этого помощника выберите stdio или HTTP"));
                }
                _ => {}
            }
        }
    }
    Ok(())
}

#[pyfunction]
fn validate_mcp<'py>(
    config: &Bound<'py, PyAny>,
    engine: &Bound<'py, PyAny>,
    engines: &Bound<'py, PyAny>,
    max_servers: usize,
    max_bytes: usize,
) -> PyResult<Bound<'py, PyDict>> {
    let py = config.py();
    let bad = || refused(py, "invalid", "Нужен JSON с объектом mcpServers");
    let config = config.cast::<PyDict>().map_err(|_| bad())?;
    if !engines.contains(engine)? || config.len() != 1 || !config.contains("mcpServers")? {
        return Err(bad());
    }
    let engine = engine.extract::<&str>().map_err(|_| bad())?;
    let count = || {
        refused(
            py,
            "invalid",
            "В mcpServers должно быть не больше 32 серверов",
        )
    };
    let servers = field(config, "mcpServers")?
        .cast_into::<PyDict>()
        .map_err(|_| count())?;
    if servers.len() > max_servers {
        return Err(count());
    }
    for (name, item) in servers.iter() {
        let invalid = || {
            refused(
                py,
                "invalid",
                "Имя MCP: латинские буквы, цифры, _ и -, до 64 знаков",
            )
        };
        if !name.extract::<&str>().is_ok_and(|s| {
            (1..=64).contains(&s.len())
                && s.bytes()
                    .all(|b| b.is_ascii_alphanumeric() || b"_-".contains(&b))
        }) {
            return Err(invalid());
        }
        check_server(item.cast::<PyDict>().map_err(|_| invalid())?, engine)?;
    }
    let options = row!(py,"ensure_ascii"=>true,"allow_nan"=>false);
    if py
        .import("json")?
        .call_method("dumps", (config,), Some(&options))?
        .len()?
        > max_bytes
    {
        return Err(refused(py, "too_large", "Настройки MCP больше 64 КиБ"));
    }
    Ok(config.clone())
}

#[pyfunction]
fn mcp_filename(path: &str, engine: &str) -> String {
    format!("{:x}-{engine}.bin", Sha256::digest(path.as_bytes()))
}

#[pyfunction]
fn mcp_servers<'py>(config: &Bound<'py, PyDict>, engine: &str) -> PyResult<Bound<'py, PyDict>> {
    let py = config.py();
    let result = PyDict::new(py);
    for (name, item) in field(config, "mcpServers")?.cast::<PyDict>()?.iter() {
        let value = item.cast::<PyDict>()?.copy()?;
        let disabled = value
            .call_method1("pop", ("disabled", false))?
            .is_truthy()?;
        if engine == "claude" && disabled {
            continue;
        }
        if engine == "codex" {
            if value.contains("type")? {
                value.del_item("type")?;
            }
            if value.contains("headers")? {
                value.set_item("http_headers", value.call_method1("pop", ("headers",))?)?;
            }
        }
        if engine != "claude" {
            value.set_item("enabled", !disabled)?;
        }
        result.set_item(name, value)?;
    }
    if engine == "codex" && !result.is_empty() {
        Ok(row!(py,"mcp_servers"=>result))
    } else {
        Ok(result)
    }
}

fn pairs<'py>(item: &Bound<'py, PyDict>, name: &str) -> PyResult<Bound<'py, PyList>> {
    let out = PyList::empty(item.py());
    if let Some(v) = item.get_item(name)? {
        for (k, v) in v.cast::<PyDict>()?.iter() {
            out.append(row!(item.py(),"name"=>k,"value"=>v))?;
        }
    }
    Ok(out)
}

#[pyfunction]
fn mcp_acp<'py>(
    config: &Bound<'py, PyDict>,
    info: &Bound<'py, PyDict>,
    http_only: bool,
    unsupported: &str,
) -> PyResult<Bound<'py, PyList>> {
    let py = config.py();
    let capabilities = info
        .call_method1("get", ("agentCapabilities", PyDict::new(py)))?
        .call_method1("get", ("mcpCapabilities", PyDict::new(py)))?
        .cast_into::<PyDict>()?;
    let result = PyList::empty(py);
    for (name, item) in field(config, "mcpServers")?.cast::<PyDict>()?.iter() {
        let item = item.cast::<PyDict>()?;
        if field(item, "disabled")?.is_truthy()? {
            continue;
        }
        let kind = kind(item)?;
        if kind == "stdio" {
            let args = item
                .get_item("args")?
                .unwrap_or_else(|| PyList::empty(py).into_any());
            result.append(
                row!(py,"name"=>name,"command"=>item.as_any().get_item("command")?,
                "args"=>args,"env"=>pairs(item,"env")?),
            )?;
        } else {
            let transport = if http_only { "http" } else { kind.as_str() };
            if !field(&capabilities, transport)?.is(PyBool::new(py, true)) {
                return Err(refused(py, "unsupported", unsupported));
            }
            result.append(
                row!(py,"name"=>name,"type"=>transport,"url"=>item.as_any().get_item("url")?,
                "headers"=>pairs(item,"headers")?),
            )?;
        }
    }
    Ok(result)
}

pub(crate) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(validate_mcp, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_filename, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_servers, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_acp, m)?)
}
