//! Опрос MCP. Разделы и llm_ask используют одну декларацию служб и одну сессию.
use crate::async_task::{Io, Task, Value};
use crate::mcp_catalog_state::{McpModelSurvey, mcp_model_inventory, mcp_service_targets};
use crate::mcp_chat_service::{mcp_chat_catalog, mcp_chat_choices};
use crate::mcp_models::section_declarations;
use crate::mcp_protocol::mcp_publish_catalog;
use crate::mcp_session_state::mcp_cache_lookup;
use pyo3::IntoPyObjectExt;
use pyo3::exceptions::PyTimeoutError;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList};

pub(super) fn unavailable(py: Python<'_>, e: &PyErr) -> PyResult<bool> {
    Ok(e.is_instance_of::<PyTimeoutError>(py)
        || e.matches(py, &py.import("mcp_client")?.getattr("HTTPException")?)?)
}

#[pyfunction]
fn mcp_get_catalog(session: Value, timeout: Value, refresh: bool) -> Task {
    Task::new(move |io| async move {
        let (key, cached) = Python::attach(|py| {
            let app = py.import("mcp_sources")?;
            let key = app.call_method1("_key", (&session,))?;
            let ttl = if refresh {
                "REFRESH_MIN_SEC"
            } else {
                "CATALOG_TTL_SEC"
            };
            let item = mcp_cache_lookup(
                app.getattr("CACHE")?.cast()?,
                &key,
                &app.getattr("clock")?.getattr("NOW")?,
                app.getattr(ttl)?.extract()?,
            )?;
            Ok::<_, PyErr>((key.unbind(), item.map(Bound::unbind)))
        })?;
        if let Some(item) = cached {
            return Ok(item);
        }
        let response = io
            .wait(|py| {
                py.import("mcp_sources")?
                    .call_method1("_tools", (&session, timeout))
            })
            .await?;
        let (tools, deadline) = Python::attach(|py| response.extract::<(Value, Value)>(py))?;
        let advertised = Python::attach(|py| {
            let caps = session.bind(py).getattr("capabilities")?;
            Ok::<_, PyErr>(
                caps.call_method1("get", ("prompts",))?
                    .is_instance_of::<PyDict>(),
            )
        })?;
        let prompts = if advertised {
            let result = io
                .wait(|py| {
                    py.import("mcp_sources")?
                        .call_method1("_prompts", (&session, deadline))
                })
                .await;
            Python::attach(|py| match result {
                Err(e) if unavailable(py, &e)? => {
                    let sid = session.getattr(py, "sid")?;
                    py.import("mcp_sources")?
                        .getattr("log")?
                        .call_method1("info", ("mcp %d: подсказки не прочитаны", sid))?;
                    Ok(PyList::empty(py).into_any().unbind())
                }
                other => other,
            })?
        } else {
            Python::attach(|py| PyList::empty(py).into_any().unbind())
        };
        Python::attach(|py| {
            let app = py.import("mcp_sources")?;
            let settings = (
                app.getattr("Catalog")?,
                app.getattr("clock")?.getattr("NOW")?,
                app.getattr("CACHE_KEEP")?.extract()?,
            );
            let item = mcp_publish_catalog(
                app.getattr("CACHE")?.cast()?,
                key.bind(py),
                session.bind(py),
                tools.bind(py),
                prompts.bind(py),
                settings,
            )?;
            app.getattr("log")?.call_method1(
                "info",
                (
                    "mcp %d: каталог, инструментов %d",
                    session.getattr(py, "sid")?,
                    tools.bind(py).len()?,
                ),
            )?;
            Ok(item.unbind())
        })
    })
}

fn limits(app: &Bound<'_, PyModule>) -> PyResult<(usize, usize)> {
    Ok((
        app.getattr("MODEL_ID_MAX")?.extract()?,
        app.getattr("MODEL_CHOICES_MAX")?.extract()?,
    ))
}

#[pyfunction]
fn mcp_complete_models(
    section: String,
    session: Value,
    tools: Py<PyList>,
    listed: Value,
    uid: Value,
) -> Task {
    Task::new(move |io| async move {
        let targets = Python::attach(|py| {
            let app = py.import("mcp_sections")?;
            let allowed = app.getattr("access")?.getattr("tool_allowed")?;
            let targets = mcp_service_targets(
                &section,
                tools.bind(py),
                listed.bind(py),
                uid.bind(py),
                &session.bind(py).getattr("sid")?,
                &allowed,
            )?;
            Ok::<_, PyErr>(targets.map(|(a, b)| (a.unbind(), b.unbind())))
        })?;
        if let Some((models, describers)) = targets {
            let data = io
                .wait(|py| {
                    py.import("mcp_sections")?
                        .call_method1("service_declarations", (session,))
                })
                .await;
            Python::attach(|py| {
                let data = match data {
                    Err(e) if unavailable(py, &e)? => return Ok::<_, PyErr>(()),
                    other => other?,
                };
                let (limit, max) = limits(&py.import("mcp_sections")?)?;
                section_declarations(
                    &section,
                    models.bind(py),
                    describers.bind(py),
                    data.bind(py),
                    limit,
                    max,
                )
            })?;
        }
        Ok(Python::attach(|py| py.None()))
    })
}

async fn services(
    io: &Io,
    session: &Value,
    loader: Option<&Value>,
    survey: Option<&mut McpModelSurvey>,
) -> PyResult<Value> {
    let mut survey = survey;
    if let Some(state) = survey.as_deref_mut() {
        if !state.request_services() {
            return Python::attach(|py| state.declarations.as_ref().into_py_any(py));
        }
    }
    let reply = io
        .wait(|py| {
            if let Some(loader) = loader {
                loader.bind(py).call0()
            } else {
                py.import("mcp_sections")?
                    .call_method1("service_declarations", (session,))
            }
        })
        .await;
    Python::attach(|py| match reply {
        Ok(data) => {
            if let Some(state) = survey {
                state.declarations = Some(data.clone_ref(py));
            }
            Ok(data)
        }
        Err(e) if unavailable(py, &e)? => {
            if let Some(state) = survey {
                state.failed(e.value(py).as_any())?;
            }
            Ok(py.None())
        }
        Err(e) => Err(e),
    })
}

async fn models(
    io: &Io,
    session: &Value,
    uid: &Value,
    managing: bool,
    loader: Option<&Value>,
    survey: Option<&mut McpModelSurvey>,
) -> PyResult<Value> {
    let empty = || Python::attach(|py| (PyList::empty(py), py.None()).into_py_any(py));
    if !managing
        && Python::attach(|py| {
            py.import("cleaner_route")?
                .call_method0("forced")?
                .is_truthy()
        })?
    {
        return empty();
    }
    let reply = io
        .wait(|py| {
            py.import("mcp_sections")?
                .call_method1("_chat_offer", (session, uid, managing))
        })
        .await;
    let packet = match reply {
        Ok(v) if !Python::attach(|py| v.is_none(py)) => v,
        Ok(_) => return empty(),
        Err(e) if !managing && Python::attach(|py| unavailable(py, &e))? => return empty(),
        Err(e) => return Err(e),
    };
    let (selection, load, tool, windows) = Python::attach(|py| {
        let app = py.import("mcp_sections")?;
        let packet = packet.bind(py);
        let offer = packet.get_item(1)?;
        let tool = offer.get_item(0)?.cast_into::<PyDict>()?;
        let sid = session.bind(py).getattr("sid")?;
        let checks = (
            app.getattr("model_selection")?,
            app.getattr("access")?.getattr("tool_allowed")?,
        );
        let (selection, load) = mcp_chat_catalog(
            uid.bind(py),
            &sid,
            (tool.clone(), offer.get_item(1)?.extract()?),
            &packet.get_item(2)?,
            limits(&app)?,
            checks,
        )?;
        let windows = packet.get_item(0)?.getattr("chat_windows")?;
        Ok::<_, PyErr>((
            selection.into_py_any(py)?,
            load,
            tool.unbind(),
            windows.unbind(),
        ))
    })?;
    let data = if load {
        services(io, session, loader, survey).await?
    } else {
        Python::attach(|py| py.None())
    };
    Python::attach(|py| {
        let app = py.import("mcp_sections")?;
        let fields = app.getattr("SamplingParams")?.getattr("model_fields")?;
        let names = fields.cast::<PyDict>()?.keys().extract()?;
        let settings = (
            app.getattr("CHAT_PATHS")?.extract()?,
            names,
            app.getattr("CONTEXT_FIELDS")?.extract()?,
        );
        mcp_chat_choices(
            selection.bind(py).extract()?,
            tool.into_bound(py),
            managing,
            data.bind(py),
            windows.bind(py).cast()?,
            settings,
        )?
        .into_py_any(py)
    })
}

#[pyfunction]
fn mcp_list_chat_models(session: Value, uid: Value, managing: bool, loader: Option<Value>) -> Task {
    Task::new(move |io| async move {
        models(&io, &session, &uid, managing, loader.as_ref(), None).await
    })
}

struct Inventory {
    uid: Value,
    sid: Value,
    session: Value,
    state: McpModelSurvey,
}

impl Inventory {
    fn scan(
        &self,
        py: Python<'_>,
        names: &Value,
        listed: &Value,
        reply: Option<(Value, Value)>,
    ) -> PyResult<Option<Value>> {
        let app = py.import("mcp_sections")?;
        let owner = (self.uid.bind(py).clone(), self.sid.bind(py).clone());
        let checks = (
            app.getattr("supported")?,
            app.getattr("access")?.getattr("tool_allowed")?,
        );
        let pending = reply
            .map(|(record, data)| {
                Ok::<_, PyErr>((record.into_bound(py).extract()?, data.into_bound(py)))
            })
            .transpose()?;
        let result = mcp_model_inventory(
            names.bind(py),
            listed.bind(py),
            owner,
            self.state.sections.bind(py),
            limits(&app)?,
            checks,
            pending,
        )?;
        result.map(|state| state.into_py_any(py)).transpose()
    }

    async fn collect(&mut self, io: &Io) -> PyResult<Value> {
        let found = io
            .wait(|py| {
                let timeout = py.import("mcp_sections")?.getattr("DISCOVERY_TIMEOUT")?;
                py.import("mcp_sources")?.call_method(
                    "catalog",
                    (&self.session, timeout),
                    Some(&obj!(py,"refresh"=>true)),
                )
            })
            .await?;
        let (names, listed) = Python::attach(|py| {
            let names = py
                .import("mcp_sections")?
                .getattr("TOOLS")?
                .try_iter()?
                .into_any()
                .unbind();
            Ok::<_, PyErr>((names, found.getattr(py, "tools")?))
        })?;
        if let Some(pending) = Python::attach(|py| self.scan(py, &names, &listed, None))? {
            let data = services(io, &self.session, None, Some(&mut self.state)).await?;
            Python::attach(|py| self.scan(py, &names, &listed, Some((pending, data))))?;
        }
        let chat = models(
            io,
            &self.session,
            &self.uid,
            true,
            None,
            Some(&mut self.state),
        )
        .await?;
        Python::attach(|py| chat.bind(py).get_item(0).map(Bound::unbind))
    }
}

#[pyfunction]
fn mcp_survey_models(session: Value, uid: Value, sid: Value) -> Task {
    Task::new(move |io| async move {
        let state = Python::attach(McpModelSurvey::new);
        let mut inventory = Inventory {
            uid,
            sid,
            session,
            state,
        };
        let result = inventory.collect(&io).await;
        let chat = Python::attach(|py| match result {
            Err(e) if unavailable(py, &e)? => {
                inventory.state.failed(e.value(py).as_any())?;
                Ok(py.None())
            }
            other => other,
        });
        io.wait(|py| inventory.session.bind(py).call_method0("close"))
            .await?;
        let chat = chat?;
        Python::attach(|py| {
            let db = py.import("state")?.getattr("DB")?;
            let tools = py.import("mcp_sections")?.getattr("TOOLS")?;
            Ok(inventory
                .state
                .finish(&db, inventory.sid.bind(py), tools.cast()?, chat.bind(py))?
                .into_any()
                .unbind())
        })
    })
}

async fn declared(io: &Io, session: Value, name: &str) -> PyResult<Value> {
    io.wait(|py| session.bind(py).call_method0("initialize"))
        .await?;
    io.wait(|py| {
        let app = py.import("mcp_sections")?;
        let options = obj!(py, "timeout"=>app.getattr("DISCOVERY_TIMEOUT")?);
        app.call_method("call", (session, name, PyDict::new(py)), Some(&options))
    })
    .await
}

#[pyfunction]
fn mcp_declarations(session: Value) -> Task {
    Task::new(move |io| async move {
        let result = declared(&io, session, "services_list").await?;
        Python::attach(|py| result.call_method1(py, "get", ("structuredContent",)))
    })
}

#[pyfunction]
fn mcp_chat_lookup(session: Value, uid: Value, managing: bool) -> Task {
    Task::new(move |io| async move {
        let found = io
            .wait(|py| {
                let timeout = py.import("mcp_sections")?.getattr("DISCOVERY_TIMEOUT")?;
                py.import("mcp_sources")?
                    .call_method1("catalog", (&session, timeout))
            })
            .await?;
        let offer = Python::attach(|py| -> PyResult<_> {
            let app = py.import("mcp_sections")?;
            let checks = (
                app.getattr("access")?.getattr("tool_allowed")?,
                app.getattr("mcp")?.getattr("row")?,
                app.getattr("supported")?,
            );
            let offered = crate::mcp_chat_service::mcp_chat_offer(
                uid.bind(py),
                &session.bind(py).getattr("sid")?,
                &found.bind(py).getattr("tools")?,
                managing,
                checks,
            )?;
            Ok(offered.map(|(tool, load)| (tool.unbind(), load)))
        })?;
        let Some(offer) = offer else {
            return Ok(Python::attach(|py| py.None()));
        };
        let reply = declared(&io, session, "models_list").await?;
        Python::attach(|py| (found, offer, reply).into_py_any(py))
    })
}

fn settings_row<'py>(
    request: &Bound<'py, PyAny>,
    sid: &Bound<'py, PyAny>,
    shared: bool,
) -> PyResult<Bound<'py, PyAny>> {
    let py = request.py();
    crate::mcp_permissions::mcp_model_settings_row(
        request,
        sid,
        shared,
        &py.import("auth")?.getattr("require_admin")?,
        &py.import("mcp_client")?.getattr("row")?,
    )
}

#[pyfunction]
fn mcp_load_settings(
    request: &Bound<'_, PyAny>,
    sid: &Bound<'_, PyAny>,
    shared: bool,
) -> PyResult<Task> {
    let py = request.py();
    let item = settings_row(request, sid, shared)?;
    let uid = request.getattr("state")?.getattr("user")?.getattr("id")?;
    let opts = obj!(py,"uid"=>&uid,"disabled_ok"=>true);
    let session = py
        .import("mcp_client")?
        .call_method("Session", (item,), Some(&opts))?;
    Ok(mcp_survey_models(
        session.unbind(),
        uid.unbind(),
        sid.clone().unbind(),
    ))
}

#[pyfunction]
fn mcp_update_settings(
    request: &Bound<'_, PyAny>,
    sid: &Bound<'_, PyAny>,
    section: &str,
    models: &Bound<'_, PyAny>,
    shared: bool,
) -> PyResult<()> {
    let py = request.py();
    let app = py.import("mcp_sections")?;
    app.call_method1("section_tools", (section,))?;
    settings_row(request, sid, shared)?;
    let db = py.import("state")?.getattr("DB")?;
    let limit = app.getattr("MODEL_ID_MAX")?.extract()?;
    if !crate::mcp_catalog_state::mcp_choose_models(&db, sid, section, models, limit)? {
        return Err(PyErr::from_value(
            app.getattr("mcp")?
                .call_method1("refused", ("Неверный ID модели", "invalid", 422))?,
        ));
    }
    Ok(())
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(mcp_load_settings, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_update_settings, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_chat_lookup, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_declarations, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_get_catalog, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_complete_models, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_list_chat_models, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_survey_models, m)?)?;
    Ok(())
}
