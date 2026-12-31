//! Публичные страницы, подписки и плейлисты. Чтение ограничено по байтам
//! и по времени, разбор документа выполняется после освобождения соединения.
use super::{Task, Value};
use crate::bounded_body::read_limited;
use crate::search_results::direct_page;
use crate::web_delivery::{web_page_response, web_video_output};
use crate::web_inputs::playlist_command;
use crate::work_schedule::work_due;
use pyo3::IntoPyObjectExt;
use pyo3::exceptions::{PyException, PyLookupError, PyOSError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyTuple};

#[pyfunction]
fn web_receive_page(response: Value, url: String, torrent: bool, feed: bool) -> Task {
    Task::new(move |io| async move {
        let (redirect, kind) = Python::attach(|py| {
            let app = py.import("web_page")?;
            let feeds = if feed {
                Some(app.getattr("FEEDS")?)
            } else {
                None
            };
            web_page_response(
                &url,
                response.bind(py),
                &app.getattr("REDIRECTS")?,
                torrent,
                feeds.as_ref(),
            )
        })?;
        if let Some(target) = redirect {
            return Python::attach(|py| (target, py.None()).into_py_any(py));
        }
        let bytes = io
            .wait(|py| {
                let stream = response.bind(py).call_method0("aiter_raw")?;
                let max = py.import("web_page")?.getattr("MAX_BYTES")?.extract()?;
                py.import("studio_native")?
                    .call_method1("execute", (read_limited(&stream, max)?,))
            })
            .await?;
        Python::attach(|py| {
            if bytes.is_none(py) {
                return Err(PyValueError::new_err("size"));
            }
            (
                py.None(),
                (bytes, kind, response.getattr(py, "charset_encoding")?),
            )
                .into_py_any(py)
        })
    })
}

#[pyfunction]
fn fetch(_timer: Value, url: Value, feed: bool) -> Task {
    Task::new(move |io| async move {
        io.wait(|py| {
            let options = if feed {
                Some(obj!(py, "feed"=>true))
            } else {
                None
            };
            py.import("web_page")?
                .call_method("_fetch", (url,), options.as_ref())
        })
        .await
    })
}

#[pyfunction]
fn web_source(url: Value, topic: Value, feed: bool) -> Task {
    Task::new(move |io| async move {
        let read = async {
            let reply = io
                .wait(|py| {
                    let timeout = py.import("web_page")?.getattr("TIMEOUT")?;
                    let timer = if feed {
                        py.import("clock")?.call_method1("TIMEOUT", (timeout,))?
                    } else {
                        py.import("asyncio")?.call_method1("timeout", (timeout,))?
                    };
                    py.import("studio_native")?
                        .call_method1("within", (timer, wrap_pyfunction!(fetch, py)?, &url, feed))
                })
                .await?;
            io.wait(|py| {
                let (raw, kind, encoding): (Value, Value, Value) = reply.extract(py)?;
                let pool = py.import("asyncio")?.getattr("to_thread")?;
                if feed {
                    pool.call1((
                        py.import("work_news")?.getattr("parse")?,
                        raw,
                        kind,
                        encoding,
                        url,
                        topic,
                    ))
                } else {
                    pool.call1((
                        py.import("web_page")?.getattr("_extract")?,
                        raw,
                        kind,
                        encoding,
                    ))
                }
            })
            .await
        }
        .await;
        read.or_else(|error| {
            Python::attach(|py| {
                let http = py.import("httpx")?;
                let unavailable = error.is_instance_of::<PyValueError>(py)
                    || error.is_instance_of::<PyLookupError>(py)
                    || error.is_instance_of::<PyOSError>(py)
                    || error.matches(py, &py.import("web_page")?.getattr("ParserError")?)?
                    || error.matches(py, &http.getattr("HTTPError")?)?;
                if feed {
                    let app = py.import("work_news")?;
                    if unavailable
                        || error.matches(py, &app.getattr("ParseError")?)?
                        || error.matches(py, &app.getattr("DefusedXmlException")?)?
                        || error.matches(py, &http.getattr("InvalidURL")?)?
                    {
                        return Ok(py.None());
                    }
                } else if unavailable {
                    return Err(PyValueError::new_err("страница недоступна для чтения"));
                }
                Err(error)
            })
        })
    })
}

#[pyfunction]
fn web_public_result(url: String, maximum: usize, cut: String, error: Value) -> Task {
    Task::new(move |io| async move {
        let result = io
            .wait(|py| py.import("web_page")?.call_method1("read", (&url,)))
            .await;
        Python::attach(|py| {
            let (title, body): (String, String) = match result {
                Err(e) if e.is_instance_of::<PyValueError>(py) => {
                    return Err(PyErr::from_value(
                        error.bind(py).call1((e.value(py).str()?,))?,
                    ));
                }
                other => other?.extract(py)?,
            };
            Ok(direct_page(py, &url, &title, &body, maximum, &cut)?
                .into_any()
                .unbind())
        })
    })
}

#[pyfunction]
fn web_download_process(argv: Vec<Value>, timeout: Value) -> Task {
    Task::new(move |io| async move {
        let process = io.wait(|py| {
            let web = py.import("web")?;
            let pipe = web.getattr("PIPE")?;
            let params = obj!(py, "stdin"=>web.getattr("DEVNULL")?, "stdout"=>&pipe, "stderr"=>&pipe, "env"=>web.call_method0("_env")?);
            py.import("asyncio")?.call_method("create_subprocess_exec", PyTuple::new(py,argv)?, Some(&params))
        }).await.or_else(|e| {
            Python::attach(|py| {
                if e.is_instance_of::<PyOSError>(py) {
                    return Err(PyErr::from_value(py.import("web")?.call_method1("ToolError", ("чтение YouTube на сервере недоступно",))?));
                }
                Err(e)
            })
        })?;
        let data = io
            .wait(|py| {
                py.import("web")?
                    .call_method1("communicate", (&process, timeout))
            })
            .await?;
        Python::attach(|py| {
            let (out, err): (Value, Value) = data.extract(py)?;
            (process.getattr(py, "returncode")?, out, err).into_py_any(py)
        })
    })
}

#[pyfunction]
fn read_playlist(_slot: Value, command: Value) -> Task {
    Task::new(move |io| async move {
        let output = io
            .wait(|py| py.import("web")?.call_method1("_yt", (command,)))
            .await?;
        Python::attach(|py| {
            let app = py.import("web")?;
            web_video_output(
                output.bind(py),
                &app.getattr("_yt_words")?,
                &app.getattr("ToolError")?,
            )
            .map(Bound::unbind)
        })
    })
}

#[pyfunction]
fn web_playlist(url: String) -> Task {
    Task::new(move |io| async move {
        let raw = io
            .wait(|py| {
                let app = py.import("web")?;
                let command = match playlist_command(
                    &url,
                    &app.getattr("YOUTUBE_HOSTS")?,
                    app.getattr("YTDLP")?.extract()?,
                ) {
                    Err(e) if e.is_instance_of::<PyValueError>(py) => {
                        return Err(PyErr::from_value(
                            app.call_method1("ToolError", (e.value(py).str()?,))?,
                        ));
                    }
                    other => other?,
                };
                py.import("studio_native")?.call_method1(
                    "within",
                    (
                        app.getattr("YT_SLOTS")?,
                        wrap_pyfunction!(read_playlist, py)?,
                        command,
                    ),
                )
            })
            .await?;
        io.wait(|py| {
            let app = py.import("web")?;
            let parse = app.getattr("core")?.getattr("web_video_playlist")?;
            py.import("asyncio")?
                .call_method1("to_thread", (parse, raw, app.getattr("ToolError")?))
        })
        .await
    })
}

#[pyfunction]
fn work_tick() -> Task {
    Task::new(move |io| async move {
        let allowed = Python::attach(|py| {
            py.import("work_news")?.call_method0("reminders")?;
            py.import("cleaner_route")?
                .call_method1("web_allowed", (py.None(),))?
                .is_truthy()
        })?;
        if allowed {
            io.wait(|py| {
                let due = work_due(
                    &py.import("state")?.getattr("DB")?,
                    &py.import("clock")?.call_method0("NOW")?,
                )?;
                let daily = py.import("work_news")?.getattr("_daily")?;
                let mut tasks = Vec::new();
                for row in due.try_iter()? {
                    let row = row?;
                    tasks.push(daily.call1((
                        row.get_item(0)?,
                        row.get_item(1)?,
                        row.get_item(2)?,
                    ))?);
                }
                py.import("asyncio")?
                    .call_method1("gather", PyTuple::new(py, tasks)?)
            })
            .await?;
        }
        Ok(Python::attach(|py| py.None()))
    })
}

#[pyfunction]
fn work_watch() -> Task {
    Task::new(move |io| async move {
        loop {
            let result = io
                .wait(|py| py.import("work_news")?.call_method0("tick"))
                .await;
            if let Err(e) = result {
                Python::attach(|py| {
                    if !e.is_instance_of::<PyException>(py) {
                        return Err(e);
                    }
                    py.import("work_news")?
                        .getattr("log")?
                        .call_method1("warning", ("Не удалось обновить рабочие записи",))
                        .map(drop)
                })?;
            }
            io.wait(|py| py.import("clock")?.call_method1("SLEEP", (60,)))
                .await?;
        }
    })
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(web_receive_page, m)?)?;
    m.add_function(wrap_pyfunction!(web_source, m)?)?;
    m.add_function(wrap_pyfunction!(web_public_result, m)?)?;
    m.add_function(wrap_pyfunction!(web_download_process, m)?)?;
    m.add_function(wrap_pyfunction!(web_playlist, m)?)?;
    m.add_function(wrap_pyfunction!(work_tick, m)?)?;
    m.add_function(wrap_pyfunction!(work_watch, m)?)
}
