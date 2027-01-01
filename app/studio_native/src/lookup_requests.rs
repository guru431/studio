//! Выбор разрешённой ссылки, подготовка параметров справочных запросов.
use crate::{
    mts::{mts_lookup, mts_method, mts_numbers},
    text::trim,
    web::link_key,
    web_inputs::youtube_link,
};
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PyString};

type Value<'py> = Bound<'py, PyAny>;
type Dict<'py> = Bound<'py, PyDict>;
fn bare(url: &str) -> &str {
    trim(url).split('#').next().unwrap_or_default()
}

#[pyfunction]
pub(super) fn web_destination<'py>(
    kind: &str,
    value: &Value<'py>,
    known: Option<&Dict<'py>>,
    hosts: &Value<'py>,
) -> PyResult<Option<Value<'py>>> {
    match (kind, known) {
        ("page", Some(urls)) => urls.get_item(link_key(value.extract()?)),
        ("page", None) => Ok(Some(
            PyString::new(value.py(), bare(value.extract()?)).into_any(),
        )),
        ("youtube", Some(urls)) => {
            if let Some(id) = youtube_link(value, hosts)? {
                for (_, url) in urls {
                    if youtube_link(&url, hosts)?.as_ref() == Some(&id) {
                        return Ok(Some(value.clone()));
                    }
                }
                return Ok(None);
            }
            Ok(Some(value.clone()))
        }
        _ => Ok(Some(value.clone())),
    }
}

#[pyfunction]
pub(super) fn research_page(url: &str, limit: usize) -> Option<&str> {
    ((url.starts_with("https://") || url.starts_with("http://")) && url.chars().count() <= limit)
        .then(|| bare(url))
}

#[pyfunction]
pub(super) fn youtube_command(program: &str, vid: &str) -> (Vec<String>, String) {
    (
        [
            program,
            "--ignore-config",
            "--no-playlist",
            "--no-cache-dir",
        ]
        .map(String::from)
        .to_vec(),
        format!("https://www.youtube.com/watch?v={vid}"),
    )
}

#[pyfunction]
pub(crate) fn reference_limit(
    category: &str,
    categories: &Value<'_>,
    limit: usize,
    top: &str,
) -> PyResult<Option<usize>> {
    if !categories.is_truthy()? || category != "all" && !categories.contains(category)? {
        return Ok(None);
    }
    if top.len() <= 2 && top.bytes().all(|c| c.is_ascii_digit()) {
        if let Ok(n @ 1..) = top.parse::<usize>() {
            return Ok(Some(limit.min(n)));
        }
    }
    Ok(Some(limit))
}

#[pyfunction]
pub(crate) fn gutenberg_download(number: &str) -> Option<String> {
    ((1..=8).contains(&number.len()) && number.bytes().all(|b| b.is_ascii_digit()))
        .then(|| format!("https://www.gutenberg.org/cache/epub/{number}/pg{number}-images.epub"))
}

#[pyfunction]
pub(crate) fn mts_directory<'py>(
    action: &str,
    query: &Bound<'py, PyString>,
    codes: &Value<'py>,
) -> PyResult<Option<Value<'py>>> {
    Ok(match action {
        "country" => {
            Some(mts_lookup(codes.getattr("COUNTRY_CODES")?.cast()?, query, true)?.into_any())
        }
        "block-codes" => Some(codes.getattr("BLOCK_CODES")?),
        "http" => Some(mts_lookup(codes.getattr("HTTP_STATUS")?.cast()?, query, false)?.into_any()),
        "codes" => Some(codes.getattr("ERROR_CODES")?),
        _ => None,
    })
}

#[pyfunction]
pub(super) fn mts_headers<'py>(py: Python<'py>, action: &str, number: &str) -> PyResult<Dict<'py>> {
    let out = PyDict::new(py);
    if action == "personal-status" {
        out.set_item("x-soap-action","http://schemas.sitels.ru/FORIS/IL/JsonApi/IGetOperationsResultService%GetOperationResult")?;
        if !trim(number).is_empty() {
            out.set_item("X-MTS-MSISDN", mts_numbers(trim(number), false, 1)?[0])?;
        }
    }
    Ok(out)
}

#[pyfunction]
pub(super) fn mts_requests<'py>(
    action: &str,
    q: &Value<'py>,
    period: &Value<'py>,
) -> PyResult<(Vec<String>, Bound<'py, PyList>)> {
    let py = q.py();
    let requests = PyList::empty(py);
    if action != "bulk" {
        requests.append(mts_method(action, q, period)?)?;
        return Ok((Vec::new(), requests));
    }
    let number = q.getattr("number")?;
    let numbers = mts_numbers(trim(number.extract()?), false, 50)?;
    for n in &numbers {
        let update = obj!(py,"number"=>n);
        let args = obj!(py,"update"=>update);
        let item = q.call_method("model_copy", (), Some(&args))?;
        requests.append(mts_method("balance", &item, period)?)?;
    }
    Ok((numbers.into_iter().map(str::to_owned).collect(), requests))
}

#[pyfunction]
pub(super) fn mts_credential(value: &str) -> Option<&str> {
    let s = trim(value);
    (!s.is_empty() && s.bytes().all(|c| c.is_ascii_graphic())).then_some(s)
}

#[pyfunction]
pub(crate) fn rates_params<'py>(
    start: &Value<'py>,
    end: &Value<'py>,
    identifier: &Value<'py>,
) -> PyResult<Option<Dict<'py>>> {
    let py = start.py();
    let date = |day: &Value<'py>| day.call_method1("strftime", ("%d/%m/%Y",));
    if identifier.is_none() {
        let when = if end.is_truthy()? { end } else { start };
        if when.is_none() {
            return Ok(None);
        }
        return Ok(Some(obj!(py,"date_req"=>date(when)?)));
    }
    Ok(Some(
        obj!(py,"date_req1"=>date(start)?,"date_req2"=>date(end)?,"VAL_NM_RQ"=>identifier),
    ))
}

/// Общая выборка для медиаворкера и инструментов. Адреса дорожек в ответ не попадают.
#[pyfunction]
pub(super) fn media_metadata<'py>(data: &Value<'py>) -> PyResult<Dict<'py>> {
    use crate::schema::{at, items};
    use pyo3::types::{PyInt, PySet};
    let py = data.py();
    let mut subtitles = Vec::new();
    if let Some(keys) = at(data, &["subtitles"]).filter(|v| !v.is_none()) {
        for key in keys.try_iter()? {
            let key = key?.extract::<String>()?;
            if key != "live_chat" {
                subtitles.push(key);
            }
        }
    }
    subtitles.sort_unstable();
    let mut auto = Vec::new();
    let mut translated = Vec::new();
    if let Some(captions) = at(data, &["automatic_captions"]).filter(|v| !v.is_none()) {
        if captions.is_truthy()? {
            for (key, formats) in captions.cast::<PyDict>()? {
                let key = key.extract::<String>()?;
                for format in formats.try_iter()? {
                    if at(&format?, &["url"]).is_some_and(|v| v.to_string().contains("tlang=")) {
                        translated.push(key.clone());
                        break;
                    }
                }
                auto.push(key);
            }
        }
    }
    auto.sort_unstable();
    translated.sort_unstable();
    let heights = PySet::empty(py)?;
    for item in items(at(data, &["formats"])) {
        if let Some(height) = at(&item, &["height"]) {
            if height.is_exact_instance_of::<PyInt>() && height.gt(0)? {
                heights.add(height)?;
            }
        }
    }
    let quality = PyList::new(py, heights.iter())?;
    quality.sort()?;
    let channel = match at(data, &["channel"]) {
        Some(v) if v.is_truthy()? => Some(v),
        _ => at(data, &["uploader"]),
    };
    let result = obj!(py, "title"=>at(data,&["title"]), "channel"=>channel, "duration"=>at(data,&["duration"]),
        "subtitles"=>subtitles,"automatic"=>auto,"translated"=>translated,"quality"=>quality);
    Ok(result)
}

#[pyfunction]
pub(super) fn video_overview<'py>(data: &Value<'py>, url: &str) -> PyResult<Dict<'py>> {
    let result = media_metadata(data)?;
    result.update(crate::video_results::video_details(data, url)?.as_mapping())?;
    Ok(result)
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(media_metadata, m)?)?;
    m.add_function(wrap_pyfunction!(video_overview, m)?)?;
    m.add_function(wrap_pyfunction!(web_destination, m)?)?;
    m.add_function(wrap_pyfunction!(research_page, m)?)?;
    m.add_function(wrap_pyfunction!(youtube_command, m)?)?;
    m.add_function(wrap_pyfunction!(reference_limit, m)?)?;
    m.add_function(wrap_pyfunction!(gutenberg_download, m)?)?;
    m.add_function(wrap_pyfunction!(mts_directory, m)?)?;
    m.add_function(wrap_pyfunction!(mts_headers, m)?)?;
    m.add_function(wrap_pyfunction!(mts_requests, m)?)?;
    m.add_function(wrap_pyfunction!(mts_credential, m)?)?;
    m.add_function(wrap_pyfunction!(rates_params, m)?)?;
    Ok(())
}
