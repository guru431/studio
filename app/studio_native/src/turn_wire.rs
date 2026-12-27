//! Проверки до разбора кадра и отправки хода на конкретный мост.
use crate::schema::{at, string};
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyBool, PyDict, PyInt, PySlice, PyString};
use regex::Regex;
use std::sync::LazyLock;
type Value<'py> = Bound<'py, PyAny>;
type Dict<'py> = Bound<'py, PyDict>;

#[pyfunction]
pub fn response_head(
    text: &Value<'_>,
    frame_max: usize,
    event_max: usize,
) -> PyResult<Option<String>> {
    static HEAD: LazyLock<Regex> = LazyLock::new(|| {
        Regex::new(
            &r#"^\{\s*"t"\s*:\s*"res"\s*,\s*"id"\s*:\s*"([0-9a-f]{1,64})""#
                .replace(r"\s", r"[\s\x1c-\x1f]"),
        )
        .unwrap()
    });
    let invalid = || PyValueError::new_err("frame");
    if !text.is_instance_of::<PyString>() || text.len()? > frame_max {
        return Err(invalid());
    }
    let s = text.extract::<&str>().map_err(|_| invalid())?;
    if s.len() > frame_max {
        return Err(invalid());
    }
    if text.len()? <= event_max {
        return Ok(None);
    }
    Ok(Some(HEAD.captures(s).ok_or_else(invalid)?[1].to_owned()))
}

fn printable(v: &Value<'_>, max: isize) -> PyResult<String> {
    let cut = v.get_item(PySlice::new(v.py(), 0, max, 1))?;
    if let Ok(s) = cut.extract::<String>() {
        return Ok(s);
    }
    // Обрезанный UTF-16 в ответах Node. Один U+FFFD на каждую непарную единицу.
    let bytes = cut.call_method1("encode", ("utf-32-le", "surrogatepass"))?;
    Ok(bytes
        .extract::<&[u8]>()?
        .chunks_exact(4)
        .map(|p| {
            char::from_u32(u32::from_le_bytes(p.try_into().unwrap()))
                .unwrap_or(char::REPLACEMENT_CHARACTER)
        })
        .collect())
}

#[pyfunction]
pub fn bridge_refusal<'py>(
    frame: &Value<'py>,
    code_max: isize,
    message_max: isize,
) -> PyResult<(String, String, Dict<'py>)> {
    let extra = PyDict::new(frame.py());
    if let Some(left) = at(frame, &["left"]).filter(|v| v.is_exact_instance_of::<PyInt>()) {
        extra.set_item("left", left)?;
    }
    if let Some(version) = at(frame, &["version"]).and_then(string) {
        extra.set_item("version", version)?;
    }
    let code = match at(frame, &["code"]) {
        Some(c) if c.is_instance_of::<PyString>() && c.is_truthy()? => printable(&c, code_max)?,
        _ => "bridge".into(),
    };
    let message = match at(frame, &["message"]) {
        Some(m) if m.is_instance_of::<PyString>() => printable(&m, message_max)?,
        _ => String::new(),
    };
    Ok((code, message, extra))
}

#[pyfunction]
pub fn turn_limits<'py>(
    hello: &Value<'py>,
    legacy: &Dict<'py>,
    maximum: &Dict<'py>,
) -> PyResult<Dict<'py>> {
    let Some(limits) = at(hello, &["limits"]).filter(|v| v.is_instance_of::<PyDict>()) else {
        return legacy.copy();
    };
    let result = PyDict::new(hello.py());
    for (key, cap) in maximum {
        let value = limits.call_method1("get", (&key,))?;
        let limit = if value.is_exact_instance_of::<PyInt>() && value.ge(0)? {
            if value.gt(&cap)? { cap } else { value }
        } else {
            legacy.as_any().get_item(&key)?
        };
        result.set_item(key, limit)?;
    }
    Ok(result)
}

#[pyfunction]
pub fn turn_settings<'py>(
    android: bool,
    engine: &str,
    body: &Value<'py>,
) -> PyResult<(Dict<'py>, Option<&'static str>)> {
    let settings = PyDict::new(body.py());
    let mode = body.getattr("android_mode")?;
    let agent = body.getattr("agent_mode")?;
    let dirs = body.getattr("additional_directories")?;
    if android {
        let access = body.getattr("access")?;
        if engine != "studio"
            || !(access.is_none() || access.eq("default")?)
            || agent.is_truthy()?
            || dirs.is_truthy()?
        {
            return Err(PyValueError::new_err("Выберите режим управления телефоном"));
        }
        if mode.is_truthy()? {
            settings.set_item("android_mode", &mode)?;
        }
        return Ok((settings, mode.eq("system")?.then_some("android_system")));
    }
    if mode.is_truthy()? {
        return Err(PyValueError::new_err(
            "Режим телефона доступен только на Android",
        ));
    }
    if !agent.is_none() {
        settings.set_item("agent_mode", &agent)?;
    }
    if !dirs.is_none() {
        settings.set_item("additional_directories", dirs)?;
    }
    let need = if settings.is_empty() {
        None
    } else {
        match engine {
            "antigravity" if agent.is_none() => Some("directories"),
            "opencode" => Some("opencode_features"),
            _ => {
                return Err(PyValueError::new_err(
                    "Эти настройки недоступны у выбранного помощника",
                ));
            }
        }
    };
    Ok((settings, need))
}

#[pyfunction]
pub fn turn_directories(directories: &Value<'_>) -> PyResult<bool> {
    let paths = directories.py().import("pathlib")?;
    for path in directories.try_iter()? {
        let path = path?;
        if !(1..=1024).contains(&path.len()?)
            || !(paths
                .getattr("PurePosixPath")?
                .call1((&path,))?
                .call_method0("is_absolute")?
                .is_truthy()?
                || paths
                    .getattr("PureWindowsPath")?
                    .call1((&path,))?
                    .call_method0("is_absolute")?
                    .is_truthy()?)
        {
            return Ok(false);
        }
        let raw = path.call_method1("encode", ("utf-8", "surrogatepass"))?;
        if raw
            .extract::<&[u8]>()?
            .iter()
            .any(|&b| b < 32 || matches!(b, b'*' | b'?'))
        {
            return Ok(false);
        }
    }
    Ok(true)
}

#[pyfunction]
pub fn turn_support(
    hello: &Value<'_>,
    access: bool,
    images: &Value<'_>,
    attachments: &Value<'_>,
) -> PyResult<Option<&'static str>> {
    let yes = PyBool::new(hello.py(), true);
    if access && !at(hello, &["chat_state"]).is_some_and(|v| v.is_truthy().unwrap_or(false)) {
        return Ok(Some("обновите мост для выбора прав доступа"));
    }
    if images.is_truthy()? && !at(hello, &["images"]).is_some_and(|v| v.is(yes)) {
        return Ok(Some("обновите мост на компьютере для отправки изображений"));
    }
    if attachments.is_truthy()? && !at(hello, &["attachments"]).is_some_and(|v| v.is(yes)) {
        return Ok(Some("обновите мост на компьютере для отправки вложений"));
    }
    if !at(hello, &["large_attachments"]).is_some_and(|v| v.is_truthy().unwrap_or(false)) {
        let mut total = 0;
        for item in images.try_iter()?.chain(attachments.try_iter()?) {
            let data = item?.get_item("data")?;
            let s = data.extract::<&str>()?;
            let padding = s.bytes().rev().take(2).filter(|&b| b == b'=').count();
            let size = (s.len() / 4 * 3).saturating_sub(padding);
            total += size;
            if size > 5 * 1024 * 1024 || total > 8 * 1024 * 1024 {
                return Ok(Some(
                    "Обновите мост на компьютере для вложений до 10 МиБ и 30 МиБ на сообщение",
                ));
            }
        }
    }
    Ok(None)
}

#[pyfunction]
pub fn turn_choice(
    catalog: &Value<'_>,
    model: &Value<'_>,
    effort: &Value<'_>,
) -> PyResult<Option<&'static str>> {
    let mut efforts = at(catalog, &["efforts"]);
    if !model.is_none() {
        let mut found = false;
        if let Some(models) = at(catalog, &["models"]) {
            for row in models.try_iter()? {
                let row = row?;
                if row.get_item("id")?.eq(model)? {
                    found = true;
                    efforts = at(&row, &["efforts"]).or(efforts);
                    break;
                }
            }
        }
        if !found {
            return Ok(Some("model"));
        }
    }
    if !effort.is_none() && !efforts.is_some_and(|v| v.contains(effort).unwrap_or(false)) {
        return Ok(Some("effort"));
    }
    Ok(None)
}
