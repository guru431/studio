//! Выбор служб и ограниченная последовательность повторов одного скачивания.
use crate::media_broker::{download_proxy, download_url};
use crate::schema::at;
use crate::text::space;
use crate::workbench::download_ranges;
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PySet};

type Value<'py> = Bound<'py, PyAny>;
type List<'py> = Bound<'py, PyList>;
type Dict<'py> = Bound<'py, PyDict>;

#[pyfunction]
pub fn download_urls<'py>(urls: &List<'py>) -> PyResult<List<'py>> {
    let py = urls.py();
    let seen = PySet::empty(py)?;
    let out = PyList::empty(py);
    for url in urls {
        download_url(py, url.extract()?)?;
        if !seen.contains(&url)? {
            seen.add(&url)?;
            out.append(url)?;
        }
    }
    Ok(out)
}

#[pyfunction]
pub fn download_options(options: &Value<'_>) -> PyResult<()> {
    let py = options.py();
    let urls = options.getattr("urls")?;
    let flag = |key: &str| options.getattr(key)?.is_truthy();
    if flag("metadata_only")?
        && (urls.len()? != 1 || flag("cookies")? || flag("saved_cookies")? || flag("translate")?)
    {
        return Err(PyValueError::new_err("metadata"));
    }
    if flag("saved_cookies")? {
        if flag("cookies")? {
            return Err(PyValueError::new_err("saved cookies"));
        }
        for url in urls.try_iter()? {
            let parts = download_url(py, url?.extract()?)?;
            if !matches!(
                parts.getattr("hostname")?.extract()?,
                "youtube.com"
                    | "www.youtube.com"
                    | "m.youtube.com"
                    | "youtu.be"
                    | "music.youtube.com"
            ) {
                return Err(PyValueError::new_err("saved cookies"));
            }
        }
    }
    download_ranges(
        options.getattr("playlist_items")?.extract()?,
        options.getattr("playlist_start")?.extract()?,
        options.getattr("playlist_end")?.extract()?,
        options.getattr("trim_start")?.extract()?,
        options.getattr("trim_end")?.extract()?,
    )?;
    let proxy = options.getattr("proxy_url")?;
    if options.getattr("proxy")?.eq("custom")? {
        download_proxy(py, proxy.extract()?)?;
    } else if proxy.is_truthy()? {
        return Err(PyValueError::new_err("proxy"));
    }
    Ok(())
}

#[pyfunction]
pub fn broker_target<'py>(
    py: Python<'py>,
    raw: &str,
    scheme: Option<&str>,
) -> PyResult<(Value<'py>, String, u16)> {
    let parse = py.import("urllib.parse")?.getattr("urlsplit")?;
    let parts = match scheme {
        Some(s) => parse.call1((format!("{s}://{raw}"),))?,
        None => parse.call1((raw,))?,
    };
    let scheme = parts.getattr("scheme")?;
    let host = parts.getattr("hostname")?;
    if !matches!(scheme.extract()?, "http" | "https")
        || !host.is_truthy()?
        || !parts.getattr("username")?.is_none()
        || parts.getattr("fragment")?.is_truthy()?
    {
        return Err(PyValueError::new_err("target"));
    }
    let host = host
        .call_method1("encode", ("idna",))?
        .call_method1("decode", ("ascii",))?
        .extract::<String>()?;
    if host.chars().any(|c| space(c) || "/\\%?#".contains(c)) {
        return Err(PyValueError::new_err("host"));
    }
    let port = parts
        .getattr("port")?
        .extract::<Option<u16>>()?
        .unwrap_or(if scheme.eq("https")? { 443 } else { 80 });
    if port == 0 {
        return Err(PyValueError::new_err("port"));
    }
    Ok((parts, host, port))
}

#[pyfunction]
pub fn broker_endpoint<'py>(py: Python<'py>, url: &str) -> PyResult<(Value<'py>, u16)> {
    let parts = py
        .import("urllib.parse")?
        .call_method1("urlsplit", (url,))?;
    let default_port = match parts.getattr("scheme")?.extract()? {
        "http" => 80,
        "https" => 443,
        "socks4" | "socks4a" | "socks5" | "socks5h" => 1080,
        _ => return Err(PyValueError::new_err("proxy")),
    };
    if !parts.getattr("hostname")?.is_truthy()? {
        return Err(PyValueError::new_err("proxy"));
    }
    let port = parts
        .getattr("port")?
        .extract::<Option<u16>>()?
        .unwrap_or(default_port);
    if port == 0 {
        return Err(PyValueError::new_err("proxy port"));
    }
    Ok((parts, port))
}

#[pyfunction]
pub fn broker_route<'py>(job: &Value<'py>, status: &Dict<'py>) -> PyResult<Value<'py>> {
    let download = job.get_item("download")?;
    let mode = download.get_item("proxy")?;
    if download
        .call_method1("get", ("fallback_routes",))?
        .is_truthy()?
    {
        if let Some(route) = status.get_item("route")? {
            if route.eq("configured")? || route.eq("direct")? {
                return Ok(route);
            }
        }
    }
    Ok(mode)
}

#[pyfunction]
pub fn broker_services<'py>(
    job: &Dict<'py>,
    settings: &Value<'py>,
) -> PyResult<(List<'py>, Dict<'py>)> {
    let py = job.py();
    let active =
        |key: &str| at(job, &["edit", key]).is_some_and(|v| v.is_truthy().unwrap_or(false));
    let service = PyDict::new(py);
    let endpoints = if active("asr") {
        for key in ["asr", "asr_key", "asr_pin"] {
            service.set_item(key, settings.get_item(key)?)?;
        }
        settings
            .get_item("asr")?
            .call_method0("split")?
            .cast_into::<PyList>()?
    } else if active("remote") {
        for key in ["remote", "remote_key"] {
            service.set_item(key, settings.get_item(key)?)?;
        }
        PyList::new(py, [settings.get_item("remote")?])?
    } else {
        PyList::empty(py)
    };
    Ok((endpoints, service))
}

#[pyfunction]
pub fn broker_counts<'py>(service: &Dict<'py>) -> PyResult<Dict<'py>> {
    let counts = PyDict::new(service.py());
    for key in ["asr", "remote"] {
        if let Some(data) = service.get_item(key)? {
            if data.is_truthy()? {
                counts.set_item(
                    key,
                    data.extract::<&str>()?
                        .split(space)
                        .filter(|s| !s.is_empty())
                        .count(),
                )?;
            }
        }
    }
    Ok(counts)
}

pub(super) const ACTIVE_LIMIT: usize = 8;

#[pyfunction]
pub fn media_admission(active: &List<'_>, owners: &Value<'_>, uid: &Value<'_>) -> PyResult<bool> {
    if active.len() >= ACTIVE_LIMIT {
        return Ok(true);
    }
    let mut count = 0usize;
    for owner in owners.try_iter()? {
        count += usize::from(owner?.eq(uid)?);
    }
    Ok(count >= 3)
}

#[pyfunction]
pub fn worker_disposition(
    reason: &str,
    status: &Dict<'_>,
    cancelled: bool,
    failed: bool,
    download: bool,
) -> PyResult<(String, bool)> {
    let stopped = status.get_item("reason")?;
    let reason = if cancelled {
        "cancelled"
    } else {
        match stopped.as_ref().and_then(|v| v.extract::<&str>().ok()) {
            Some(s @ ("quota" | "space")) => s,
            _ => reason,
        }
    };
    let keep = (!reason.is_empty() || failed) && download && !matches!(reason, "space" | "quota");
    Ok((reason.to_owned(), keep))
}

#[pyfunction]
pub fn worker_cleanup(
    state: &Value<'_>,
    startup: bool,
    age: f64,
    lifetime: f64,
    purge: bool,
    cancelled: bool,
) -> Option<&'static str> {
    let state = state.extract::<&str>().unwrap_or_default();
    if purge {
        Some("purge")
    } else if startup && state == "running" {
        Some("restart")
    } else if age > lifetime {
        Some("purge")
    } else if cancelled && matches!(state, "queued" | "uploading" | "cancelled") && age > 10. {
        Some("cancel")
    } else {
        None
    }
}

#[pyclass]
pub struct DownloadAttempts {
    refresh: bool,
    cookies: bool,
    routes: std::vec::IntoIter<&'static str>,
    routing: bool,
}

#[pymethods]
impl DownloadAttempts {
    #[new]
    pub(super) fn new(options: &Dict<'_>) -> PyResult<Self> {
        let flag = |key: &str| options.call_method1("get", (key,))?.is_truthy();
        let mut routes = Vec::new();
        if flag("fallback_routes")? {
            let primary = options.as_any().get_item("proxy")?;
            for mode in ["configured", "direct"] {
                if !primary.eq(mode)? {
                    routes.push(mode);
                }
            }
        }
        Ok(Self {
            refresh: true,
            cookies: flag("saved_cookies")?,
            routes: routes.into_iter(),
            routing: false,
        })
    }

    pub(super) fn retry(
        &mut self,
        code: i64,
        reason: &str,
        login: bool,
        error: &str,
    ) -> Option<&'static str> {
        if !reason.is_empty() {
            return None;
        }
        if std::mem::take(&mut self.refresh) && code != 0 && error == "extractor" {
            return Some("refresh");
        }
        if std::mem::take(&mut self.cookies) && login {
            return Some("cookies");
        }
        if code != 0 && (self.routing || error != "extractor") {
            self.routing = true;
            return self.routes.next();
        }
        None
    }
}
