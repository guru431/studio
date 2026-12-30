//! Параллельное чтение с мостов. Фоновые запросы не продлевают срок PIN.
//! При смене канала результат обновления не попадает в каталог нового моста.
use crate::{
    agent_feed::refresh_targets,
    async_task::{Io, Task, Value, gather},
    device_catalog::refresh_catalog,
    device_requests::{
        device_activity_finish, device_activity_read, device_activity_sources, device_catalog_view,
    },
    mirror_catalog::mirror_discovery_shared,
    mirror_tasks::mirror_inventory_error,
    mirror_transfer::mirror_probe,
    project_records::agent_inventory,
    sessions::activity_titles,
    sqlite::Obj,
};
use pyo3::exceptions::PyTimeoutError;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PyString, PyTuple};

async fn limited(
    io: &Io,
    gate: &Value,
    call: impl for<'py> FnOnce(Python<'py>) -> PyResult<Obj<'py>>,
) -> PyResult<Value> {
    io.wait(|py| gate.bind(py).call_method0("acquire")).await?;
    let reply = io.wait(call).await;
    Python::attach(|py| gate.bind(py).call_method0("release").map(drop))?;
    reply
}

#[pyfunction]
fn workspace_refresh_engine(request: Value, link: Value, engine: String) -> Task {
    Task::new(move |io| async move {
        let result = io
            .wait(|py| {
                py.import("claude_code")?.call_method(
                    "ask",
                    (request, link.getattr(py, "agent_id")?, "models"),
                    Some(&obj!(py,"engine"=>&engine,"quiet"=>true,"passive"=>true)),
                )
            })
            .await;
        Python::attach(|py| {
            let b = py.import("bridge")?;
            let saved = result.and_then(|data| {
                let link = link.bind(py);
                if b.getattr("LINKS")?
                    .call_method1("get", (link.getattr("agent_id")?,))?
                    .is(link)
                {
                    refresh_catalog(
                        link.getattr("hello")?.cast()?,
                        &engine,
                        data.bind(py).cast()?,
                        &b.getattr("parse_hello")?,
                    )?;
                }
                Ok(())
            });
            if let Err(e) = saved {
                if !e.is_instance(py, &b.getattr("ProtocolError")?)
                    && !e.is_instance(py, &py.import("fastapi")?.getattr("HTTPException")?)
                {
                    return Err(e);
                }
            }
            Ok(py.None())
        })
    })
}

#[pyfunction]
fn workspace_catalogue(request: Value, refresh: bool) -> Task {
    Task::new(move |io| async move {
        let release = io
            .wait(|py| {
                py.import("asyncio")?.call_method1(
                    "to_thread",
                    (
                        py.import("agent_release")?.getattr("release")?,
                        py.import("agents")?.getattr("AGENT_ZIP")?,
                    ),
                )
            })
            .await?;
        let apk = io
            .wait(|py| {
                py.import("asyncio")?.call_method1(
                    "to_thread",
                    (py.import("agent_release")?.getattr("android")?,),
                )
            })
            .await?;
        let (uid, rows, engines) = Python::attach(|py| -> PyResult<_> {
            py.import("project_access")?.call_method0("expire")?;
            let uid = request
                .bind(py)
                .getattr("state")?
                .getattr("user")?
                .getattr("id")?
                .extract()?;
            let rows = agent_inventory(&py.import("state")?.getattr("DB")?, uid, true)?
                .cast_into::<PyList>()?;
            let mut engines = vec![String::from("codex"), String::from("deepseek")];
            for v in py.import("bridge")?.getattr("ACP_CATALOGS")?.try_iter()? {
                engines.push(v?.extract()?);
            }
            Ok((uid, rows.unbind(), engines))
        })?;
        if refresh {
            io.wait(|py| {
                let mut all = vec!["claude".to_owned()];
                all.extend_from_slice(&engines);
                let links = py.import("bridge")?.getattr("LINKS")?;
                let targets = refresh_targets(rows.bind(py), links.cast()?, uid, all)?;
                let read = py.import("agents")?.getattr("_refresh_catalog")?;
                let calls = targets
                    .iter()
                    .map(|t| read.call1((&request, t.get_item(0)?, t.get_item(1)?)))
                    .collect::<PyResult<Vec<_>>>()?;
                py.import("asyncio")?
                    .call_method1("gather", PyTuple::new(py, calls)?)
            })
            .await?;
        }
        Python::attach(|py| {
            if refresh {
                let digest = request.bind(py).getattr("state")?.getattr("digest")?;
                if !py
                    .import("claude_code")?
                    .call_method1("_session_open", (digest,))?
                    .is_truthy()?
                {
                    let detail = obj!(py,"code"=>"closed","message"=>"Сеанс Студии закрыт");
                    return Err(PyErr::from_value(
                        py.import("agents")?
                            .call_method1("HTTPException", (409, detail))?,
                    ));
                }
            }
            let b = py.import("bridge")?;
            let limits = (
                b.getattr("LEGACY_LIMITS")?.cast_into()?,
                b.getattr("LIMITS_MAX")?.cast_into()?,
            );
            Ok(device_catalog_view(
                rows.bind(py),
                uid,
                b.getattr("LINKS")?.cast()?,
                py.import("studio_cli")?.as_any(),
                (release.into_bound(py), apk.into_bound(py)),
                limits,
                engines,
            )?
            .into_any()
            .unbind())
        })
    })
}

fn titles(
    request: Value,
    aid: i64,
    project: String,
    items: Py<PyDict>,
    gate: Value,
    passive: bool,
) -> Task {
    Task::new(move |io| async move {
        let found = limited(&io, &gate, |py| {
            py.import("code_activity")?.call_method(
                "ask",
                (request, aid, "chats"),
                Some(&obj!(py,"project"=>&project,"quiet"=>true,"passive"=>passive)),
            )
        })
        .await;
        Python::attach(|py| {
            let app = py.import("code_activity")?;
            let result = found.and_then(|data| {
                activity_titles(
                    items.bind(py),
                    &project,
                    &data
                        .bind(py)
                        .call_method1("get", ("items", PyList::empty(py)))?,
                    &app.getattr("ACCESS")?,
                )
            });
            if let Err(e) = result {
                if !e.is_instance(py, &app.getattr("HTTPException")?) {
                    return Err(e);
                }
                let detail = e.value(py).getattr("detail")?;
                if let Ok(detail) = detail.cast::<PyDict>() {
                    if let Some(code) = detail.get_item("code")? {
                        if code.eq("closed")? || code.eq("offline")? {
                            return Err(e);
                        }
                    }
                }
            }
            Ok(py.None())
        })
    })
}

#[pyfunction]
fn workspace_activity(request: Value, aid: i64, data: Value, passive: bool) -> Task {
    Task::new(move |io| async move {
        let (uid, shared, items, work) = Python::attach(|py| -> PyResult<_> {
            let a = py.import("code_activity")?;
            let uid = request
                .bind(py)
                .getattr("state")?
                .getattr("user")?
                .getattr("id")?
                .extract()?;
            let (shared, items, projects) = device_activity_read(
                &a.getattr("state")?.getattr("DB")?,
                uid,
                aid,
                data.bind(py),
                &a.getattr("bridge")?,
                &a.getattr("project_access")?,
                &a.getattr("studio_cli")?.getattr("available")?,
            )?;
            let gate = py.import("asyncio")?.call_method1("Semaphore", (4,))?;
            let mut work = Vec::new();
            for entry in projects.iter() {
                work.push(titles(
                    request.clone_ref(py),
                    aid,
                    entry.extract()?,
                    items.clone().unbind(),
                    gate.clone().unbind(),
                    passive,
                ));
            }
            Ok((uid, shared, items.unbind(), work))
        })?;
        let result = io
            .wait(|py| {
                py.import("code_activity")?
                    .call_method1("_timed", (2, gather(py, work)?))
            })
            .await;
        Python::attach(|py| {
            if let Err(e) = result {
                if !e.is_instance_of::<PyTimeoutError>(py) {
                    return Err(e);
                }
            }
            Ok(device_activity_finish(
                items.bind(py),
                uid,
                aid,
                shared,
                py.import("project_access")?.as_any(),
            )?
            .into_any()
            .unbind())
        })
    })
}

fn summary(request: Value, agent: Value, aid: i64) -> Task {
    Task::new(move |io| async move {
        let data = io
            .wait(|py| {
                let a = py.import("code_activity")?;
                let ask = py.import("functools")?.call_method(
                    "partial",
                    (a.getattr("ask")?, &request, aid, "activity"),
                    Some(&obj!(py,"quiet"=>true,"passive"=>true)),
                )?;
                a.call_method1("open_without_pin", (&request, agent, ask))
            })
            .await?;
        io.wait(|py| {
            py.import("code_activity")?.call_method(
                "session_activity",
                (request, aid, data),
                Some(&obj!(py,"passive"=>true)),
            )
        })
        .await
    })
}

fn activity(request: Value, agent: Value, aid: i64) -> Task {
    Task::new(move |io| async move {
        let result = io
            .wait(|py| {
                let a = py.import("code_activity")?;
                let task = py
                    .import("studio_native")?
                    .call_method1("execute", (summary(request, agent, aid),))?;
                a.call_method1("_timed", (a.getattr("SUMMARY_TIMEOUT")?, task))
            })
            .await;
        Python::attach(|py| {
            let items = match result {
                Ok(value) => value,
                Err(e)
                    if e.is_instance_of::<PyTimeoutError>(py)
                        || e.is_instance(
                            py,
                            &py.import("code_activity")?.getattr("HTTPException")?,
                        ) =>
                {
                    PyList::empty(py).into_any().unbind()
                }
                Err(e) => return Err(e),
            };
            Ok(obj!(py,"aid"=>aid,"items"=>items).into_any().unbind())
        })
    })
}

#[pyfunction]
fn workspace_all_activity(request: Value, uid: i64) -> Task {
    Task::new(move |io| async move {
        let results = io
            .wait(|py| {
                let rows = device_activity_sources(
                    &py.import("state")?.getattr("DB")?,
                    uid,
                    py.import("bridge")?.getattr("LINKS")?.cast()?,
                    &py.import("project_access")?.getattr("expire")?,
                )?;
                let mut work = Vec::new();
                for row in rows.iter() {
                    let id = row.get_item("id")?.extract()?;
                    work.push(activity(request.clone_ref(py), row.unbind(), id));
                }
                gather(py, work)
            })
            .await?;
        Python::attach(|py| Ok(obj!(py,"items"=>results).into_any().unbind()))
    })
}

struct Discovery {
    request: Value,
    groups: Value,
    own: Value,
    shared: Value,
    name: Value,
    repos: Value,
    limit: Value,
}

impl Discovery {
    fn report(
        &self,
        py: Python<'_>,
        agent: &Value,
        status: &Obj<'_>,
        data: &Obj<'_>,
    ) -> PyResult<Value> {
        Ok(mirror_probe(
            agent.bind(py),
            status,
            data,
            self.groups.bind(py).extract()?,
            self.shared.bind(py),
            self.own.bind(py),
            &py.import("mirror_groups")?.getattr("name_key")?,
        )?
        .into_any()
        .unbind())
    }

    fn inspect(self: std::sync::Arc<Self>, agent: Value) -> Task {
        Task::new(move |io| async move {
            let (target, problem) = Python::attach(|py| -> PyResult<_> {
                let target = agent.bind(py).get_item("id")?.extract::<i64>()?;
                let m = py.import("project_mirrors")?;
                let issue = if !m.getattr("bridge")?.getattr("LINKS")?.contains(target)? {
                    Some("offline")
                } else if !m.call_method1("_can_discover", (target,))?.is_truthy()? {
                    Some("unsupported")
                } else {
                    None
                };
                Ok((target, issue))
            })?;
            if let Some(reason) = problem {
                return Python::attach(|py| {
                    self.report(
                        py,
                        &agent,
                        PyString::new(py, reason).as_any(),
                        py.None().bind(py),
                    )
                });
            }
            let result=limited(&io,&self.limit,|py|{
                let m=py.import("project_mirrors")?;
                let options=obj!(py,"name"=>&self.name,"repositories"=>&self.repos,"passive"=>true,"timeout"=>25);
                let ask=py.import("functools")?.call_method("partial",(m.getattr("_ask")?,&self.request,target,"mirror_candidates"),Some(&options))?;
                m.getattr("code")?.call_method1("open_without_pin",(&self.request,&agent,ask))
            }).await;
            Python::attach(|py| match result {
                Ok(data) => self.report(py, &agent, py.None().bind(py), data.bind(py)),
                Err(e) if e.is_instance(py, &py.import("fastapi")?.getattr("HTTPException")?) => {
                    self.report(
                        py,
                        &agent,
                        &e.value(py).getattr("detail")?,
                        py.None().bind(py),
                    )
                }
                Err(e) => Err(e),
            })
        })
    }
}

#[pyfunction]
fn mirror_discover_devices(request: Value, aid: i64, pid: Value, destination: Value) -> Task {
    Task::new(move |io| async move {
        let choices = Python::attach(|py| {
            let m = py.import("project_mirrors")?;
            let callbacks = (
                m.getattr("_owner")?,
                m.getattr("project_access")?.getattr("owner")?,
                m.getattr("_can_discover")?,
            );
            m.getattr("_checks")?
                .call_method1(
                    "discover",
                    (
                        py.import("state")?.getattr("DB")?,
                        &request,
                        (aid, &pid, destination),
                        m.getattr("bridge")?.getattr("LINKS")?,
                        callbacks,
                    ),
                )?
                .extract::<Option<(Py<PyList>, Value, Value)>>()
        })?;
        let available = choices.is_some();
        let Some((agents, own, groups)) =
            choices.filter(|(agents, _, _)| Python::attach(|py| !agents.bind(py).is_empty()))
        else {
            return Python::attach(|py| {
                Ok(obj!(py,"available"=>available,"devices"=>PyList::empty(py))
                    .into_any()
                    .unbind())
            });
        };
        let uid = Python::attach(|py| {
            request
                .bind(py)
                .getattr("state")?
                .getattr("user")?
                .getattr("id")?
                .extract()
        })?;
        let source = io
            .wait(|py| {
                py.import("project_mirrors")?.call_method(
                    "_ask",
                    (&request, aid, "mirror_identity"),
                    Some(&obj!(py,"project"=>&pid,"passive"=>true,"timeout"=>5)),
                )
            })
            .await?;
        let devices = io
            .wait(|py| {
                let m = py.import("project_mirrors")?;
                let (name, repos) = m
                    .getattr("_checks")?
                    .call_method1("source", (source,))?
                    .extract()?;
                let shared = mirror_discovery_shared(&py.import("state")?.getattr("DB")?, uid)?
                    .into_any()
                    .unbind();
                let limit = py
                    .import("asyncio")?
                    .call_method1("Semaphore", (4,))?
                    .unbind();
                let group = std::sync::Arc::new(Discovery {
                    request: request.clone_ref(py),
                    groups,
                    own,
                    shared,
                    name,
                    repos,
                    limit,
                });
                let jobs = agents
                    .bind(py)
                    .try_iter()?
                    .map(|agent| Ok(group.clone().inspect(agent?.unbind())))
                    .collect::<PyResult<Vec<_>>>()?;
                gather(py, jobs)
            })
            .await?;
        Python::attach(|py| {
            py.import("project_mirrors")?
                .call_method1("_owner", (request, aid, pid))?;
            Ok(obj!(py,"available"=>true,"devices"=>devices)
                .into_any()
                .unbind())
        })
    })
}

fn inventory(request: Value, agent: Value, gate: Value) -> Task {
    Task::new(move |io| async move {
        let result = limited(&io, &gate, |py| {
            py.import("project_mirrors")?
                .call_method1("_catalog", (request, &agent))
        })
        .await;
        Python::attach(|py| {
            let value = match result {
                Ok(v) => v,
                Err(e) if e.is_instance(py, &py.import("fastapi")?.getattr("HTTPException")?) => {
                    let code = e
                        .value(py)
                        .getattr("detail")?
                        .call_method1("get", ("code",))?;
                    PyString::new(py, mirror_inventory_error(&code))
                        .into_any()
                        .unbind()
                }
                Err(e) => return Err(e),
            };
            Ok((agent.bind(py).get_item("id")?, value)
                .into_pyobject(py)?
                .into_any()
                .unbind())
        })
    })
}

#[pyfunction]
fn mirror_inventory(request: Value, agents: Value) -> Task {
    Task::new(move |io| async move {
        let records = io
            .wait(|py| {
                let gate = py.import("asyncio")?.call_method1("Semaphore", (4,))?;
                let mut work = Vec::new();
                for agent in agents.bind(py).try_iter()? {
                    work.push(inventory(
                        request.clone_ref(py),
                        agent?.unbind(),
                        gate.clone().unbind(),
                    ));
                }
                gather(py, work)
            })
            .await?;
        Python::attach(|py| {
            let rows = PyDict::new(py);
            for item in records.bind(py).try_iter()? {
                let item = item?;
                rows.set_item(item.get_item(0)?, item.get_item(1)?)?;
            }
            Ok(rows.into_any().unbind())
        })
    })
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(workspace_refresh_engine, m)?)?;
    m.add_function(wrap_pyfunction!(workspace_catalogue, m)?)?;
    m.add_function(wrap_pyfunction!(workspace_activity, m)?)?;
    m.add_function(wrap_pyfunction!(workspace_all_activity, m)?)?;
    m.add_function(wrap_pyfunction!(mirror_discover_devices, m)?)?;
    m.add_function(wrap_pyfunction!(mirror_inventory, m)?)?;
    Ok(())
}
