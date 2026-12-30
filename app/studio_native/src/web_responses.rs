//! Разбор ответов поиска и справочных каталогов. Сеть и проверка адреса каждого запроса остаются на сервере.
use crate::agent_json::json_decode;
use crate::catalogues::{catalogue_query, catalogue_trackers};
use crate::directory_data::{archive_book_path, catalogue_href};
use crate::reader::{html_source, read_limit};
use crate::search_results::exa_error;
use crate::web_requests::catalogue_items;
use pyo3::exceptions::{PyRecursionError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyString, PyTuple};

type Value<'py> = Bound<'py, PyAny>;
type Dict<'py> = Bound<'py, PyDict>;

#[pyfunction]
pub(super) fn exa_response<'py>(
    raw: &Value<'py>,
    status: u16,
    bad_key: &str,
) -> PyResult<(Option<String>, Option<Dict<'py>>)> {
    let unavailable = "Exa недоступен с сервера студии";
    match json_decode(raw) {
        Ok(data) if status != 200 => Ok((Some(exa_error(&data, status, bad_key)), None)),
        Ok(data) if data.is_instance_of::<PyDict>() => {
            Ok((None, Some(data.cast_into::<PyDict>()?)))
        }
        Err(e) if !e.is_instance_of::<PyValueError>(raw.py()) => Err(e),
        _ => Ok((Some(unavailable.into()), None)),
    }
}

#[pyfunction]
pub(super) fn youtube_metadata<'py>(
    raw: &Value<'py>,
    playlist: bool,
    error: &Value<'py>,
) -> PyResult<Dict<'py>> {
    let py = raw.py();
    match json_decode(raw) {
        Ok(data) if data.is_instance_of::<PyDict>() => Ok(data.cast_into::<PyDict>()?),
        Err(e)
            if !(e.is_instance_of::<PyValueError>(py)
                || playlist && e.is_instance_of::<PyRecursionError>(py)) =>
        {
            Err(e)
        }
        _ => Err(PyErr::from_value(error.call1((if playlist {
            "список роликов не получен"
        } else {
            "субтитры не получены"
        },))?)),
    }
}

fn html_tree<'py>(raw: &Value<'py>, encoding: Option<&str>) -> PyResult<Value<'py>> {
    let py = raw.py();
    let html = py.import("lxml.html")?;
    let parser = html.call_method(
        "HTMLParser",
        (),
        Some(&obj!(py,"encoding"=>encoding,"no_network"=>true)),
    )?;
    html.call_method(
        "document_fromstring",
        (raw,),
        Some(&obj!(py,"parser"=>parser)),
    )
}

#[pyfunction]
pub(super) fn web_content<'py>(
    raw: &Value<'py>,
    kind: &str,
    encoding: Option<&str>,
    ignored: &Bound<'py, PyTuple>,
) -> PyResult<(String, String)> {
    if kind == "text/plain" {
        let encoding = encoding.filter(|s| !s.is_empty()).unwrap_or("utf-8");
        let text = raw.call_method1("decode", (encoding, "replace"))?;
        return Ok((String::new(), text.extract()?));
    }
    html_source(&html_tree(raw, encoding)?, ignored)
}

#[pyfunction]
pub(super) fn web_redirect(
    url: &str,
    status: i32,
    headers: &Value<'_>,
    redirects: &Value<'_>,
) -> PyResult<Option<String>> {
    if !redirects.contains(status)? {
        return Ok(None);
    }
    let location = headers.call_method1("get", ("location",))?;
    if !location.is_truthy()? {
        return Ok(None);
    }
    let joined = headers
        .py()
        .import("urllib.parse")?
        .call_method1("urljoin", (url, location))?;
    Ok(Some(
        joined
            .extract::<&str>()?
            .split('#')
            .next()
            .unwrap_or_default()
            .into(),
    ))
}

#[pyfunction]
pub(super) fn web_limits(
    args: &Dict<'_>,
    search: bool,
    kinds: &Value<'_>,
    maximum: usize,
    error: &Value<'_>,
) -> PyResult<usize> {
    let page = !search || kinds.is_none() || kinds.contains("page")?;
    if let Some(size) = read_limit(args, search, page, maximum)? {
        return Ok(size);
    }
    let message = if search {
        "Можно прочитать от одной до пяти страниц при включённом чтении"
    } else {
        "Проверьте предел символов"
    };
    Err(PyErr::from_value(error.call1((message,))?))
}

#[pyfunction]
pub(super) fn web_failure<'py>(
    kind: &str,
    param: &str,
    value: &Value<'py>,
    reason: &Value<'py>,
) -> PyResult<Dict<'py>> {
    let result = obj!(value.py(),"kind"=>kind);
    if reason.is_none() {
        result.set_item("provider", "ddgs")?;
    }
    result.set_item(param, value)?;
    if reason.is_none() {
        result.set_item(
            "error",
            "DDGS недоступен или ничего не нашёл — для резерва задайте ключ Exa",
        )?;
    } else {
        result.set_item("error", reason)?;
    }
    Ok(result)
}

#[pyfunction]
pub(super) fn web_cached_page<'py>(
    url: &Value<'py>,
    cache: &Value<'py>,
    result: &Value<'py>,
    limit: usize,
) -> PyResult<Option<Value<'py>>> {
    if result.is_none() {
        if !cache.is_none() && cache.contains(url)? {
            return Ok(Some(cache.get_item(url)?.call_method0("copy")?));
        }
        return Ok(None);
    }
    if !cache.is_none() && cache.len()? < limit {
        cache.set_item(url, result.call_method0("copy")?)?;
    }
    Ok(Some(result.clone()))
}

#[pyfunction]
pub(super) fn catalogue_payload<'py>(
    source: &str,
    raw: &Value<'py>,
) -> PyResult<(Value<'py>, Value<'py>)> {
    let py = raw.py();
    let data = match source {
        "libgen" => html_tree(raw, Some("utf-8"))?,
        "flibusta" => py
            .import("defusedxml.ElementTree")?
            .call_method1("fromstring", (raw,))?,
        _ => json_decode(raw)?,
    };
    let items = catalogue_items(source, &data)?;
    let user = if source == "zlib" {
        let user = data.call_method1("get", ("user",))?;
        if user.is_truthy()? {
            user
        } else {
            PyDict::new(py).into_any()
        }
    } else {
        py.None().into_bound(py)
    };
    Ok((items, user))
}

#[pyfunction]
pub(super) fn catalogue_download_request<'py>(
    source: &str,
    key: &str,
    cookie: &Value<'py>,
) -> PyResult<Option<(String, Dict<'py>)>> {
    let py = cookie.py();
    Ok(match source {
        "archive" => Some((format!("/metadata/{key}"), PyDict::new(py))),
        "libgen" => Some(("/ads.php".into(), obj!(py,"params"=>obj!(py,"md5"=>key)))),
        "zlib" if cookie.is_truthy()? => {
            Some((format!("/eapi{key}/file"), obj!(py,"cookie"=>cookie)))
        }
        "flibusta" => None,
        _ => return Err(PyValueError::new_err(())),
    })
}

#[pyfunction]
pub(super) fn catalogue_download_link<'py>(
    source: &str,
    key: &str,
    fmt: &str,
    raw: &Value<'py>,
    route: &Value<'py>,
) -> PyResult<Value<'py>> {
    let link = match source {
        "archive" => {
            let path = archive_book_path(&json_decode(raw)?.get_item("files")?, fmt, key)?;
            return Ok(PyString::new(raw.py(), &path).into_any());
        }
        "libgen" => {
            let links = html_tree(raw, Some("utf-8"))?.call_method1("xpath", (".//a/@href",))?;
            catalogue_href(&links, key)?
        }
        "zlib" => {
            let result = json_decode(raw)?;
            if !result.call_method1("get", ("success",))?.eq(1)? {
                return Err(PyValueError::new_err(()));
            }
            result.get_item("file")?.get_item("downloadLink")?
        }
        _ => return Err(PyValueError::new_err(())),
    };
    route.call1((source, link))
}

#[pyfunction]
pub(super) fn catalogue_targets<'py>(
    q: &Value<'py>,
    torrent: bool,
    books: &Value<'py>,
    enabled: &str,
) -> PyResult<(String, Value<'py>)> {
    let query = catalogue_query(q.getattr("query")?.extract()?);
    if query.is_empty() {
        return Err(PyValueError::new_err(()));
    }
    let sources = if torrent {
        catalogue_trackers(q.getattr("trackers")?.extract()?, enabled)
            .into_pyobject(q.py())?
            .into_any()
    } else {
        books.clone()
    };
    if !sources.is_truthy()? {
        return Err(PyValueError::new_err(()));
    }
    Ok((query, sources))
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(exa_response, m)?)?;
    m.add_function(wrap_pyfunction!(youtube_metadata, m)?)?;
    m.add_function(wrap_pyfunction!(web_content, m)?)?;
    m.add_function(wrap_pyfunction!(web_redirect, m)?)?;
    m.add_function(wrap_pyfunction!(web_limits, m)?)?;
    m.add_function(wrap_pyfunction!(web_failure, m)?)?;
    m.add_function(wrap_pyfunction!(web_cached_page, m)?)?;
    m.add_function(wrap_pyfunction!(catalogue_payload, m)?)?;
    m.add_function(wrap_pyfunction!(catalogue_download_request, m)?)?;
    m.add_function(wrap_pyfunction!(catalogue_download_link, m)?)?;
    m.add_function(wrap_pyfunction!(catalogue_targets, m)?)?;
    Ok(())
}
