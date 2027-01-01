//! Обработка заголовков и текстов публичных страниц, выбор поиска и проверка результата yt-dlp.
use crate::async_task::{Task, Value};
use crate::directory_search::{web_video_request, web_video_subtitles, web_video_track};
use crate::search_results::ddgs_step;
use crate::sqlite::Obj;
use crate::web_inputs::page_content_type;
use crate::web_requests::{web_page_headers, web_page_target};
use crate::web_responses::{web_content, web_redirect};
use crate::worker::extraction_error;
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyTuple};
use std::fs;
use std::io;
use std::path::PathBuf;

type Dict<'py> = Bound<'py, PyDict>;
type Handlers<'py> = ((f64, usize), Obj<'py>, Obj<'py>);

#[path = "web_tools.rs"]
mod tools;
pub(super) use tools::web_run;

/// При каждом переходе заново проверяем адрес. Имя остаётся в Host и SNI,
/// соединение открывается только с одним из уже проверенных IP.
#[pyfunction]
fn web_fetch(
    client: Value,
    mut url: String,
    torrent: bool,
    feed: bool,
    checks: (Value, Value),
) -> Task {
    let (resolve, named) = checks;
    Task::new(move |io| async move {
        'redirect: for _ in 0..5 {
            let addresses = io
                .wait(|py| {
                    let target = web_page_target(py, &url)?;
                    resolve
                        .bind(py)
                        .call(target, Some(&obj!(py, "public" => true)))
                })
                .await?;
            let (original, options, retry, ips) = Python::attach(|py| {
                let page = py.import("web_page")?;
                let http = page.getattr("httpx")?;
                let original = http.call_method1("URL", (&url,))?;
                let named = named.bind(py).call1((&original,))?.extract()?;
                let (headers, extensions) = web_page_headers(&original, named)?;
                let options = obj!(py, "headers" => headers, "extensions" => extensions);
                let retry = (
                    http.getattr("ConnectError")?,
                    http.getattr("ConnectTimeout")?,
                )
                    .into_pyobject(py)?;
                Ok::<_, PyErr>((
                    original.unbind(),
                    options.unbind(),
                    retry.unbind(),
                    addresses.extract::<Vec<String>>(py)?,
                ))
            })?;
            for ip in ips {
                let response = io
                    .wait(|py| {
                        let pinned = original.bind(py).call_method(
                            "copy_with",
                            (),
                            Some(&obj!(py, "host" => ip)),
                        )?;
                        let stream = client.bind(py).call_method(
                            "stream",
                            ("GET", pinned),
                            Some(options.bind(py)),
                        )?;
                        py.import("web_page")?
                            .call_method1("_receive", (stream, &url, torrent, feed))
                    })
                    .await;
                let response = match response {
                    Err(error) if Python::attach(|py| error.matches(py, retry.bind(py)))? => {
                        continue;
                    }
                    other => other?,
                };
                if let Some(next) =
                    Python::attach(|py| response.bind(py).get_item(0)?.extract::<Option<String>>())?
                {
                    url = next;
                    continue 'redirect;
                }
                return Python::attach(|py| response.bind(py).get_item(1).map(Bound::unbind));
            }
            return Err(PyValueError::new_err("connection"));
        }
        Err(PyValueError::new_err("redirects"))
    })
}

#[pyfunction(signature=(url, response, redirects, torrent, feeds=None))]
pub(super) fn web_page_response(
    url: &str,
    response: &Obj<'_>,
    redirects: &Obj<'_>,
    torrent: bool,
    feeds: Option<&Obj<'_>>,
) -> PyResult<(Option<String>, Option<String>)> {
    let headers = response.getattr("headers")?;
    let status = response.getattr("status_code")?.extract()?;
    if let Some(redirect) = web_redirect(url, status, &headers, redirects)? {
        return Ok((Some(redirect), None));
    }
    if feeds.is_none() || status != 200 {
        response.call_method0("raise_for_status")?;
    }
    let content = headers.call_method1("get", ("content-type", ""))?;
    let encoding = headers.call_method1("get", ("content-encoding", "identity"))?;
    if let Some(feeds) = feeds.filter(|_| status == 200) {
        let mime = content
            .extract::<&str>()?
            .split(';')
            .next()
            .unwrap_or_default();
        let kind = crate::text::trim(mime).to_lowercase();
        if feeds.contains(&kind)? {
            if !encoding.extract::<&str>()?.eq_ignore_ascii_case("identity") {
                return Err(PyValueError::new_err("encoding"));
            }
            return Ok((None, Some(kind)));
        }
        response.call_method0("raise_for_status")?;
    }
    let kind = page_content_type(content.extract()?, encoding.extract()?, torrent)?;
    Ok((None, Some(kind)))
}

#[pyfunction]
pub(super) fn web_page_document<'py>(
    raw: &Obj<'py>,
    kind: &str,
    encoding: Option<&str>,
    ignored: &Bound<'py, PyTuple>,
    documents: &Obj<'py>,
) -> PyResult<(String, String)> {
    let (title, text) = if kind == "application/pdf" {
        let text = match documents.call_method1("extract", ("source.pdf", raw)) {
            Ok(text) => text.extract::<String>()?,
            Err(e) if e.matches(raw.py(), &documents.getattr("DocumentError")?)? => {
                return Err(PyValueError::new_err("pdf"));
            }
            Err(e) => return Err(e),
        };
        (String::new(), text)
    } else {
        web_content(raw, kind, encoding, ignored)?
    };
    if crate::text::trim(&text).is_empty() {
        return Err(PyValueError::new_err("empty"));
    }
    Ok((title, text))
}

#[pyfunction]
fn web_search_fallback<'py>(
    query: &str,
    data: &Obj<'py>,
    limit: usize,
    maximum: usize,
    primary: &Obj<'py>,
    active: &Obj<'py>,
) -> PyResult<(Option<Dict<'py>>, bool)> {
    let preferred = ddgs_step(query, data, limit, maximum)?;
    let retry = preferred.is_none()
        && !primary.is_none()
        && (active.is_none() || active.call0()?.is_truthy()?);
    Ok((preferred, retry))
}

#[pyfunction]
pub(crate) fn web_video_retry(outcome: &Obj<'_>) -> PyResult<bool> {
    if !outcome.get_item(0)?.is_truthy()? {
        return Ok(false);
    }
    let err = outcome.get_item(2)?;
    Ok(extraction_error(&String::from_utf8_lossy(err.extract()?)))
}

#[pyfunction]
pub(super) fn web_video_output<'py>(
    outcome: &Obj<'py>,
    words: &Obj<'py>,
    error: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    if outcome.get_item(0)?.is_truthy()? {
        return Err(PyErr::from_value(
            error.call1((words.call1((outcome.get_item(2)?,))?,))?,
        ));
    }
    outcome.get_item(1)
}

#[pyclass(module = "studio_native._core", frozen)]
struct WebVideo {
    id: String,
    base: Vec<String>,
    canonical: String,
}

type VideoTrack<'py> = (
    Vec<String>,
    String,
    Dict<'py>,
    (String, String, String),
    bool,
);

#[pymethods]
impl WebVideo {
    #[new]
    fn new(url: &Obj<'_>, hosts: &Obj<'_>, program: &str, error: &Obj<'_>) -> PyResult<Self> {
        let (id, base, canonical) = web_video_request(url, hosts, program, error)?;
        Ok(Self {
            id,
            base,
            canonical,
        })
    }

    #[getter]
    fn probe(&self) -> Vec<String> {
        let mut command = self.base.clone();
        command.extend(["-J".to_owned(), self.canonical.clone()]);
        command
    }

    fn inspect<'py>(
        &self,
        outcome: &Obj<'py>,
        options: (bool, bool, bool),
        language: &str,
        prefix: &str,
        words: &Obj<'py>,
        error: &Obj<'py>,
    ) -> PyResult<(Option<Dict<'py>>, Option<VideoTrack<'py>>)> {
        let raw = web_video_output(outcome, words, error)?;
        let (result, track) = web_video_track(
            &raw,
            error,
            options,
            language,
            self.base.clone(),
            prefix,
            &self.canonical,
        )?;
        // subtitle_request restricts the key to one ASCII path component.
        let track = track.map(|(info, key, auto, command)| {
            let path = format!("{prefix}.{key}.vtt");
            let identity = (self.id.clone(), self.canonical.clone(), key);
            (command, path, info, identity, auto)
        });
        Ok((result, track))
    }
}

#[pyfunction]
fn web_video_result<'py>(
    path: PathBuf,
    outcome: &Obj<'py>,
    info: &Obj<'py>,
    identity: (String, String, String),
    auto: bool,
    formatter: &Obj<'py>,
    handlers: Handlers<'py>,
) -> PyResult<Dict<'py>> {
    let (limits, words, error) = handlers;
    if !outcome.get_item(0)?.eq(0)? || !info.py().detach(|| path.is_file()) {
        return Err(PyErr::from_value(
            error.call1((words.call1((outcome.get_item(2)?,))?,))?,
        ));
    }
    web_video_subtitles(
        path,
        info,
        (&identity.0, &identity.1, &identity.2),
        auto,
        formatter,
        limits,
        &error,
    )
}

#[pyfunction]
pub(crate) fn web_video_cleanup(py: Python<'_>, folder: PathBuf, name: &str) -> PyResult<()> {
    // Только файлы текущего запуска. Нельзя превратить пустой префикс в очистку всего каталога.
    if name.len() != 32 || !name.bytes().all(|c| matches!(c,b'0'..=b'9'|b'a'..=b'f')) {
        return Err(PyValueError::new_err("temporary prefix"));
    }
    let prefix = format!("{name}.");
    py.detach(move || -> io::Result<()> {
        let Ok(entries) = fs::read_dir(folder) else {
            return Ok(());
        };
        for entry in entries.flatten() {
            if entry.file_name().to_string_lossy().starts_with(&prefix) {
                match fs::remove_file(entry.path()) {
                    Ok(()) => {}
                    Err(err) if err.kind() == io::ErrorKind::NotFound => {}
                    Err(err) => return Err(err),
                }
            }
        }
        Ok(())
    })?;
    Ok(())
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(web_fetch, m)?)?;
    tools::register(m)?;
    m.add_class::<WebVideo>()?;
    m.add_function(wrap_pyfunction!(web_video_output, m)?)?;
    m.add_function(wrap_pyfunction!(web_page_response, m)?)?;
    m.add_function(wrap_pyfunction!(web_page_document, m)?)?;
    m.add_function(wrap_pyfunction!(web_search_fallback, m)?)?;
    m.add_function(wrap_pyfunction!(web_video_retry, m)?)?;
    m.add_function(wrap_pyfunction!(web_video_result, m)?)?;
    m.add_function(wrap_pyfunction!(web_video_cleanup, m)?)?;

    Ok(())
}
