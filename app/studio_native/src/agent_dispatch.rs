//! Совместимость просьб с каналом моста, выбор движка и фильтрация ответа.
use crate::{
    device_catalog::hex_id,
    event_feed::without_overlay,
    schema::{at, is},
};
use pyo3::exceptions::{PyKeyError, PyUnicodeEncodeError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{PyBool, PyDict, PyFloat, PyInt, PyList, PyString, PyTuple};
use std::collections::HashSet;

type Value<'py> = Bound<'py, PyAny>;
type Dict<'py> = Bound<'py, PyDict>;

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(bridge_arguments, m)?)?;
    m.add_function(wrap_pyfunction!(bridge_window, m)?)?;
    m.add_function(wrap_pyfunction!(bridge_options, m)?)?;
    m.add_function(wrap_pyfunction!(bridge_visible, m)?)?;
    m.add_function(wrap_pyfunction!(bridge_engine, m)?)?;
    m.add_function(wrap_pyfunction!(engine_error, m)?)?;
    m.add_function(wrap_pyfunction!(usage_options, m)?)?;
    m.add_function(wrap_pyfunction!(software_options, m)?)?;
    Ok(())
}

// Проверяем строки в ключах и значениях до отправки, не копируя все вложения в JSON и затем в bytes.
// Для редких типов и очень глубокой вложенности сохраняем поведение штатного кодировщика.
fn utf8_tree(value: &Value<'_>, depth: usize) -> Option<bool> {
    if depth >= 64 {
        return None;
    }
    if value.is_instance_of::<PyString>() {
        return Some(value.extract::<&str>().is_ok());
    }
    if value.is_none()
        || value.is_instance_of::<PyFloat>()
        || value.is_instance_of::<PyInt>() && value.extract::<i64>().is_ok()
    {
        return Some(true);
    }
    if let Ok(row) = value.cast::<PyDict>() {
        for (k, v) in row {
            if !k.is_instance_of::<PyString>() {
                return None;
            }
            if k.extract::<&str>().is_err() || !utf8_tree(&v, depth + 1)? {
                return Some(false);
            }
        }
    } else if let Ok(items) = value.cast::<PyList>() {
        for item in items {
            if !utf8_tree(&item, depth + 1)? {
                return Some(false);
            }
        }
    } else if let Ok(items) = value.cast::<PyTuple>() {
        for item in items {
            if !utf8_tree(&item, depth + 1)? {
                return Some(false);
            }
        }
    } else {
        return None;
    }
    Some(true)
}

#[pyfunction]
pub(super) fn bridge_arguments(args: &Value<'_>) -> PyResult<bool> {
    if let Some(ok) = utf8_tree(args, 0) {
        return Ok(ok);
    }
    match crate::turn::json(args)?.call_method0("encode") {
        Ok(_) => Ok(true),
        Err(e) if e.is_instance_of::<PyUnicodeEncodeError>(args.py()) => Ok(false),
        Err(e) => Err(e),
    }
}

#[pyfunction]
pub(super) fn bridge_window<'py>(window: &Value<'py>) -> Option<Value<'py>> {
    hex_id(window, 32).then(|| window.clone())
}

fn flag(hello: &Value<'_>, key: &str) -> bool {
    at(hello, &[key]).is_some_and(|v| v.is_truthy().unwrap_or(false))
}

#[pyfunction]
pub(super) fn bridge_options(
    args: &Dict<'_>,
    hello: &Dict<'_>,
    op: &str,
    passive: bool,
    uid: &Value<'_>,
    timeout: &Value<'_>,
    default: &Value<'_>,
) -> PyResult<(bool, bool)> {
    if flag(hello, "pin_timeout") {
        args.set_item("idle_sec", timeout)?;
    } else if !timeout.eq(default)? {
        return Err(PyValueError::new_err(
            "обновите мост на компьютере до 0.9.0 для настройки таймера PIN",
        ));
    }
    if passive && flag(hello, "passive_requests") {
        args.set_item("passive", true)?;
    }
    if matches!(op, "steer" | "watch" | "unsent_ack") && flag(hello, "unsent_recovery") {
        args.set_item("actor", uid)?;
    }
    Ok((
        matches!(op, "chats" | "activity" | "chat_search" | "chat_search_all"),
        matches!(op, "state" | "subagents"),
    ))
}

#[pyfunction]
pub(super) fn bridge_visible<'py>(
    data: &Dict<'py>,
    op: &str,
    hide_studio: bool,
    allowed: Option<&Value<'py>>,
) -> PyResult<Dict<'py>> {
    let source = data.get_item("items")?;
    let filter = hide_studio
        && source
            .as_ref()
            .is_some_and(|v| v.is_instance_of::<PyList>());
    let restricted: Option<HashSet<String>> = if matches!(op, "projects" | "activity") {
        allowed
            .map(|v| v.extract::<Vec<String>>().map(HashSet::from_iter))
            .transpose()?
    } else {
        None
    };
    let mut result = data.clone();
    if filter || restricted.is_some() {
        let items = PyList::empty(data.py());
        let key = if op == "projects" { "pid" } else { "project" };
        if let Some(source) = source {
            for item in source.try_iter()? {
                let item = item?;
                if !item.is_instance_of::<PyDict>() || filter && is(&item, &["engine"], "studio") {
                    continue;
                }
                if let Some(scope) = &restricted {
                    if !at(&item, &[key])
                        .is_some_and(|v| v.extract::<&str>().is_ok_and(|s| scope.contains(s)))
                    {
                        continue;
                    }
                }
                items.append(item)?;
            }
        }
        result = data.copy()?;
        result.set_item("items", items)?;
    }
    if allowed.is_some() && op == "state" {
        return without_overlay(&result);
    }
    Ok(result)
}

#[pyfunction]
pub(super) fn bridge_engine(
    selected: &Value<'_>,
    project: &Value<'_>,
    row: &Value<'_>,
    existing: bool,
    android: bool,
) -> PyResult<String> {
    let mut engine = selected.extract::<Option<String>>()?;
    if !row.is_none() {
        if !project.is_none() && !project.eq(row.get_item("project")?)? {
            return Err(PyValueError::new_err((404, "not_found", "чат не найден")));
        }
        let stored = row.get_item("engine")?.extract::<String>()?;
        if engine.is_some_and(|e| e != stored) {
            return Err(PyValueError::new_err((
                409,
                "engine",
                "чат принадлежит другому помощнику",
            )));
        }
        engine = Some(stored);
    }
    if android && (engine.as_deref() != Some("studio") || existing && row.is_none()) {
        return Err(PyValueError::new_err((
            409,
            "unsupported",
            "На телефоне нужен чат Studio CLI",
        )));
    }
    Ok(engine
        .filter(|s| !s.is_empty())
        .unwrap_or_else(|| "claude".into()))
}

#[pyfunction]
pub(super) fn engine_error(hello: &Value<'_>, engine: &str) -> PyResult<Option<String>> {
    if engine == "studio"
        && !at(hello, &["studio"]).is_some_and(|v| v.is(PyBool::new(hello.py(), true)))
    {
        return Ok(Some(
            "Для Studio CLI нужен подключённый мост версии 0.65.0 или новее".into(),
        ));
    }
    if hello.is_none() || hello.contains(engine)? {
        return Ok(None);
    }
    let name = match engine {
        "codex" => "Codex",
        "opencode" => "OpenCode",
        "deepseek" => "DeepSeek Harness",
        "antigravity" => "Antigravity",
        "pi" => "Pi Coding Agent",
        _ => return Err(PyKeyError::new_err(engine.to_owned())),
    };
    Ok(Some(format!(
        "обновите мост и установите {name} на компьютере"
    )))
}

#[pyfunction]
pub(super) fn usage_options<'py>(
    hello: &Value<'py>,
    engine: &str,
    model: &Value<'py>,
    links: &Dict<'py>,
    models: &Dict<'py>,
) -> PyResult<Dict<'py>> {
    if !links.contains(engine)? {
        return Err(PyValueError::new_err((422, "engine", "неверный помощник")));
    }
    let spec = models.get_item(engine)?;
    if !model.is_none() {
        let bad = || PyValueError::new_err((422, "model", "неверная модель"));
        if spec
            .as_ref()
            .ok_or_else(bad)?
            .get_item(0)?
            .call_method1("fullmatch", (model,))?
            .is_none()
        {
            return Err(bad());
        }
    }
    let out = PyDict::new(hello.py());
    if !hello.is_none() {
        if !flag(hello, "subscription_usage") {
            return Err(PyValueError::new_err((
                409,
                "unsupported",
                "обновите мост для просмотра лимитов",
            )));
        }
        if engine == "antigravity" && !flag(hello, "antigravity_usage") {
            return Err(PyValueError::new_err((
                409,
                "unsupported",
                "обновите мост для просмотра лимитов Antigravity",
            )));
        }
        if let Some(pair) = spec {
            if model.is_truthy()? && flag(hello, pair.get_item(1)?.extract::<&str>()?) {
                out.set_item("model", model)?;
            }
        }
    }
    Ok(out)
}

#[pyfunction]
pub(super) fn software_options<'py>(
    tool: &str,
    installation: &Value<'py>,
    programs: &Value<'py>,
    pattern: &Value<'py>,
) -> PyResult<(Option<&'static str>, Dict<'py>)> {
    if tool != "all" && !programs.contains(tool)? {
        return Err(PyValueError::new_err("неизвестная программа"));
    }
    let selector = PyDict::new(programs.py());
    if !installation.is_none() {
        if tool == "all"
            || pattern
                .call_method1("fullmatch", (installation,))?
                .is_none()
        {
            return Err(PyValueError::new_err("неизвестная установка"));
        }
        selector.set_item("installation", installation)?;
    }
    let required = if !installation.is_none() || matches!(tool, "vscode" | "vscode-insiders") {
        Some("software_installations")
    } else if tool == "all" {
        Some("software_update_all")
    } else {
        None
    };
    Ok((required, selector))
}
