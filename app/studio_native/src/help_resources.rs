//! Руководства включённых серверов MCP. Читаем только объявленные
//! ресурсы с нужной аудиторией, закрываем сеанс также при отмене.
use crate::{
    async_task::{Task, Value, gather},
    prompt_rules::guide_index,
    sqlite::Obj,
    tool_responses::guide_resources,
};
use pyo3::exceptions::{PyException, PyOSError, PyTimeoutError};
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList};

fn app(py: Python<'_>) -> PyResult<Bound<'_, PyModule>> {
    py.import("help")
}

pub(super) fn not_found(py: Python<'_>) -> PyResult<PyErr> {
    let m = app(py)?;
    Ok(PyErr::from_value(m.getattr("mcp")?.call_method1(
        "refused",
        (m.getattr("NOT_FOUND")?, "not_found", 404),
    )?))
}

#[pyfunction]
fn help_topics<'py>(py: Python<'py>, lang: &str) -> PyResult<Bound<'py, PyDict>> {
    let m = app(py)?;
    let default = m.getattr("TOPIC_GUIDE")?;
    let path = if lang == "en" {
        let english = default.call_method1("with_name", ("help-guide.en.md",))?;
        if english.call_method0("is_file")?.is_truthy()? {
            english
        } else {
            default
        }
    } else {
        default
    };
    let read = || -> PyResult<_> {
        let lang = if path.getattr("name")?.extract::<&str>()?.ends_with(".en.md") {
            "en"
        } else {
            "ru"
        };
        let stamp = path.call_method0("stat")?.getattr("st_mtime_ns")?;
        Ok(obj!(py,"lang"=>lang,"topics"=>m.call_method1("_topics",(stamp,path))?))
    };
    match read() {
        Err(e) if e.is_instance_of::<PyOSError>(py) => Err(not_found(py)?),
        other => other,
    }
}

#[pyfunction]
fn help_resources(session: Value) -> Task {
    Task::new(move |io| async move {
        let catalog = io
            .wait(|py| {
                let sources = app(py)?.getattr("mcp_sources")?;
                sources.call_method1("catalog", (&session, sources.getattr("LIST_SEC")?))
            })
            .await?;
        let readable = Python::attach(|py| -> PyResult<_> {
            Ok(catalog
                .bind(py)
                .getattr("capabilities")?
                .call_method1("get", ("resources",))?
                .is_instance_of::<PyDict>())
        })?;
        if !readable {
            return Ok(Python::attach(|py| PyList::empty(py).into_any().unbind()));
        }
        let resources = io
            .wait(|py| session.bind(py).call_method0("resources"))
            .await?;
        Python::attach(|py| {
            let m = app(py)?;
            let found = guide_resources(
                resources.bind(py),
                m.getattr("MIME")?.extract()?,
                m.getattr("NAME_MAX")?.extract()?,
            )?;
            Ok(PyList::new(py, found)?.into_any().unbind())
        })
    })
}

fn session<'py>(item: &Obj<'py>, uid: i64) -> PyResult<Value> {
    let py = item.py();
    Ok(app(py)?
        .getattr("mcp")?
        .call_method("Session", (item,), Some(&obj!(py,"uid"=>uid)))?
        .unbind())
}

fn server(item: Value, uid: i64) -> Task {
    Task::new(move |io| async move {
        let session = Python::attach(|py| session(item.bind(py), uid))?;
        let reply = io
            .wait(|py| app(py)?.call_method1("guides", (&session,)))
            .await;
        let result = Python::attach(|py| match reply {
            Err(e) if e.is_instance_of::<PyException>(py) => {
                app(py)?.getattr("log")?.call_method1(
                    "info",
                    (
                        "mcp %d: руководства не прочитаны (%s)",
                        item.bind(py).get_item("id")?,
                        e.get_type(py).name()?,
                    ),
                )?;
                Ok(py.None())
            }
            other => other,
        });
        io.wait(|py| session.bind(py).call_method0("close")).await?;
        let resources = result?;
        Python::attach(|py| {
            if !resources.bind(py).is_truthy()? {
                return Ok(py.None());
            }
            let item = item.bind(py);
            Ok(obj!(py,"sid"=>item.get_item("id")?,"name"=>item.get_item("name")?,"resources"=>resources).into_any().unbind())
        })
    })
}

#[pyfunction]
fn help_index(uid: i64) -> Task {
    Task::new(move |io| async move {
        let titles = Python::attach(|py| {
            let m = app(py)?;
            match m
                .call_method0("guide")
                .and_then(|text| m.call_method1("headings", (text,)))
            {
                Err(e) if e.is_instance(py, &m.getattr("HTTPException")?) => {
                    Ok(PyList::empty(py).into_any().unbind())
                }
                result => result.map(Bound::unbind),
            }
        })?;
        let replies = io
            .wait(|py| {
                let m = app(py)?;
                let enabled = m.getattr("mcp")?.call_method(
                    "servers",
                    (uid,),
                    Some(&obj!(py,"enabled_only"=>true)),
                )?;
                let work = enabled
                    .try_iter()?
                    .map(|entry| entry.map(|item| server(item.unbind(), uid)))
                    .collect::<PyResult<Vec<_>>>()?;
                gather(py, work)
            })
            .await?;
        Python::attach(|py| {
            Ok(
                guide_index(py, titles.bind(py).extract()?, replies.bind(py).extract()?)?
                    .into_any()
                    .unbind(),
            )
        })
    })
}

#[pyfunction]
fn help_read_resource(uid: i64, body: Value) -> Task {
    Task::new(move |io| async move {
        let session = Python::attach(|py| {
            let item = app(py)?
                .getattr("mcp")?
                .call_method1("row", (uid, body.getattr(py, "sid")?))?;
            session(&item, uid)
        })?;
        let result = async {
            let reply = io
                .wait(|py| app(py)?.call_method1("guides", (&session,)))
                .await;
            let uri = Python::attach(|py| {
                let resources = match reply {
                    Err(e) if e.is_instance_of::<PyTimeoutError>(py) => {
                        return Err(PyErr::from_value(
                            app(py)?
                                .getattr("mcp")?
                                .call_method1("refused", ("MCP не ответил вовремя",))?,
                        ));
                    }
                    other => other?,
                };
                let uri = body.getattr(py, "uri")?;
                for item in resources.bind(py).try_iter()? {
                    if item?.get_item("uri")?.eq(&uri)? {
                        return Ok(uri);
                    }
                }
                Err(not_found(py)?)
            })?;
            let markdown = io
                .wait(|py| session.bind(py).call_method1("read_resource", (uri,)))
                .await?;
            Python::attach(|py| {
                Ok(
                    obj!(py,"markdown"=>app(py)?.call_method1("plain_links",(markdown,))?)
                        .into_any()
                        .unbind(),
                )
            })
        }
        .await;
        io.wait(|py| session.bind(py).call_method0("close")).await?;
        result
    })
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(help_topics, m)?)?;
    m.add_function(wrap_pyfunction!(help_resources, m)?)?;
    m.add_function(wrap_pyfunction!(help_index, m)?)?;
    m.add_function(wrap_pyfunction!(help_read_resource, m)?)?;
    Ok(())
}
