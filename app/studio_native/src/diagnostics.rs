//! Отчёты диагностических запросов. Адреса и ответы проходят через сервер.
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList};
type Value<'py> = Bound<'py, PyAny>;
type Dict<'py> = Bound<'py, PyDict>;
type List<'py> = Bound<'py, PyList>;

#[pyfunction]
pub(super) fn probe_millis(start: f64, now: f64) -> u64 {
    ((now - start) * 1000.0).round_ties_even() as u64
}

#[pyfunction]
fn probe_down(timeout: bool, connect: bool, error: &str, seconds: u64) -> String {
    let why = if timeout {
        format!("нет ответа за {seconds} с")
    } else if connect {
        "соединение не установлено".to_owned()
    } else {
        format!("связь оборвалась ({error})")
    };
    format!("не отвечает: {why}")
}

#[pyfunction]
pub(super) fn probe_urls(models: String, slot: Option<String>, openrouter: bool) -> Vec<String> {
    let next = slot.or_else(|| {
        openrouter.then(|| format!("{}/key", models.strip_suffix("/models").unwrap_or(&models)))
    });
    let mut urls = vec![models];
    urls.extend(next);
    urls
}

#[pyfunction]
pub(super) fn probe_route<'py>(
    py: Python<'py>,
    path: &str,
    ms: Option<u64>,
    status: Option<u16>,
    key: &Value<'py>,
    error: Option<&str>,
) -> PyResult<Dict<'py>> {
    let reach = obj!(py, "ok"=>error.is_none(), "words"=>error.unwrap_or("отвечает"));
    Ok(
        obj!(py, "path"=>path,"ms"=>ms,"status"=>status,"count"=>py.None(),"reach"=>reach,"key"=>key),
    )
}

#[pyfunction]
pub(super) fn probe_layers(row: &Dict<'_>, words: Option<&str>) -> PyResult<()> {
    let py = row.py();
    if let Some(words) = words {
        row.set_item("reach", obj!(py,"ok"=>false,"words"=>words))?;
    }
    row.set_item("key", py.None())
}

#[pyfunction]
pub(super) fn probe_model_ids<'py>(listed: Option<&List<'py>>) -> PyResult<Option<List<'py>>> {
    let Some(rows) = listed else { return Ok(None) };
    let ids = PyList::empty(rows.py());
    for model in rows {
        ids.append(model.get_item("id")?)?;
    }
    Ok(Some(ids))
}

#[pyfunction]
pub(super) fn probe_discovery<'py>(
    sections: Vec<String>,
    srvllm: bool,
    slot_ids: &Value<'py>,
    listed: &Value<'py>,
) -> PyResult<Dict<'py>> {
    let out = PyDict::new(listed.py());
    for section in sections {
        let ids = if srvllm && matches!(section.as_str(), "photo" | "video") {
            slot_ids
        } else {
            listed
        };
        if !ids.is_none() {
            out.set_item(section, ids)?;
        }
    }
    Ok(out)
}

#[pyfunction]
pub(super) fn probe_refused(
    status: u16,
    keys: &Dict<'_>,
    reason: Option<&str>,
) -> PyResult<String> {
    if let Some(words) = keys.get_item(status)? {
        return Ok(format!("не ответила: ключ {words}"));
    }
    let mut result = format!("не ответила: код {status}");
    if let Some(r) = reason.filter(|s| !s.is_empty()) {
        result.push_str(" — ");
        result.push_str(r);
    }
    Ok(result)
}

#[pyfunction]
pub(super) fn probe_result<'py>(
    py: Python<'py>,
    status: u16,
    ms: u64,
    reason: &str,
    limit: usize,
) -> PyResult<Dict<'py>> {
    let words = if status == 200 {
        format!("ответила за {ms} мс")
    } else {
        reason.chars().take(limit).collect()
    };
    Ok(obj!(py, "ok"=>status==200,"ms"=>ms,"words"=>words))
}

#[pyfunction]
pub(super) fn browser_check<'py>(
    py: Python<'py>,
    models: Option<&List<'py>>,
    routes: Option<&List<'py>>,
) -> PyResult<(List<'py>, List<'py>)> {
    let entries = PyList::empty(py);
    let paths = PyList::empty(py);
    let opts = obj!(py,"exclude_none"=>true);
    for m in models.into_iter().flatten() {
        entries.append(m.call_method("model_dump", (), Some(&opts))?)?;
    }
    for r in routes.into_iter().flatten() {
        paths.append(r.call_method0("model_dump")?)?;
    }
    Ok((entries, paths))
}

#[pyfunction]
pub(super) fn profile_refusal(
    name: Option<&str>,
    sampling: &Value<'_>,
    effort: &Value<'_>,
    messages: &Value<'_>,
) -> PyResult<Option<String>> {
    let Some(name) = name else { return Ok(None) };
    let words = if effort.contains(name)? {
        messages.get_item(0)?
    } else {
        messages
            .get_item(if sampling.contains(name)? { 1 } else { 2 })?
            .call_method1("format", (name,))?
    };
    Ok(Some(words.extract()?))
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(probe_millis, m)?)?;
    m.add_function(wrap_pyfunction!(probe_down, m)?)?;
    m.add_function(wrap_pyfunction!(probe_urls, m)?)?;
    m.add_function(wrap_pyfunction!(probe_route, m)?)?;
    m.add_function(wrap_pyfunction!(probe_layers, m)?)?;
    m.add_function(wrap_pyfunction!(probe_model_ids, m)?)?;
    m.add_function(wrap_pyfunction!(probe_discovery, m)?)?;
    m.add_function(wrap_pyfunction!(probe_refused, m)?)?;
    m.add_function(wrap_pyfunction!(probe_result, m)?)?;
    m.add_function(wrap_pyfunction!(browser_check, m)?)?;
    m.add_function(wrap_pyfunction!(profile_refusal, m)?)?;
    Ok(())
}
