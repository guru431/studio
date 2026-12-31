//! Справочники и книги: резервный маршрут только при сбое соединения.
//! За переадресацией следуем через новую проверку хоста без cookie и тела.
use super::{Task, Value};
use crate::bounded_body::read_limited;
use crate::directory_data::{catalogue_quota, torrent_content, torrent_target};
use crate::directory_delivery::catalogue_response_route;
use crate::directory_replies::reference_route;
use crate::directory_search::{
    catalogue_book_request, catalogue_book_rows, catalogue_connection, catalogue_profile,
    catalogue_torrent_rows,
};
use pyo3::IntoPyObjectExt;
use pyo3::exceptions::{PyAttributeError, PyKeyError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::PyDict;

#[pyfunction]
fn reference_open(
    stack: Value,
    service: String,
    method: Value,
    mut url: Value,
    conn: Value,
    auth: Value,
    mut options: Py<PyDict>,
) -> Task {
    Task::new(move |io| async move {
        let (direct, retry) = Python::attach(|py| {
            let env = py.import("os")?.getattr("environ")?;
            reference_route(&service, &env, options.bind(py), !conn.is_none(py))
        })?;
        if !Python::attach(|py| conn.is_none(py)) {
            let prepared = io
                .wait(|py| {
                    let params = obj!(py, "keyless"=>auth.is_none(py), "auth"=>auth);
                    py.import("upstream")?.call_method(
                        "_prepare",
                        (conn, &url, &options),
                        Some(&params),
                    )
                })
                .await?;
            (url, options) = Python::attach(|py| prepared.extract(py))?;
        }
        if direct {
            let attempt = io
                .wait(|py| {
                    let http = py.import("state")?.getattr("HTTP")?;
                    let stream =
                        http.call_method("stream", (&method, &url), Some(options.bind(py)))?;
                    stack
                        .bind(py)
                        .call_method1("enter_async_context", (stream,))
                })
                .await;
            match attempt {
                Err(e)
                    if retry
                        && Python::attach(|py| -> PyResult<bool> {
                            let http = py.import("httpx")?;
                            Ok(e.matches(py, &http.getattr("ConnectError")?)?
                                || e.matches(py, &http.getattr("ConnectTimeout")?)?)
                        })? => {}
                result => return result,
            }
        }
        let client = io
            .wait(|py| {
                let proxy = py.import("reference_routes")?.call_method0("proxy_url")?;
                let args = obj!(py,"proxy"=>proxy,"trust_env"=>false);
                let http = py
                    .import("httpx")?
                    .call_method("AsyncClient", (), Some(&args))?;
                stack.bind(py).call_method1("enter_async_context", (http,))
            })
            .await?;
        io.wait(|py| {
            let stream =
                client
                    .bind(py)
                    .call_method("stream", (method, url), Some(options.bind(py)))?;
            stack
                .bind(py)
                .call_method1("enter_async_context", (stream,))
        })
        .await
    })
}

#[pyfunction]
fn read_reply(
    response: Value,
    source: String,
    url: Value,
    download: bool,
    redirects: i64,
    limit: usize,
) -> Task {
    Task::new(move |io| async move {
        let follow = Python::attach(|py| {
            let next = catalogue_response_route(
                url.bind(py),
                response.bind(py),
                download,
                redirects,
                limit,
            )?;
            Ok::<_, PyErr>(next.map(|(url, options)| (url.unbind(), options.unbind())))
        })?;
        if let Some((target, next)) = follow {
            return io
                .wait(|py| {
                    py.import("library_search")?.call_method(
                        "request",
                        (source, target),
                        Some(next.bind(py)),
                    )
                })
                .await;
        }
        let bytes = io
            .wait(|py| {
                let input = response.bind(py).call_method0("aiter_bytes")?;
                py.import("studio_native")?
                    .call_method1("execute", (read_limited(&input, limit)?,))
            })
            .await?;
        if Python::attach(|py| bytes.is_none(py)) {
            return Err(PyValueError::new_err(()));
        }
        Ok(bytes)
    })
}

#[pyfunction]
fn catalogue_request(
    source: String,
    route: String,
    payload: (Value, Value),
    cookie: Value,
    download: bool,
    redirects: i64,
    limit: usize,
) -> Task {
    Task::new(move |io| async move {
        io.wait(|py| {
            let app = py.import("library_search")?;
            let providers = (
                py.import("os")?.getattr("environ")?,
                app.getattr("origin")?,
                app.getattr("file_route")?,
            );
            let (method, url, options) = catalogue_connection(
                &source,
                &route,
                cookie.bind(py),
                download,
                (payload.0.bind(py).clone(), payload.1.bind(py).clone()),
                providers,
            )?;
            options.set_item("conn", app.getattr("CATALOG")?)?;
            let context = py.import("reference_routes")?.call_method(
                "stream",
                (&source, method, &url),
                Some(&options),
            )?;
            py.import("studio_native")?.call_method1(
                "within",
                (
                    context,
                    wrap_pyfunction!(read_reply, py)?,
                    source,
                    url,
                    download,
                    redirects,
                    limit,
                ),
            )
        })
        .await
    })
}

#[pyfunction]
fn catalogue_books_query(source: String, query: String, format: String, uid: Value) -> Task {
    Task::new(move |io| async move {
        let (base, route, options) = Python::attach(|py| -> PyResult<_> {
            let app = py.import("library_search")?;
            let (base, route, options) = catalogue_book_request(
                &source,
                &query,
                &format,
                uid.bind(py),
                &app.getattr("origin")?,
                &app.getattr("zlib_user")?,
            )?;
            Ok((base.unbind(), route, options.unbind()))
        })?;
        let raw = io
            .wait(|py| {
                py.import("library_search")?.call_method(
                    "request",
                    (&source, route),
                    Some(options.bind(py)),
                )
            })
            .await?;
        let (rows, mut user, profile) = Python::attach(|py| -> PyResult<_> {
            let cookie = options.bind(py).call_method1("get", ("cookie",))?;
            let (rows, user, profile) = catalogue_book_rows(
                &source,
                &format,
                base.bind(py).extract()?,
                raw.bind(py),
                &cookie,
            )?;
            Ok((rows.unbind(), user.unbind(), profile))
        })?;
        if profile {
            let reply = io
                .wait(|py| {
                    let args = obj!(py,"cookie"=>options.bind(py).as_any().get_item("cookie")?);
                    py.import("library_search")?.call_method(
                        "request",
                        (&source, "/eapi/user/profile"),
                        Some(&args),
                    )
                })
                .await;
            user = Python::attach(|py| {
                let result =
                    reply.and_then(|data| catalogue_profile(data.bind(py)).map(Bound::unbind));
                match result {
                    Err(e)
                        if e.is_instance_of::<PyValueError>(py)
                            || e.is_instance_of::<PyAttributeError>(py)
                            || e.is_instance_of::<PyKeyError>(py)
                            || e.matches(
                                py,
                                &py.import("upstream")?.getattr("UpstreamRefused")?,
                            )?
                            || e.matches(py, &py.import("httpx")?.getattr("HTTPError")?)? =>
                    {
                        Ok(PyDict::new(py).into_any().unbind())
                    }
                    other => other,
                }
            })?;
        }
        Python::attach(|py| {
            let quota = if source == "zlib" {
                catalogue_quota(user.bind(py))?
            } else {
                None
            };
            (rows, quota).into_py_any(py)
        })
    })
}

#[pyfunction]
fn catalogue_tracker(name: String, query: Value, category: String) -> Task {
    Task::new(move |io| async move {
        let data = io
            .wait(|py| {
                let options = obj!(py, "params"=>obj!(py, "Query"=>query));
                let path = format!("/api/v2.0/indexers/{name}/results");
                py.import("library_search")?.call_method(
                    "request",
                    ("jackett", path),
                    Some(&options),
                )
            })
            .await?;
        Python::attach(|py| {
            let allowed = py
                .import("library_search")?
                .call_method0("allowed_categories")?;
            let rows = catalogue_torrent_rows(&name, &category, allowed.cast()?, data.bind(py))?;
            (rows, py.None()).into_py_any(py)
        })
    })
}

#[pyfunction]
fn torrent_file(_timer: Value, url: Option<String>) -> Task {
    Task::new(move |io| async move {
        io.wait(|py| {
            py.import("web_page")?
                .call_method("_fetch", (url,), Some(&obj!(py,"torrent"=>true)))
        })
        .await
    })
}

#[pyfunction]
fn catalogue_download_torrent(items: Value, number: isize) -> Task {
    Task::new(move |io| async move {
        let (magnet, url) = Python::attach(|py| torrent_target(items.bind(py).cast()?, number))?;
        if magnet.is_some() {
            return Python::attach(|py| (magnet, py.None()).into_py_any(py));
        }
        let response = io
            .wait(|py| {
                let timer = py.import("asyncio")?.call_method1("timeout", (30,))?;
                py.import("studio_native")?
                    .call_method1("within", (timer, wrap_pyfunction!(torrent_file, py)?, url))
            })
            .await?;
        Python::attach(|py| {
            let raw = response.bind(py).get_item(0)?;
            if !torrent_content(raw.extract()?) {
                return Err(PyValueError::new_err(()));
            }
            (py.None(), raw).into_py_any(py)
        })
    })
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(reference_open, m)?)?;
    m.add_function(wrap_pyfunction!(catalogue_request, m)?)?;
    m.add_function(wrap_pyfunction!(catalogue_books_query, m)?)?;
    m.add_function(wrap_pyfunction!(catalogue_tracker, m)?)?;
    m.add_function(wrap_pyfunction!(catalogue_download_torrent, m)?)
}
