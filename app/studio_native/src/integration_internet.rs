//! Веб-инструменты. Выбор поставщика, загрузка источников и повторы только с одобренной программой.
use super::gather;
use crate::async_task::{Io, Task, Value};
use crate::directory_search::{web_cache_request, web_exa_result, web_research_source};
use crate::search_results::{exa_page, exa_results};
use crate::web_delivery::{web_video_cleanup, web_video_retry};
use crate::web_inputs::{exa_page_request, exa_search_request};
use crate::web_requests::web_exa_headers;
use crate::web_responses::web_cached_page;
use pyo3::IntoPyObjectExt;
use pyo3::exceptions::{PyIndexError, PyTimeoutError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList};
use std::path::PathBuf;

fn page_error<T>(py: Python<'_>, value: PyResult<T>) -> PyResult<T> {
    match value {
        Err(err) if err.is_instance_of::<PyValueError>(py) => Err(PyErr::from_value(
            py.import("web")?
                .call_method1("ToolError", (err.value(py).str()?,))?,
        )),
        other => other,
    }
}

#[pyfunction]
fn web_exa_query(key: Value, value: String, page: bool) -> Task {
    Task::new(move |io| async move {
        let reply = io.wait(|py|{
            let app = py.import("web")?;
            let (path,body) = if page {
                let max = app.getattr("PAGE_MAX")?.extract()?;
                ("/contents",page_error(py,exa_page_request(py,&value,max))?)
            } else {
                ("/search",exa_search_request(py,&value,app.getattr("SEARCH_RESULTS")?.extract()?)?)
            };
            let Some(headers) = web_exa_headers(key.bind(py))? else {
                return Err(PyErr::from_value(app.call_method1("ToolError",(app.getattr("BAD_KEY")?,))?));
            };
            let options = obj!(py, "json"=>body, "headers"=>headers, "timeout"=>app.getattr("EXA_TIMEOUT_SEC")?);
            let url = app.getattr("EXA_URL")?.add(path)?;
            app.getattr("state")?.getattr("HTTP")?.call_method("post",(url,),Some(&options))
        }).await;
        Python::attach(|py| {
            let app = py.import("web")?;
            let http = app.getattr("httpx")?;
            let error = app.getattr("ToolError")?;
            let response = match reply {
                Err(e) if e.matches(py, &http.getattr("TimeoutException")?)? => {
                    let seconds = app.getattr("EXA_TIMEOUT_SEC")?;
                    return Err(PyErr::from_value(
                        error.call1((format!("Exa не ответил за {seconds} с"),))?,
                    ));
                }
                Err(e) if e.matches(py, &http.getattr("HTTPError")?)? => {
                    let kind = e.get_type(py).name()?;
                    return Err(PyErr::from_value(
                        error.call1((format!("Exa недоступен: {kind}"),))?,
                    ));
                }
                other => other?,
            };
            let data = web_exa_result(
                response.bind(py),
                app.getattr("BAD_KEY")?.extract()?,
                &error,
            )?
            .into_bound_py_any(py)?;
            let result = if page {
                let max = app.getattr("PAGE_MAX")?.extract()?;
                page_error(
                    py,
                    exa_page(&data, &value, max, app.getattr("PAGE_CUT")?.extract()?),
                )?
            } else {
                exa_results(
                    &value,
                    &data,
                    app.getattr("SEARCH_RESULTS")?.extract()?,
                    app.getattr("URL_MAX")?.extract()?,
                )?
            };
            Ok(result.into_any().unbind())
        })
    })
}

#[pyfunction]
fn web_read_page(url: Value, key: Value, cache: Value, limit: usize) -> Task {
    Task::new(move |io| async move {
        let (saved, token) = Python::attach(|py| {
            let (saved, token) =
                web_cache_request(url.bind(py), key.bind(py), cache.bind(py), limit)?;
            Ok::<_, PyErr>((saved.unbind(), token.unbind()))
        })?;
        if !Python::attach(|py| saved.is_none(py)) {
            return Ok(saved);
        }
        let result = io
            .wait(|py| {
                let web = py.import("web")?;
                if token.is_truthy(py)? {
                    web.call_method1("page", (token, &url))
                } else {
                    web.call_method1("_public_page", (&url,))
                }
            })
            .await?;
        Python::attach(|py| {
            web_cached_page(url.bind(py), cache.bind(py), result.bind(py), limit)?.into_py_any(py)
        })
    })
}

fn source(row: Value, cache: Value, active: Value, limit: usize) -> Task {
    Task::new(move |io| async move {
        // Отказ политики прерывает весь поиск. Ошибка чтения одной страницы затрагивает только её.
        let url = Python::attach(|py| {
            web_research_source(
                row.bind(py),
                limit,
                active.bind(py),
                &py.import("web")?.getattr("ToolError")?,
            )
        })?;
        let Some(url) = url else {
            return Ok(Python::attach(|py| py.None()));
        };
        let result = io
            .wait(|py| {
                py.import("web")?
                    .call_method1("_cached", (url, py.None(), cache))
            })
            .await;
        Python::attach(|py| match result {
            Err(e) if e.matches(py, &py.import("web")?.getattr("ToolError")?)? => Ok(py.None()),
            other => other?.bind(py).get_item("text").map(Bound::unbind),
        })
    })
}

#[pyfunction]
fn web_read_sources(rows: Value, cache: Value, active: Value, limit: usize) -> Task {
    Task::new(move |io| async move {
        io.wait(|py| {
            let mut requests = Vec::new();
            for row in rows.bind(py).try_iter()? {
                requests.push(source(
                    row?.unbind(),
                    cache.clone_ref(py),
                    active.clone_ref(py),
                    limit,
                ));
            }
            gather(py, requests)
        })
        .await
    })
}

async fn binary(io: &Io, active: &Value, default: &Value, refresh: bool) -> PyResult<Value> {
    io.wait(|py| {
        let opts = if refresh {
            Some(obj!(py,"refresh"=>true))
        } else {
            None
        };
        py.import("asyncio")?
            .call_method("to_thread", (active, default), opts.as_ref())
    })
    .await
}

#[pyfunction]
fn web_run_video(argv: Vec<Value>, active: Value, run: Value, timeout: Value) -> Task {
    Task::new(move |io| async move {
        let step = async {
            let Some((default, args)) = argv.split_first() else {
                return Err(PyIndexError::new_err("list index out of range"));
            };
            let mut tool = binary(&io, &active, default, false).await?;
            for refresh in [false, true] {
                let output = io
                    .wait(|py| {
                        let argv = PyList::new(
                            py,
                            std::iter::once(&tool).chain(args).collect::<Vec<_>>(),
                        )?;
                        run.bind(py).call1((argv, &timeout))
                    })
                    .await?;
                if refresh || !Python::attach(|py| web_video_retry(output.bind(py)))? {
                    return Ok(output);
                }
                let candidate = binary(&io, &active, default, true).await?;
                if Python::attach(|py| candidate.bind(py).eq(&tool))? {
                    return Ok(output);
                }
                tool = candidate;
            }
            unreachable!()
        }
        .await;
        Python::attach(|py| match step {
            Err(e) if e.is_instance_of::<PyTimeoutError>(py) => {
                let message = format!("YouTube не ответил за {} с", timeout.bind(py));
                Err(PyErr::from_value(
                    py.import("web")?.call_method1("ToolError", (message,))?,
                ))
            }
            result => result,
        })
    })
}

#[pyfunction]
fn web_read_video(
    video: Value,
    folder: PathBuf,
    name: String,
    options: (bool, bool, bool),
    language: String,
) -> Task {
    Task::new(move |io| async move {
        let result = async {
            let probe = io
                .wait(|py| {
                    py.import("web")?
                        .call_method1("_yt", (video.getattr(py, "probe")?,))
                })
                .await?;
            let metadata = io
                .wait(|py| {
                    let app = py.import("web")?;
                    let prefix = format!("{}/{name}", folder.display());
                    let args = (
                        video.getattr(py, "inspect")?,
                        probe,
                        options,
                        language,
                        prefix,
                        app.getattr("_yt_words")?,
                        app.getattr("ToolError")?,
                    );
                    app.getattr("asyncio")?.call_method1("to_thread", args)
                })
                .await?;
            let (immediate, track) =
                Python::attach(|py| metadata.extract::<(Option<Value>, Value)>(py))?;
            if let Some(immediate) = immediate {
                return Ok(immediate);
            }
            let (command, path, info, identity, auto) =
                Python::attach(|py| track.extract::<(Value, Value, Value, Value, bool)>(py))?;
            let outcome = io
                .wait(|py| py.import("web")?.call_method1("_yt", (command,)))
                .await?;
            io.wait(|py| {
                let app = py.import("web")?;
                let formatter = if options.1 {
                    Some(py.import("document_layout")?.getattr("subtitles")?)
                } else {
                    None
                };
                let limits = (app.getattr("PARAGRAPH_SEC")?, app.getattr("SUBS_MAX")?);
                let handlers = (limits, app.getattr("_yt_words")?, app.getattr("ToolError")?);
                let read = app.getattr("core")?.getattr("web_video_result")?;
                app.getattr("asyncio")?.call_method1(
                    "to_thread",
                    (
                        read, path, outcome, info, identity, auto, formatter, handlers,
                    ),
                )
            })
            .await
        }
        .await;
        Python::attach(|py| web_video_cleanup(py, folder, &name))?;
        result
    })
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(web_exa_query, m)?)?;
    m.add_function(wrap_pyfunction!(web_read_page, m)?)?;
    m.add_function(wrap_pyfunction!(web_read_sources, m)?)?;
    m.add_function(wrap_pyfunction!(web_run_video, m)?)?;
    m.add_function(wrap_pyfunction!(web_read_video, m)?)
}
