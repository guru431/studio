//! Проверка форматов после допуска сессии, до продления её срока.
use crate::access::hex;
use crate::values::{field, refused};
use pyo3::prelude::*;
use pyo3::types::{PyBool, PyDict, PyInt, PyList, PyString};

mod desktop;

fn integer(value: &Bound<'_, PyAny>) -> bool {
    value.is_exact_instance_of::<PyInt>()
}

fn identifier(value: &Bound<'_, PyAny>, size: usize) -> bool {
    value.extract::<&str>().is_ok_and(|s| hex(s, size))
}

fn chat_id(s: &str) -> bool {
    s.len() == 36
        && s.bytes().enumerate().all(|(i, b)| {
            if matches!(i, 8 | 13 | 18 | 23) {
                b == b'-'
            } else {
                b.is_ascii_digit() || (b'a'..=b'f').contains(&b)
            }
        })
}

// В путях Windows могут встречаться одиночные суррогаты. Проверяем управляющие
// символы ASCII отдельно от пригодности строки для преобразования в UTF-8.
fn clean(value: &Bound<'_, PyAny>, min: usize, max: usize) -> PyResult<bool> {
    if !value.is_instance_of::<PyString>() || !(min..=max).contains(&value.len()?) {
        return Ok(false);
    }
    if let Ok(s) = value.extract::<&str>() {
        return Ok(!s.bytes().any(|b| b < 32));
    }
    let bytes = value.call_method1("encode", ("utf-8", "surrogatepass"))?;
    Ok(!bytes
        .cast::<pyo3::types::PyBytes>()?
        .as_bytes()
        .iter()
        .any(|&b| b < 32))
}

#[pyfunction]
fn request_field(
    op: &str,
    name: &str,
    value: &Bound<'_, PyAny>,
    limits: &Bound<'_, PyAny>,
    title_max: usize,
    image_count: usize,
    text_max: usize,
) -> PyResult<bool> {
    let none = value.is_none();
    let string = value.is_instance_of::<PyString>();
    let flag = value.is_exact_instance_of::<PyBool>();
    Ok(match name {
        "ticket" => identifier(value, 32),
        "expected" => (none && op == "read_part") || identifier(value, 64),
        "offset" if op == "read_part" => {
            integer(value) && value.ge(0)? && value.le(limits.getattr("FILE_PREVIEW_MAX")?)?
        }
        "idempotency_key" | "chat" => value.extract::<&str>().is_ok_and(chat_id),
        "installation" => none || identifier(value, 24),
        "operation" => matches!(
            value.extract::<&str>(),
            Ok("create_file" | "create_dir" | "move" | "delete")
        ),
        "data" => {
            string && value.len()? <= limits.getattr("RAW_MAX")?.extract::<usize>()?.div_ceil(3) * 4
        }
        "replace" => flag,
        "refresh" | "remote" | "code_size" | "metadata_only" | "reasons" | "revisions" => {
            none || flag
        }
        "query" => clean(value, 0, 200)?,
        "title" => clean(value, 1, title_max)? && value.eq(value.call_method0("strip")?)?,
        "message_id" => (none && op == "chat_fork") || clean(value, 1, 100)?,
        "index" => integer(value) && value.ge(0)? && value.lt(image_count)?,
        "project" | "root" => identifier(value, 16),
        "before" => none || (integer(value) && value.ge(0)?),
        "limit" => integer(value) && value.ge(1)? && value.le(100)?,
        "text" => string && (op == "save" || value.len()? <= text_max),
        "version" if op == "queue_edit" => integer(value) && value.ge(1)?,
        "version" => identifier(value, 64),
        "request_id" => value.extract::<&str>().is_ok_and(|s| {
            (1..=64).contains(&s.len())
                && s.bytes()
                    .all(|b| b.is_ascii_alphanumeric() || matches!(b, b'_' | b'-'))
        }),
        _ => return Err(pyo3::exceptions::PyAssertionError::new_err(name.to_owned())),
    })
}

fn options(
    frame: &Bound<'_, PyDict>,
    engine: &str,
    shared: bool,
    features: &Bound<'_, PyAny>,
) -> PyResult<bool> {
    let mode = field(frame, "agent_mode")?;
    let dirs = field(frame, "additional_directories")?;
    if mode.is_none() && dirs.is_none() {
        return Ok(true);
    }
    if !matches!(engine, "opencode" | "antigravity")
        || (engine == "antigravity" && (!mode.is_none() || !features.contains("directories")?))
        || (!mode.is_none() && !clean(&mode, 1, 100)?)
    {
        return Ok(false);
    }
    if dirs.is_none() {
        return Ok(true);
    }
    let Ok(dirs) = dirs.cast::<PyList>() else {
        return Ok(false);
    };
    if shared || dirs.len() > 8 {
        return Ok(false);
    }
    let path = frame.py().import("pathlib")?.getattr("Path")?;
    for p in dirs.iter() {
        if !clean(&p, 1, 1024)?
            || p.contains("*")?
            || p.contains("?")?
            || !path
                .call1((&p,))?
                .call_method0("is_absolute")?
                .is_truthy()?
        {
            return Ok(false);
        }
    }
    Ok(true)
}

fn backend_flags<'py>(
    frame: &Bound<'py, PyDict>,
    backend: &Bound<'py, PyAny>,
    op: &str,
    shared: bool,
) -> PyResult<Bound<'py, PyAny>> {
    let py = frame.py();
    let catalog = backend.getattr("catalog")?;
    let flags = if catalog.is_truthy()? {
        catalog.call_method1("get", ("features", pyo3::types::PyTuple::empty(py)))?
    } else {
        pyo3::types::PyTuple::empty(py).into_any()
    };
    let access = field(frame, "access")?;
    if matches!(op, "subagents" | "subagent_history") && shared {
        return Err(refused(py, "closed", ""));
    }
    if (matches!(op, "subagents" | "subagent_history") && !flags.contains("subagents")?)
        || (matches!(op, "mcp_get" | "mcp_save") && !flags.contains("mcp")?)
        || (!access.is_none() && !access.eq("default")? && !flags.contains("rights")?)
    {
        return Err(refused(py, "unsupported", ""));
    }
    if shared && access.eq("danger-full-access")? {
        return Err(refused(py, "closed", ""));
    }
    Ok(flags)
}

// Сохраняем порядок отказов. Проверки путей, масок зеркала и имён выполняют
// соответствующие адаптеры. Значения Studio CLI сверяются с профилем при входе.
#[pyfunction]
fn request_backend<'py>(
    agent: &Bound<'py, PyAny>,
    frame: &Bound<'py, PyDict>,
    op: &str,
    fields: Vec<String>,
    names: &Bound<'py, PyDict>,
    permissions: &Bound<'py, PyAny>,
) -> PyResult<Bound<'py, PyAny>> {
    let py = agent.py();
    let invalid = || refused(py, "invalid", "");
    let window = field(frame, "window")?;
    let actor = field(frame, "actor")?;
    if (!window.is_none() && !identifier(&window, 32))
        || (!actor.is_none() && (!integer(&actor) || !actor.gt(0)?))
    {
        return Err(invalid());
    }
    let shared = !field(frame, "shared_projects")?.is_none();
    let raw = frame.call_method1("get", ("engine", "claude"))?;
    let engine = raw.extract::<&str>().map_err(|_| invalid())?;
    if let Some(id) = frame.get_item("replace_message_id")? {
        if op != "turn" || engine != "codex" || !clean(&id, 1, 100)? {
            return Err(invalid());
        }
        if shared {
            return Err(refused(py, "closed", ""));
        }
    }
    let access = field(frame, "access")?;
    if shared && matches!(op, "state" | "turn") && access.eq("danger-full-access")? {
        return Err(refused(py, "closed", ""));
    }
    let backend = agent
        .getattr("backends")?
        .cast_into::<PyDict>()?
        .get_item(engine)?
        .ok_or_else(invalid)?;
    if engine == "pi" && matches!(op, "subagents" | "subagent_history" | "usage") {
        return Err(refused(py, "unsupported", ""));
    }
    if op == "usage_reset" && (!frame.contains("engine")? || !matches!(engine, "claude" | "codex"))
    {
        return Err(invalid());
    }
    if op == "models" && engine == "claude" && agent.getattr("claude_probe")?.is_none() {
        return Err(refused(py, "unsupported", ""));
    }
    if engine == "studio"
        && (backend.getattr("cli_path")?.is_none()
            || matches!(op, "models" | "usage" | "mcp_get" | "mcp_save"))
    {
        return Err(refused(
            py,
            "unsupported",
            "Studio CLI не установлен или операция недоступна",
        ));
    }
    if !matches!(engine, "claude" | "studio")
        && (backend.is_none() || (backend.getattr("catalog")?.is_none() && op != "models"))
    {
        let message = backend
            .getattr("unavailable_message")
            .ok()
            .and_then(|v| v.extract::<String>().ok())
            .filter(|s| !s.is_empty());
        let fallback = field(names, engine)?.extract::<String>()?;
        return Err(refused(
            py,
            "unsupported",
            &message.unwrap_or_else(|| format!("{fallback} не найден на компьютере")),
        ));
    }
    let features = if matches!(engine, "antigravity" | "pi") {
        backend_flags(frame, &backend, op, shared)?
    } else {
        py.None().into_bound(py)
    };
    for name in fields {
        let name = name.as_str();
        let value = field(frame, name)?;
        if name == "access"
            && !permissions
                .call_method1("valid", (engine, &value))?
                .is_truthy()?
        {
            return Err(invalid());
        }
        if matches!(name, "model" | "effort") && engine != "claude" {
            if engine == "studio" || value.is_none() {
                continue;
            }
            if !value.is_instance_of::<PyString>() {
                return Err(invalid());
            }
            let allowed = if name == "model" {
                let mut found = false;
                for model in backend.getattr("models")?.try_iter()? {
                    if model?.get_item("id")?.eq(&value)? {
                        found = true;
                        break;
                    }
                }
                found
            } else {
                backend.getattr("efforts")?.contains(&value)?
            };
            if !allowed {
                return Err(invalid());
            }
        } else if !agent
            .call_method1("_field", (op, name, &value))?
            .is_truthy()?
        {
            return Err(invalid());
        }
    }
    if matches!(op, "state" | "turn") && !options(frame, engine, shared, &features)? {
        return Err(invalid());
    }
    if op.starts_with("desktop_") {
        desktop::check_fields(op, frame)?;
    }
    Ok(backend)
}

#[pyfunction]
fn scoped_response<'py>(
    op: &str,
    result: &Bound<'py, PyDict>,
    scope: &Bound<'py, PyAny>,
) -> PyResult<Bound<'py, PyDict>> {
    let key = match op {
        "projects" => "pid",
        "activity" => "project",
        _ => return Ok(result.clone()),
    };
    if scope.is_none() {
        return Ok(result.clone());
    }
    let out = result.copy()?;
    let visible = PyList::empty(result.py());
    if let Some(items) = result.get_item("items")? {
        for item in items.try_iter()? {
            let item = item?.cast_into::<PyDict>()?;
            if scope.contains(field(&item, key)?)? {
                let copy = item.copy()?;
                if copy.contains("dir")? {
                    copy.del_item("dir")?;
                }
                visible.append(copy)?;
            }
        }
    }
    out.set_item("items", visible)?;
    Ok(out)
}

#[pyfunction]
fn watched_windows(watched: &Bound<'_, PyAny>, max: usize) -> bool {
    watched
        .cast::<PyList>()
        .is_ok_and(|list| list.len() <= max && list.iter().all(|id| identifier(&id, 32)))
}

pub(crate) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(watched_windows, m)?)?;
    m.add_function(wrap_pyfunction!(request_field, m)?)?;
    m.add_function(wrap_pyfunction!(request_backend, m)?)?;
    m.add_function(wrap_pyfunction!(scoped_response, m)?)?;
    desktop::register(m)
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn chat_uuid_uses_lowercase_ascii() {
        assert!(chat_id("12345678-9abc-0000-def1-000000000000"));
        assert!(!chat_id("12345678-9abc-0000-DEF1-000000000000"));
        assert!(!chat_id("1234567-89abc-0000-def1-000000000000"));
    }
}
