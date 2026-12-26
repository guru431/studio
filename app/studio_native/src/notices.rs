//! Поля уведомлений и настройки устройств. Часы и часовой пояс задаёт сервер.
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyString};

type Value<'py> = Bound<'py, PyAny>;
type Dict<'py> = Bound<'py, PyDict>;

#[pyfunction]
pub fn notice_text<'py>(text: &Value<'py>, lang: &str, fallback: &str) -> PyResult<Value<'py>> {
    if text.is_instance_of::<PyString>() {
        return Ok(text.clone());
    }
    let default = text.get_item(fallback)?;
    Ok(text.cast::<PyDict>()?.get_item(lang)?.unwrap_or(default))
}

#[pyfunction]
pub fn push_fields<'py>(
    title: &Value<'py>,
    body: &Value<'py>,
    lang: &str,
    fallback: &str,
    href: &Value<'py>,
    tag: &Value<'py>,
) -> PyResult<Dict<'py>> {
    Ok(
        obj!(title.py(), "title" => notice_text(title, lang, fallback)?,
        "body" => notice_text(body, lang, fallback)?, "href" => href, "tag" => tag),
    )
}

#[pyfunction]
pub fn ntfy_fields<'py>(
    title: &Value<'py>,
    body: &Value<'py>,
    lang: &str,
    fallback: &str,
    topic: &Value<'py>,
    click: &Value<'py>,
) -> PyResult<Dict<'py>> {
    Ok(
        obj!(title.py(), "topic" => topic, "title" => notice_text(title, lang, fallback)?,
        "message" => notice_text(body, lang, fallback)?, "click" => click, "priority" => 4),
    )
}

#[pyfunction]
pub fn ntfy_settings<'py>(
    row: &Value<'py>,
    old: &Value<'py>,
    default_server: &Value<'py>,
    suffix: &str,
) -> PyResult<Dict<'py>> {
    let py = row.py();
    if row.is_truthy()? {
        return Ok(
            obj!(py, "server" => row.get_item("server")?, "topic" => row.get_item("topic")?,
            "enabled" => row.get_item("enabled")?.is_truthy()?,
            "has_token" => row.get_item("has_token")?.is_truthy()?, "configured" => true),
        );
    }
    let (server, topic, token) = if old.is_truthy()? {
        let topic = old.get_item("topic")?;
        let prefix: String = topic.extract::<&str>()?.chars().take(31).collect();
        (
            old.get_item("server")?,
            format!("{prefix}-{suffix}"),
            old.get_item("has_token")?.is_truthy()?,
        )
    } else {
        (default_server.clone(), String::new(), false)
    };
    Ok(
        obj!(py, "server" => server, "topic" => topic, "enabled" => false, "has_token" => token, "configured" => false),
    )
}

#[pyfunction]
pub fn notice_screens<'py>(
    seen: &Dict<'py>,
    now: f64,
    lifetime: f64,
    expired: bool,
) -> PyResult<Vec<Value<'py>>> {
    let mut keys = Vec::new();
    for (key, stamp) in seen.iter() {
        let age = now - stamp.extract::<f64>()?;
        if (expired && age >= lifetime) || (!expired && age < lifetime) {
            keys.push(key);
        }
    }
    Ok(keys)
}

#[pyfunction]
pub fn notice_muted<'py>(
    rows: &Value<'py>,
    kind: &str,
    now: f64,
    local_minute: &Value<'py>,
) -> PyResult<Vec<Value<'py>>> {
    let loads = rows.py().import("json")?.getattr("loads")?;
    let mut muted = Vec::new();
    for row in rows.try_iter()? {
        let row = row?;
        if loads.call1((row.get_item("off")?,))?.contains(kind)? {
            muted.push(row.get_item("digest")?);
            continue;
        }
        let start = row.get_item("quiet_from")?.extract::<Option<i64>>()?;
        let end = row.get_item("quiet_to")?.extract::<Option<i64>>()?;
        if let (Some(start), Some(end)) = (start, end) {
            let minute = local_minute
                .call1((now, row.get_item("timezone")?))?
                .extract::<i64>()?;
            let quiet = if start < end {
                (start..end).contains(&minute)
            } else {
                minute >= start || minute < end
            };
            if quiet {
                muted.push(row.get_item("digest")?);
            }
        }
    }
    Ok(muted)
}

#[pyfunction]
pub fn notice_prefs<'py>(
    row: &Value<'py>,
    zone: &str,
    kinds: &Value<'py>,
    default: i64,
) -> PyResult<Dict<'py>> {
    let py = row.py();
    let mut off = Vec::new();
    if row.is_none() {
        return Ok(
            obj!(py, "off" => off, "quiet_from" => py.None(), "quiet_to" => py.None(),
            "remind" => default, "timezone" => zone),
        );
    }
    let disabled = py
        .import("json")?
        .call_method1("loads", (row.get_item("off")?,))?;
    for kind in kinds.try_iter()? {
        let kind = kind?;
        if disabled.contains(&kind)? {
            off.push(kind);
        }
    }
    let clock = |key: &str| -> PyResult<Option<String>> {
        Ok(row
            .get_item(key)?
            .extract::<Option<i64>>()?
            .map(|m| format!("{:02}:{:02}", m.div_euclid(60), m.rem_euclid(60))))
    };
    Ok(
        obj!(py, "off" => off, "quiet_from" => clock("quiet_from")?, "quiet_to" => clock("quiet_to")?,
        "remind" => row.get_item("remind")?, "timezone" => zone),
    )
}

type Prefs<'py> = (Value<'py>, Option<i64>, Option<i64>, Value<'py>);

#[pyfunction]
pub fn notice_values<'py>(body: &Value<'py>) -> PyResult<Prefs<'py>> {
    let mut off: Vec<String> = body.getattr("off")?.extract()?;
    off.sort_unstable();
    off.dedup();
    let encoded = body.py().import("json")?.call_method1("dumps", (off,))?;
    let minute = |key: &str| -> PyResult<Option<i64>> {
        let text = body.getattr(key)?;
        if text.is_none() {
            return Ok(None);
        }
        // Pydantic допускает и десятичные цифры Unicode в ЧЧ:ММ.
        let int = body.py().import("builtins")?.getattr("int")?;
        let (hours, minutes) = text
            .extract::<&str>()?
            .split_once(':')
            .ok_or_else(|| pyo3::exceptions::PyValueError::new_err("quiet hours"))?;
        Ok(Some(
            int.call1((hours,))?.extract::<i64>()? * 60
                + int.call1((minutes,))?.extract::<i64>()?,
        ))
    };
    Ok((
        encoded,
        minute("quiet_from")?,
        minute("quiet_to")?,
        body.getattr("remind")?,
    ))
}
