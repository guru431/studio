//! Параллельное обнаружение возможностей одного набора серверов MCP.
use super::{close, gather};
use crate::async_task::{Io, Task, Value};
use crate::mcp_catalogue::{
    mcp_chat_source_card, mcp_empty_card, mcp_section_catalog, mcp_source_card,
};
use crate::mcp_file_bridge::mcp_media_limit;
use crate::mcp_session_state::mcp_catalog_view;
use pyo3::IntoPyObjectExt;
use pyo3::exceptions::{PyException, PyRecursionError, PyTimeoutError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList};

enum Query {
    Catalog(bool),
    Section(String),
    Upload(Value),
}

struct Source {
    uid: Value,
    item: Value,
    session: Value,
}

impl Source {
    async fn lookup(&self, io: &Io, query: &Query) -> PyResult<Value> {
        io.wait(|py| {
            let sources = py.import("mcp_sources")?;
            let timeout = match query {
                Query::Section(_) => py.import("mcp_sections")?.getattr("DISCOVERY_TIMEOUT")?,
                _ => sources.getattr("LIST_SEC")?,
            };
            let options = if let Query::Catalog(refresh) = query {
                Some(obj!(py, "refresh" => *refresh))
            } else {
                None
            };
            sources.call_method("catalog", (&self.session, timeout), options.as_ref())
        })
        .await
    }

    fn catalog(&self, py: Python<'_>, card: &Py<PyDict>, found: Value) -> PyResult<Value> {
        let app = py.import("mcp_client")?;
        let handlers = (
            app.getattr("access")?.getattr("tool_allowed")?,
            py.import("mcp_contracts")?.getattr("features")?,
            py.import("mcp_files")?.into_any(),
            app.getattr("mcp_sources")?,
        );
        let hints = app.call_method0("_hint_settings")?.extract()?;
        let db = py.import("state")?.getattr("DB")?;
        let out = mcp_catalog_view(
            &db,
            self.uid.bind(py),
            self.item.bind(py),
            card.bind(py),
            found.bind(py),
            hints,
            handlers,
        )?;
        Ok(out.into_any().unbind())
    }

    async fn section(
        &self,
        io: &Io,
        card: &Py<PyDict>,
        found: Value,
        section: &str,
    ) -> PyResult<Value> {
        let (listed, tools) = Python::attach(|py| {
            let app = py.import("mcp_sections")?;
            let listed = found.getattr(py, "tools")?;
            let options =
                obj!(py,"uid"=>&self.uid,"sid"=>self.session.getattr(py,"sid")?,"item"=>&self.item);
            let offered = app.call_method("supported", (section, &listed), Some(&options))?;
            let tools = py.get_type::<PyList>().call1((offered,))?;
            Ok::<_, PyErr>((listed, tools.unbind()))
        })?;
        if section == "chat" {
            let (choices, tool) = if Python::attach(|py| tools.is_truthy(py))? {
                let models = io
                    .wait(|py| {
                        py.import("mcp_sections")?
                            .call_method1("chat_models", (&self.session, &self.uid))
                    })
                    .await?;
                Python::attach(|py| models.extract::<(Value, Value)>(py))?
            } else {
                Python::attach(|py| (PyList::empty(py).into_any().unbind(), py.None()))
            };
            return Python::attach(|py| {
                let app = py.import("mcp_sections")?;
                let protected = self.item.bind(py).get_item("protected")?.is_truthy()?;
                let trusted = app
                    .getattr("protected_policy")?
                    .call_method1("mcp_model_trusted", (&self.item,))?
                    .is_truthy()?;
                let fields = app
                    .getattr("SamplingParams")?
                    .getattr("model_fields")?
                    .call_method0("keys")?;
                let fields = py.get_type::<PyList>().call1((fields,))?.extract()?;
                let out = mcp_chat_source_card(
                    card.bind(py),
                    tools.bind(py),
                    choices.bind(py),
                    tool.bind(py),
                    protected,
                    trusted,
                    fields,
                )?;
                Ok(out.into_any().unbind())
            });
        }
        io.wait(|py| {
            py.import("mcp_sections")?.call_method1(
                "section_models",
                (section, &self.session, &tools, listed, &self.uid),
            )
        })
        .await?;
        Python::attach(|py| {
            let app = py.import("mcp_sections")?;
            let selection = app.call_method1(
                "model_selection",
                (self.session.getattr(py, "sid")?, section),
            )?;
            let out = card.bind(py).copy()?;
            out.set_item(
                "tools",
                app.call_method1("restrict_tools", (tools, selection))?,
            )?;
            Ok(out.into_any().unbind())
        })
    }

    async fn run(&self, io: &Io, query: Query) -> PyResult<Value> {
        if let Query::Upload(row) = &query {
            let result = self.lookup(io, &query).await.and_then(|found| {
                Python::attach(|py| {
                    let files = py.import("mcp_files")?;
                    mcp_media_limit(
                        found.bind(py),
                        self.item.bind(py),
                        row.bind(py),
                        &files.getattr("UPLOAD")?,
                        &files.getattr("MEDIA_MAX")?,
                        &files.getattr("_blocked")?,
                    )?
                    .into_py_any(py)
                })
            });
            return Python::attach(|py| match result {
                Err(e)
                    if e.is_instance_of::<PyTimeoutError>(py)
                        || e.matches(py, &py.import("mcp_client")?.getattr("HTTPException")?)? =>
                {
                    Ok(py.None())
                }
                reply => reply,
            });
        }
        let catalog = matches!(query, Query::Catalog(_));
        let card =
            Python::attach(|py| mcp_source_card(self.item.bind(py), catalog).map(Bound::unbind))?;
        let result = match self.lookup(io, &query).await {
            Err(e) => Err(e),
            Ok(found) => {
                if let Query::Section(section) = &query {
                    self.section(io, &card, found, section).await
                } else {
                    Python::attach(|py| self.catalog(py, &card, found))
                }
            }
        };
        let err = match result {
            Ok(out) => return Ok(out),
            Err(err) => err,
        };
        Python::attach(|py| {
            let app = py.import("mcp_client")?;
            let http = err.matches(py, &app.getattr("HTTPException")?)?;
            let timeout = err.is_instance_of::<PyTimeoutError>(py);
            if !catalog {
                if http
                    || timeout
                    || err.is_instance_of::<PyValueError>(py)
                    || err.is_instance_of::<PyRecursionError>(py)
                {
                    let card = card.into_bound(py);
                    card.set_item("unavailable", true)?;
                    return Ok(card.into_any().unbind());
                }
                return Err(err);
            }
            let message = if http {
                err.value(py).getattr("detail")?.get_item("message")?
            } else if timeout {
                "MCP не ответил вовремя".into_bound_py_any(py)?
            } else if err.is_instance_of::<PyException>(py) {
                let sid = self.item.bind(py).get_item("id")?;
                app.getattr("log")?.call_method1(
                    "warning",
                    (
                        "mcp %d: каталог не прочитан (%s)",
                        sid,
                        err.get_type(py).name()?,
                    ),
                )?;
                app.getattr("CATALOG_FAILED")?
            } else {
                return Err(err);
            };
            Ok(mcp_empty_card(card.bind(py), &message)?.into_any().unbind())
        })
    }
}

fn probe(uid: Value, item: Value, query: Query) -> Task {
    Task::new(move |io| async move {
        let disabled = matches!(query, Query::Catalog(_))
            && !Python::attach(|py| item.bind(py).get_item("enabled")?.is_truthy())?;
        if disabled {
            return Python::attach(|py| {
                let card = mcp_source_card(item.bind(py), true)?;
                Ok(mcp_empty_card(&card, &py.None().into_bound(py))?
                    .into_any()
                    .unbind())
            });
        }
        let session = Python::attach(|py| {
            py.import("mcp_client")?
                .call_method("Session", (&item,), Some(&obj!(py,"uid"=>&uid)))
                .map(Bound::unbind)
        })?;
        let source = Source { uid, item, session };
        let reply = source.run(&io, query).await;
        close(&io, &source.session, reply).await
    })
}

fn survey(uid: Value, items: Value, query: Query) -> Task {
    Task::new(move |io| async move {
        let replies = io
            .wait(|py| {
                let mut requests = Vec::new();
                for item in items.bind(py).try_iter()? {
                    let query = match &query {
                        Query::Section(name) => Query::Section(name.clone()),
                        Query::Catalog(refresh) => Query::Catalog(*refresh),
                        Query::Upload(row) => Query::Upload(row.clone_ref(py)),
                    };
                    requests.push(probe(uid.clone_ref(py), item?.unbind(), query));
                }
                gather(py, requests)
            })
            .await?;
        Python::attach(|py| match query {
            Query::Section(_) => {
                let limit = py.import("mcp_sections")?.getattr("UPLOAD_MAX")?;
                Ok(mcp_section_catalog(replies.bind(py), &limit)?
                    .into_any()
                    .unbind())
            }
            Query::Catalog(_) => Ok(obj!(py,"items"=>replies).into_any().unbind()),
            Query::Upload(_) => {
                let limits = replies.extract::<Vec<Option<usize>>>(py)?;
                limits.into_iter().flatten().max().into_py_any(py)
            }
        })
    })
}

#[pyfunction]
fn mcp_catalog_cards(uid: Value, items: Value, refresh: bool) -> Task {
    survey(uid, items, Query::Catalog(refresh))
}

#[pyfunction]
fn mcp_catalog_sections(uid: Value, items: Value, section: String) -> Task {
    survey(uid, items, Query::Section(section))
}

#[pyfunction]
pub(crate) fn mcp_catalog_limit(uid: Value, row: Value, items: Value) -> Task {
    survey(uid, items, Query::Upload(row))
}

#[pyfunction]
fn mcp_section_catalogue(
    py: Python<'_>,
    uid: Value,
    section: String,
    internal: bool,
) -> PyResult<Task> {
    let app = py.import("mcp_sections")?;
    app.call_method1("section_tools", (&section,))?;
    let servers = app.getattr("mcp")?.call_method(
        "servers",
        (&uid,),
        Some(&obj!(py, "enabled_only"=>true)),
    )?;
    let rows = crate::mcp_catalog_state::mcp_catalog_sources(
        &servers,
        internal,
        &app.getattr("cleaner_route")?,
    )?;
    Ok(mcp_catalog_sections(uid, rows.into_any().unbind(), section))
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(mcp_section_catalogue, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_catalog_cards, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_catalog_sections, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_catalog_limit, m)?)
}
