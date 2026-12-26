//! Входные URL инструментов поиска и аргументы чтения. Происхождение адресов,
// переключатель Интернета и проверка сетевых назначений остаются у сервера.
use crate::sources::youtube_path;
use crate::text::trim;
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyString};

type Value<'py> = Bound<'py, PyAny>;
type Dict<'py> = Bound<'py, PyDict>;

fn web_url<'py>(py: Python<'py>, url: &str) -> PyResult<Option<Value<'py>>> {
    let parse = py.import("urllib.parse")?.getattr("urlsplit")?;
    let parts = match parse.call1((url,)) {
        Err(err) if err.is_instance_of::<PyValueError>(py) => return Ok(None),
        result => result?,
    };
    Ok(matches!(
        parts.getattr("scheme")?.extract::<&str>()?,
        "http" | "https"
    )
    .then_some(parts))
}

#[pyfunction]
pub fn youtube_link(url: &Value<'_>, hosts: &Value<'_>) -> PyResult<Option<String>> {
    if !url.is_instance_of::<PyString>() {
        return Ok(None);
    }
    let Some(parts) = web_url(url.py(), trim(url.extract()?))? else {
        return Ok(None);
    };
    let hostname = parts.getattr("hostname")?;
    youtube_path(
        hostname.extract::<Option<&str>>()?.unwrap_or_default(),
        parts.getattr("path")?.extract()?,
        parts.getattr("query")?.extract()?,
        hosts,
    )
}

#[pyfunction]
pub fn playlist_command(url: &str, hosts: &Value<'_>, program: &str) -> PyResult<Vec<String>> {
    let invalid = || PyValueError::new_err("это не адрес ролика YouTube");
    let py = hosts.py();
    let parts = web_url(py, url)?.ok_or_else(invalid)?;
    let host = parts.getattr("hostname")?;
    if !host.eq("youtu.be")? && !hosts.contains(host)? {
        return Err(invalid());
    }
    let params = py
        .import("urllib.parse")?
        .call_method1("parse_qs", (parts.getattr("query")?,))?
        .cast_into::<PyDict>()?;
    let key = params.get_item("list")?.ok_or_else(invalid)?.get_item(0)?;
    let key = key.extract::<&str>()?;
    if !(2..=100).contains(&key.len())
        || !key
            .bytes()
            .all(|c| c.is_ascii_alphanumeric() || matches!(c, b'-' | b'_'))
    {
        return Err(invalid());
    }
    let mut args = vec![
        program,
        "--ignore-config",
        "--no-cache-dir",
        "--flat-playlist",
        "--playlist-end",
        "30",
        "-J",
    ]
    .into_iter()
    .map(str::to_owned)
    .collect::<Vec<_>>();
    args.push(format!("https://www.youtube.com/playlist?list={key}"));
    Ok(args)
}

#[pyfunction]
pub fn exa_search_request<'py>(py: Python<'py>, query: &str, limit: usize) -> PyResult<Dict<'py>> {
    Ok(
        obj!(py,"query"=>query,"type"=>"auto","numResults"=>limit,"contents"=>obj!(py,"highlights"=>true)),
    )
}

#[pyfunction]
pub fn exa_page_request<'py>(py: Python<'py>, url: &str, limit: usize) -> PyResult<Dict<'py>> {
    let valid = if let Some(parts) = web_url(py, url)? {
        parts.getattr("netloc")?.is_truthy()?
    } else {
        false
    };
    if !valid {
        return Err(PyValueError::new_err(
            "адрес страницы — только http или https",
        ));
    }
    Ok(obj!(py,"urls"=>vec![url],"text"=>obj!(py,"maxCharacters"=>limit)))
}

#[pyfunction]
pub fn page_content_type(content: &str, encoding: &str, torrent: bool) -> PyResult<String> {
    let kind = trim(content.split_once(';').map_or(content, |(head, _)| head)).to_lowercase();
    let allowed = if torrent {
        matches!(
            kind.as_str(),
            "application/x-bittorrent" | "application/octet-stream"
        )
    } else {
        matches!(
            kind.as_str(),
            "text/html" | "application/xhtml+xml" | "text/plain" | "application/pdf"
        )
    };
    if !allowed {
        return Err(PyValueError::new_err("content type"));
    }
    if !encoding.eq_ignore_ascii_case("identity") {
        return Err(PyValueError::new_err("encoding"));
    }
    Ok(kind)
}

#[pyfunction]
pub fn web_model_text<'py>(step: &Dict<'py>, nothing: &str) -> PyResult<Value<'py>> {
    if let Some(error) = step.get_item("error")? {
        return Ok(PyString::new(
            step.py(),
            &format!("Ошибка инструмента: {error}\n{nothing}"),
        )
        .into_any());
    }
    step.as_any().get_item("text")
}

#[pyfunction]
pub fn web_environment<'py>(
    py: Python<'py>,
    deno: &str,
    cache: &str,
    windows: Option<&str>,
) -> PyResult<Dict<'py>> {
    let env = obj!(py, "PATH"=>"/usr/local/bin:/usr/bin:/bin", "LANG"=>"C.UTF-8", "HOME"=>"/nonexistent",
        "DENO_DIR"=>deno,"XDG_CACHE_HOME"=>cache);
    if let Some(root) = windows {
        env.set_item("SYSTEMROOT", root)?;
    }
    Ok(env)
}
