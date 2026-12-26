//! Ответы инструментов поиска. Каждый исходящий запрос остаётся у проверяющего клиента.
use crate::{
    schema::{at, is, items, string},
    text::{space, trim},
};
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList};
type Value<'py> = Bound<'py, PyAny>;
type Dict<'py> = Bound<'py, PyDict>;

fn text(row: &Value<'_>, k: &str) -> String {
    at(row, &[k]).and_then(string).unwrap_or_default()
}
fn head(mut s: String, n: usize) -> String {
    if let Some((i, _)) = s.char_indices().nth(n) {
        s.truncate(i);
    }
    s
}

#[pyfunction]
pub fn exa_error(data: &Value<'_>, status: u16, bad_key: &str) -> String {
    match text(data, "tag").as_str() {
        s if s.ends_with("_BUDGET_EXCEEDED") => {
            "Exa: исчерпан лимит расходов ключа — см. dashboard.exa.ai".into()
        }
        "NO_CONTENT_FOUND" | "FETCH_DOCUMENT_ERROR" => "страница не прочиталась".into(),
        "ROBOTS_FILTER_FAILED" => "сайт запрещает чтение (robots.txt)".into(),
        _ => match status {
            401 => bad_key.into(),
            402 => "Exa: баланс исчерпан (бесплатный обновится 1-го числа)".into(),
            429 => "Exa: слишком часто — попробуйте позже".into(),
            _ => format!("Exa ответил {status}"),
        },
    }
}

fn valid_url(parse: &Value<'_>, url: &str, maximum: usize) -> PyResult<bool> {
    if url.chars().count() > maximum || url.contains(space) {
        return Ok(false);
    }
    let parts = match parse.call1((url,)) {
        Ok(v) => v,
        Err(e) if e.is_instance_of::<PyValueError>(parse.py()) => return Ok(false),
        Err(e) => return Err(e),
    };
    Ok(matches!(
        parts.getattr("scheme")?.extract::<&str>()?,
        "http" | "https"
    ) && parts.getattr("hostname")?.is_truthy()?
        && parts.getattr("username")?.is_none())
}

#[pyfunction(signature=(query, data, limit, maximum=2048))]
pub fn exa_results<'py>(
    query: &str,
    data: &Value<'py>,
    limit: usize,
    maximum: usize,
) -> PyResult<Dict<'py>> {
    let py = data.py();
    let parse = py.import("urllib.parse")?.getattr("urlsplit")?;
    let results = PyList::empty(py);
    let mut blocks = Vec::new();
    for row in items(at(data, &["results"])).take(limit) {
        let title = text(&row, "title");
        let url = text(&row, "url");
        if !valid_url(&parse, &url, maximum)? {
            continue;
        }
        let published = head(text(&row, "publishedDate"), 10);
        let mut lines = vec![
            format!(
                "{}. {}",
                results.len() + 1,
                if title.is_empty() { &url } else { &title }
            ),
            url.clone(),
        ];
        if !published.is_empty() {
            lines.push(published.clone());
        }
        for h in items(at(&row, &["highlights"])) {
            if let Ok(value) = h.extract::<&str>() {
                if !trim(value).is_empty() {
                    lines.push(trim(value).into());
                }
            }
        }
        results.append(obj!(py, "title" => title, "url" => url, "published" => published))?;
        blocks.push(lines.join("\n"));
    }
    let body = if blocks.is_empty() {
        "Поиск ничего не нашёл.".into()
    } else {
        blocks.join("\n\n")
    };
    Ok(obj!(py, "kind" => "search", "query" => query, "results" => results, "text" => body))
}

fn page<'py>(
    py: Python<'py>,
    url: &str,
    title: &str,
    body: &str,
    limit: usize,
    cut: &str,
    direct: bool,
) -> PyResult<Dict<'py>> {
    let mut chars = body.char_indices();
    let end = chars.nth(limit).map(|p| p.0);
    let clipped = end.is_some() || (!direct && body.chars().count() == limit);
    let body = &body[..end.unwrap_or(body.len())];
    let text = format!("{title}\n{url}\n\n{body}{}", if clipped { cut } else { "" });
    let out = obj!(py, "kind" => "page", "url" => url, "title" => title, "text" => text);
    if direct {
        out.set_item("provider", "direct")?;
    }
    Ok(out)
}

#[pyfunction]
pub fn direct_page<'py>(
    py: Python<'py>,
    url: &str,
    title: &str,
    body: &str,
    limit: usize,
    cut: &str,
) -> PyResult<Dict<'py>> {
    page(py, url, title, body, limit, cut, true)
}

#[pyfunction]
pub fn exa_page<'py>(data: &Value<'py>, url: &str, limit: usize, cut: &str) -> PyResult<Dict<'py>> {
    let failed = || PyValueError::new_err("страница не прочиталась");
    if let Some(statuses) = at(data, &["statuses"]).filter(|v| !v.is_none()) {
        let statuses = statuses.cast::<PyList>().map_err(|_| failed())?;
        if statuses.iter().any(|s| !s.is_instance_of::<PyDict>()) {
            return Err(failed());
        }
        if let Some(first) = statuses.iter().next() {
            if is(&first, &["status"], "error") {
                let tag = at(&first, &["error", "tag"])
                    .filter(|t| t.is_truthy().unwrap_or(false))
                    .map(|t| t.to_string())
                    .unwrap_or_else(|| "?".into());
                return Err(PyValueError::new_err(if tag == "CRAWL_NOT_FOUND" {
                    "страница не найдена".into()
                } else {
                    format!("страница не прочиталась ({tag})")
                }));
            }
        }
    }
    let first = items(at(data, &["results"]))
        .next()
        .filter(|row| row.is_instance_of::<PyDict>())
        .ok_or_else(failed)?;
    page(
        data.py(),
        url,
        &text(&first, "title"),
        &text(&first, "text"),
        limit,
        cut,
        false,
    )
}

#[pyfunction]
pub fn ddgs_step<'py>(
    query: &str,
    data: &Value<'py>,
    limit: usize,
    maximum: usize,
) -> PyResult<Option<Dict<'py>>> {
    if !is(data, &["provider"], "ddgs") {
        return Ok(None);
    }
    let py = data.py();
    let parse = py.import("urllib.parse")?.getattr("urlsplit")?;
    let results = PyList::empty(py);
    let mut blocks = vec![];
    for row in items(at(data, &["results"])).take(limit) {
        let Some(url) = at(&row, &["url"]).and_then(string) else {
            continue;
        };
        if !valid_url(&parse, &url, maximum)? {
            continue;
        }
        let title = head(text(&row, "title"), 300);
        let snippet = head(text(&row, "snippet"), 1200);
        blocks.push(format!(
            "{}. {}\n{url}\n{snippet}",
            results.len() + 1,
            if title.is_empty() { &url } else { &title }
        ));
        results.append(obj!(py, "title" => title, "url" => url, "published" => ""))?;
    }
    if blocks.is_empty() {
        return Ok(None);
    }
    Ok(Some(
        obj!(py, "kind" => "search", "provider" => "ddgs", "query" => query, "results" => results,
            "text" => blocks.join("\n\n")),
    ))
}
