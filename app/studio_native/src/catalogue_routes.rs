//! Настройки каталогов, адреса файлов и выдача ранее найденных книг.
use crate::catalogues::catalogue_public;
use crate::text::trim;
use pyo3::exceptions::{PyKeyError, PyTypeError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList};

type Value<'py> = Bound<'py, PyAny>;
type Dict<'py> = Bound<'py, PyDict>;

#[pyfunction]
pub(super) fn catalogue_origin(py: Python<'_>, value: &str) -> PyResult<String> {
    let host = value.trim_end_matches('/');
    let parts = py
        .import("urllib.parse")?
        .call_method1("urlsplit", (host,))?;
    if !parts.getattr("scheme")?.eq("https")?
        || !parts.getattr("hostname")?.is_truthy()?
        || parts.getattr("username")?.is_truthy()?
        || parts.getattr("query")?.is_truthy()?
        || parts.getattr("fragment")?.is_truthy()?
    {
        return Err(PyValueError::new_err(()));
    }
    Ok(host.to_owned())
}

#[pyfunction]
pub(super) fn catalogue_account(raw: &Value<'_>, uid: &Value<'_>) -> PyResult<String> {
    let py = raw.py();
    let account = (|| -> PyResult<(String, String)> {
        let record = crate::agent_json::json_decode(raw)?.get_item(uid.str()?)?;
        Ok((
            record.get_item("userid")?.extract()?,
            record.get_item("key")?.extract()?,
        ))
    })();
    match account {
        Ok((id, key))
            if (1..=24).contains(&id.len())
                && id.bytes().all(|c| c.is_ascii_digit())
                && (8..=256).contains(&key.len())
                && key
                    .bytes()
                    .all(|c| c.is_ascii_alphanumeric() || matches!(c, b'-' | b'_')) =>
        {
            Ok(format!("remix_userid={id}; remix_userkey={key}"))
        }
        Err(e)
            if !e.is_instance_of::<PyValueError>(py)
                && !e.is_instance_of::<PyKeyError>(py)
                && !e.is_instance_of::<PyTypeError>(py) =>
        {
            Err(e)
        }
        _ => Ok(String::new()),
    }
}

#[pyfunction]
pub(super) fn catalogue_file_route(
    py: Python<'_>,
    base: &str,
    link: &str,
    configured: &str,
) -> PyResult<String> {
    let parse = py.import("urllib.parse")?;
    let split = parse.getattr("urlsplit")?;
    let path = parse.call_method1("unquote", (split.call1((link,))?.getattr("path")?,))?;
    let path = path.extract::<&str>()?;
    if path.split('/').any(|p| p == "..") || path.contains('\\') {
        return Err(PyValueError::new_err(()));
    }
    let parts = split.call1((parse.call_method1("urljoin", (format!("{base}/"), link))?,))?;
    if !parts.getattr("scheme")?.eq("https")?
        || !parts.getattr("hostname")?.is_truthy()?
        || !parts.getattr("username")?.is_none()
        || parts.getattr("fragment")?.is_truthy()?
        || parts
            .getattr("path")?
            .extract::<&str>()?
            .split('/')
            .any(|p| p == "..")
        || link.contains('\\')
    {
        return Err(PyValueError::new_err(()));
    }
    let netloc = parts
        .getattr("netloc")?
        .call_method0("lower")?
        .extract::<String>()?;
    if !split.call1((base,))?.getattr("netloc")?.eq(&netloc)?
        && !configured
            .split(',')
            .any(|entry| trim(entry).to_lowercase() == netloc)
    {
        return Err(PyValueError::new_err(()));
    }
    parts.call_method0("geturl")?.extract()
}

#[pyfunction]
pub(crate) fn catalogue_headers<'py>(
    source: &str,
    route: &str,
    cookie: &Value<'py>,
    download: bool,
    api_key: &Value<'py>,
) -> PyResult<Dict<'py>> {
    let headers = PyDict::new(cookie.py());
    if source == "jackett" {
        headers.set_item("X-Api-Key", api_key)?;
    }
    if source == "zlib" && cookie.is_truthy()? && route.starts_with("/eapi/") && !download {
        headers.set_item("Cookie", cookie)?;
    }
    Ok(headers)
}

#[pyfunction(signature=(searches,uid,code,now,torrent=None))]
pub(super) fn catalogue_recall<'py>(
    searches: &Dict<'py>,
    uid: &Value<'py>,
    code: &Value<'py>,
    now: f64,
    torrent: Option<bool>,
) -> PyResult<Value<'py>> {
    let Some(entry) = searches.get_item((uid, code))? else {
        return if now < 0. {
            Ok(PyList::empty(searches.py()).into_any())
        } else {
            Err(PyValueError::new_err(()))
        };
    };
    if entry.get_item(0)?.le(now)? {
        return Err(PyValueError::new_err(()));
    }
    let rows = entry.get_item(1)?;
    if let Some(torrent) = torrent {
        if rows.is_truthy()? {
            let first = rows.get_item(0)?;
            if (first.contains("private")? || first.contains("torrent")?) != torrent {
                return Err(PyValueError::new_err(()));
            }
        }
    }
    Ok(rows)
}

#[pyfunction]
pub(super) fn catalogue_response<'py>(
    rows: &Bound<'py, PyList>,
    code: &Value<'py>,
    missing: &Value<'py>,
    quota: &Value<'py>,
) -> PyResult<Dict<'py>> {
    Ok(
        obj!(rows.py(),"results"=>catalogue_public(rows)?,"search_id"=>code,"unavailable"=>missing,"quota"=>quota),
    )
}

#[pyfunction]
pub(super) fn catalogue_selection(
    rows: &Bound<'_, PyList>,
    number: i64,
    formats: &Value<'_>,
    origin: &Value<'_>,
) -> PyResult<(String, String, String)> {
    if number <= 0 || number as usize > rows.len() {
        return Err(PyValueError::new_err(()));
    }
    let item = rows.get_item(number as usize - 1)?;
    let source = item.get_item("source")?.extract::<String>()?;
    let Some(key) = item
        .call_method1("get", ("_file",))?
        .extract::<Option<String>>()?
        .filter(|s| !s.is_empty())
    else {
        return Err(PyValueError::new_err(()));
    };
    let fmt = item.call_method1("get", ("format",))?;
    if !formats.contains(&fmt)?
        || !item
            .get_item("url")?
            .extract::<&str>()?
            .starts_with(&format!("{}/", origin.call1((&source,))?))
    {
        return Err(PyValueError::new_err(()));
    }
    if source == "zlib" {
        let valid = key
            .strip_prefix("/book/")
            .and_then(|s| s.split_once('/'))
            .is_some_and(|(id, hash)| {
                !id.is_empty()
                    && id.bytes().all(|c| c.is_ascii_digit())
                    && !hash.is_empty()
                    && hash.bytes().all(|c| c.is_ascii_alphanumeric())
            });
        if !valid {
            return Err(PyValueError::new_err(()));
        }
    }
    Ok((source, key, fmt.extract()?))
}

#[pyfunction]
pub(super) fn catalogue_unpacked<'py>(entries: &Value<'py>, fmt: &str) -> PyResult<Value<'py>> {
    if entries.len()? != 1 {
        return Err(PyValueError::new_err(()));
    }
    let entry = entries.get_item(0)?;
    if !entry
        .get_item(0)?
        .extract::<&str>()?
        .to_lowercase()
        .ends_with(&format!(".{fmt}"))
    {
        return Err(PyValueError::new_err(()));
    }
    entry.get_item(1)
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(catalogue_origin, m)?)?;
    m.add_function(wrap_pyfunction!(catalogue_account, m)?)?;
    m.add_function(wrap_pyfunction!(catalogue_file_route, m)?)?;
    m.add_function(wrap_pyfunction!(catalogue_headers, m)?)?;
    m.add_function(wrap_pyfunction!(catalogue_recall, m)?)?;
    m.add_function(wrap_pyfunction!(catalogue_response, m)?)?;
    m.add_function(wrap_pyfunction!(catalogue_selection, m)?)?;
    m.add_function(wrap_pyfunction!(catalogue_unpacked, m)?)?;
    Ok(())
}
