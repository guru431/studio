//! Управление группой зеркал. После запросов к компьютерам используем
//! свежую запись владельца и актуальный список копий.
use crate::{
    async_task::{Io, Task, Value, gather},
    mirror_changes::mirror_peers,
    mirror_sync::{mirror_discovery_query, mirror_preview_destinations},
    mirror_tasks::{mirror_checkpoint, mirror_copy_status},
    mirror_validation::{mirror_diff_result, mirror_diff_text, mirror_new_destination},
    mirror_view::copy_repositories,
    sqlite::Obj,
};
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList};

fn app(py: Python<'_>) -> PyResult<Bound<'_, PyModule>> {
    py.import("project_mirrors")
}
fn checks(py: Python<'_>) -> PyResult<Obj<'_>> {
    app(py)?.getattr("_checks")
}
fn db(py: Python<'_>) -> PyResult<Obj<'_>> {
    py.import("state")?.getattr("DB")
}
fn http(py: Python<'_>, error: &PyErr) -> PyResult<bool> {
    Ok(error.is_instance(py, &app(py)?.getattr("HTTPException")?))
}

async fn fill(io: &Io, request: &Value, row: &Value, background: Option<bool>) -> PyResult<Value> {
    let (aid, op, options) = Python::attach(|py| -> PyResult<_> {
        let m = app(py)?;
        let aid = row.bind(py).get_item("agent")?;
        let (op, options) = mirror_discovery_query(
            row.bind(py),
            m.call_method1("_can_discover", (&aid,))?.is_truthy()?,
            &m.getattr("_where")?,
        )?;
        options.set_item("timeout", 25)?;
        match background {
            Some(bg) => options.set_item("background", bg)?,
            None => options.set_item("passive", true)?,
        }
        Ok((aid.unbind(), op, options.unbind()))
    })?;
    let data = io
        .wait(|py| app(py)?.call_method("_ask", (request, aid, op), Some(options.bind(py))))
        .await?;
    Python::attach(|py| {
        Ok(checks(py)?
            .call_method1(
                "resolve",
                (
                    db(py)?,
                    row,
                    op,
                    data,
                    py.import("mirror_groups")?.getattr("place")?,
                ),
            )?
            .unbind())
    })
}

#[pyfunction]
fn mirror_resolve_address(request: Value, mut other: Value, background: bool) -> Task {
    Task::new(move |io| async move {
        let missing = Python::attach(|py| {
            checks(py)?
                .call_method1(
                    "needs_address",
                    (
                        &other,
                        py.import("bridge")?.getattr("LINKS")?,
                        app(py)?.getattr("_groups")?,
                    ),
                )?
                .is_truthy()
        })?;
        if missing {
            let id = fill(&io, &request, &other, Some(background)).await?;
            other = Python::attach(|py| {
                let m = app(py)?;
                if !id.is_none(py) {
                    let copy = m.call_method1("_copy", (id,))?;
                    if !copy.is_none() {
                        return Ok(copy.unbind());
                    }
                }
                Err(PyErr::from_value(m.call_method0("_gone")?))
            })?;
        }
        Python::attach(|py| {
            let place = app(py)?.call_method1("_where", (&other,))?;
            Ok((other, place).into_pyobject(py)?.into_any().unbind())
        })
    })
}

#[pyfunction]
fn mirror_locate_copies(request: Value, aid: Value, pid: Value) -> Task {
    Task::new(move |io| async move {
        let rows: Vec<Value> = Python::attach(|py| {
            let m = app(py)?;
            m.call_method1("_owner", (&request, &aid, &pid))?;
            if !py.import("bridge")?.getattr("LINKS")?.contains(&aid)? {
                return Ok(Vec::new());
            }
            let flags = obj!(py,"names"=>m.call_method1("_groups",(&aid,))?,"projects"=>m.call_method1("_can_discover",(&aid,))?);
            py.import("mirror_groups")?
                .call_method("unlocated", (&aid,), Some(&flags))?
                .try_iter()?
                .map(|r| r.map(Bound::unbind))
                .collect::<PyResult<_>>()
        })?;
        for row in rows {
            if let Err(e) = fill(&io, &request, &row, None).await {
                Python::attach(|py| {
                    if !http(py, &e)? {
                        return Err(e);
                    }
                    let code = e
                        .value(py)
                        .getattr("detail")?
                        .call_method1("get", ("code",))?;
                    app(py)?.getattr("log")?.call_method1(
                        "info",
                        (
                            "зеркало: копия %d без адреса: %s",
                            row.bind(py).get_item("id")?,
                            code,
                        ),
                    )?;
                    Ok(())
                })?;
            }
        }
        let inventories = io
            .wait(|py| {
                let m = app(py)?;
                let items = m
                    .call_method1("_listing", (&aid, &pid))?
                    .get_item("items")?;
                let agents = mirror_preview_destinations(items.cast()?, &m.getattr("_agent")?)?;
                m.call_method1("_inventories", (&request, agents))
            })
            .await?;
        Python::attach(|py| {
            let m = app(py)?;
            m.call_method1("_owner", (request, &aid, &pid))?;
            let listing = m.call_method1("_listing", (aid, pid))?;
            mirror_copy_status(
                listing.get_item("items")?.cast()?,
                inventories.bind(py),
                &m.getattr("_copy")?,
                &m.getattr("_status")?,
            )?;
            Ok(listing.unbind())
        })
    })
}

// Старый мост не понимает metadata_only. Не посылаем ему даже false.
async fn destination(
    io: &Io,
    request: &Value,
    aid: &Value,
    location: &Value,
    change: bool,
) -> PyResult<(Value, bool)> {
    let metadata =
        Python::attach(|py| app(py)?.call_method1("_can_discover", (aid,))?.is_truthy())?;
    let data = io
        .wait(|py| {
            let row = location.bind(py);
            let fields = if change {
                obj!(py,"root"=>row.get_item("root")?,"name"=>row.get_item("name")?,"timeout"=>25)
            } else {
                obj!(py,"root"=>row.getattr("root")?,"name"=>row.getattr("name")?)
            };
            if metadata {
                fields.set_item("metadata_only", true)?;
            }
            app(py)?.call_method(
                "_listed",
                (request, aid, "mirror_destination"),
                Some(&fields),
            )
        })
        .await?;
    Ok((data, metadata))
}

#[pyfunction]
fn mirror_create_copy(request: Value, aid: Value, pid: Value) -> Task {
    Task::new(move |io| async move {
        let body = io
            .wait(|py| {
                let m = app(py)?;
                m.call_method1("_owner", (&request, &aid, &pid))?;
                m.call_method1("_body", (&request, m.getattr("Destination")?))
            })
            .await?;
        let (target, identity) = Python::attach(|py| -> PyResult<_> {
            let m = app(py)?;
            let code = m.getattr("code")?;
            mirror_new_destination(aid.bind(py), body.bind(py), &code.getattr("_refuse")?)?;
            let current = py
                .import("mirror_groups")?
                .call_method1("find", (&aid, &pid))?;
            let missing = current.is_none() || current.get_item("root")?.is_none();
            if missing {
                code.call_method1("require_capability", (&aid, m.getattr("GROUPS_CAP")?))?;
            }
            Ok((body.getattr(py, "destination")?, missing))
        })?;
        let reply = io
            .wait(|py| {
                let (op, fields) = if identity {
                    ("mirror_identity", obj!(py,"project"=>&pid,"timeout"=>25))
                } else {
                    (
                        "mirror_read",
                        obj!(py,"project"=>&pid,"reads"=>PyList::empty(py)),
                    )
                };
                app(py)?.call_method("_ask", (&request, &aid, op), Some(&fields))
            })
            .await?;
        let found = Python::attach(|py| {
            if identity {
                checks(py)?
                    .call_method1("identity", (reply,))
                    .map(Bound::unbind)
            } else {
                Ok(py.None())
            }
        })?;
        let location = destination(&io, &request, &target, &body, false).await?;
        Python::attach(|py| {
            Ok(checks(py)?
                .call_method1(
                    "add_copy",
                    (db(py)?, request, (aid, pid), found, body, location),
                )?
                .unbind())
        })
    })
}

#[pyfunction]
fn mirror_set_folder(request: Value, cid: Value) -> Task {
    Task::new(move |io| async move {
        let body = io
            .wait(|py| app(py)?.call_method1("_body", (&request, app(py)?.getattr("CopyFolder")?)))
            .await?;
        let (row, aid) = Python::attach(|py| -> PyResult<_> {
            let m = app(py)?;
            let row = m.call_method1("_own_copy", (&request, cid))?;
            let aid = row.get_item("agent")?;
            m.getattr("code")?
                .call_method1("require_capability", (&aid, m.getattr("GROUPS_CAP")?))?;
            checks(py)?.call_method1(
                "available",
                (&row, m.getattr("TRANSFERS")?, m.getattr("RESULTS")?),
            )?;
            Ok((row.unbind(), aid.unbind()))
        })?;
        let reply = io
            .wait(|py| {
                app(py)?.call_method(
                    "_ask",
                    (&request, &aid, "mirror_identity"),
                    Some(&obj!(py,"project"=>body.getattr(py,"project")?,"timeout"=>10)),
                )
            })
            .await?;
        let found = Python::attach(|py| {
            checks(py)?
                .call_method1("identity", (reply,))
                .map(Bound::unbind)
        })?;
        let location = destination(&io, &request, &aid, &found, true).await?;
        Python::attach(|py| {
            Ok(checks(py)?
                .call_method1(
                    "change_folder",
                    (
                        db(py)?,
                        request,
                        row,
                        body.getattr(py, "project")?,
                        found,
                        location,
                    ),
                )?
                .unbind())
        })
    })
}

#[pyfunction]
fn mirror_compare_copies(request: Value, aid: Value, pid: Value, cid: Value) -> Task {
    Task::new(move |io| async move {
        let (mine, other): (Value, Value) = Python::attach(|py| {
            app(py)?
                .call_method1("_pair", (&request, &aid, &pid, cid))?
                .extract()
        })?;
        let comparison = io
            .wait(|py| app(py)?.call_method1("_compare", (&request, &mine, other)))
            .await?;
        let seal = Python::attach(|py| -> PyResult<_> {
            let groups = py.import("mirror_groups")?;
            let c = comparison.bind(py);
            let id = mine.bind(py).get_item("id")?.extract()?;
            match mirror_checkpoint(id, c, &groups.getattr("pair")?)? {
                Some("seal") => {
                    return Ok(Some(
                        app(py)?
                            .call_method1("_copy", (c.getattr("copy")?,))?
                            .unbind(),
                    ));
                }
                Some("revisions") => {
                    groups.call_method1(
                        "save_file_revisions",
                        (c.getattr("copy")?, c.getattr("revisions")?),
                    )?;
                }
                _ => {}
            }
            Ok(None)
        })?;
        if let Some(addressed) = seal {
            let state = io
                .wait(|py| {
                    let c = comparison.bind(py);
                    py.import("asyncio")?.call_method1(
                        "to_thread",
                        (
                            app(py)?.getattr("_next_baseline")?,
                            c.getattr("entries")?,
                            c.getattr("current")?,
                            py.None(),
                            PyDict::new(py),
                            PyList::empty(py),
                        ),
                    )
                })
                .await?;
            io.wait(|py|{
                let m=app(py)?;
                m.call_method1("_owner",(request,aid,pid))?;
                let c=comparison.bind(py);
                let options=obj!(py,"first"=>true,"revisions"=>c.getattr("revisions")?,"addresses"=>(&mine,addressed));
                m.call_method("_record",(mine.bind(py).get_item("id")?,c.getattr("copy")?,c.getattr("raw")?,state,py.None()),Some(&options))
            }).await?;
        }
        Python::attach(|py| comparison.getattr(py, "result"))
    })
}

fn read_text(request: Value, aid: Value, op: &'static str, fields: Py<PyDict>) -> Task {
    Task::new(move |io| async move {
        let result = io
            .wait(|py| app(py)?.call_method("_ask", (request, aid, op), Some(fields.bind(py))))
            .await;
        Python::attach(|py| match result {
            Ok(data) => mirror_diff_text(
                data.bind(py),
                &app(py)?.getattr("code")?.getattr("_refuse")?,
            )
            .map(Bound::unbind),
            Err(e) => {
                // Исчезнувший компьютер нельзя выдавать за удалённый файл.
                if http(py, &e)?
                    && e.value(py).getattr("status_code")?.eq(404)?
                    && !e
                        .value(py)
                        .getattr("detail")?
                        .call_method1("get", ("computer",))?
                        .is_truthy()?
                {
                    return Ok(py.None());
                }
                Err(e)
            }
        })
    })
}

#[pyfunction]
fn mirror_file_diff(request: Value, aid: Value, pid: Value, cid: Value) -> Task {
    Task::new(move |io| async move {
        let other = Python::attach(|py| {
            app(py)?
                .call_method1("_pair", (&request, &aid, &pid, cid))?
                .get_item(1)
                .map(Bound::unbind)
        })?;
        let body = io
            .wait(|py| app(py)?.call_method1("_body", (&request, app(py)?.getattr("FileDiff")?)))
            .await?;
        let path = Python::attach(|py| {
            app(py)?
                .getattr("code")?
                .call_method1("check_path", (body.getattr(py, "path")?,))
                .map(Bound::unbind)
        })?;
        let address = io
            .wait(|py| app(py)?.call_method1("_address", (&request, other)))
            .await?;
        let pair = io
            .wait(|py| {
                let row = address.bind(py).get_item(0)?;
                let name = address.bind(py).get_item(1)?.get_item("name")?;
                let before = obj!(py,"path"=>&path,"root"=>row.get_item("root")?,"name"=>name);
                let after = obj!(py,"path"=>path,"project"=>pid);
                gather(
                    py,
                    vec![
                        read_text(
                            request.clone_ref(py),
                            row.get_item("agent")?.unbind(),
                            "mirror_text",
                            before.unbind(),
                        ),
                        read_text(request, aid, "read", after.unbind()),
                    ],
                )
            })
            .await?;
        Python::attach(|py| {
            let pair = pair.bind(py);
            let refuse = app(py)?.getattr("code")?.getattr("_refuse")?;
            Ok(
                mirror_diff_result(&pair.get_item(0)?, &pair.get_item(1)?, &refuse)?
                    .into_any()
                    .unbind(),
            )
        })
    })
}

async fn repositories(io: &Io, request: &Value, row: &Value) -> PyResult<Option<Value>> {
    let peers = Python::attach(|py| -> PyResult<_> {
        let row = row.bind(py);
        let all = py
            .import("mirror_groups")?
            .call_method1("members", (row.get_item("grp")?,))?;
        let peers = mirror_peers(&all, row.get_item("agent")?.extract()?)?;
        Ok(peers.iter().map(Bound::unbind).collect::<Vec<_>>())
    })?;
    for peer in peers {
        let aid = Python::attach(|py| -> PyResult<_> {
            let aid = peer.bind(py).get_item("agent")?;
            Ok(app(py)?
                .call_method1("_can_discover", (&aid,))?
                .is_truthy()?
                .then(|| aid.unbind()))
        })?;
        let Some(aid) = aid else { continue };
        let answer=io.wait(|py|{
            let m=app(py)?;
            let options=obj!(py,"project"=>peer.bind(py).get_item("project")?,"passive"=>true,"timeout"=>5);
            let invoke=py.import("functools")?.call_method("partial",(m.getattr("_ask")?,request,&aid,"mirror_identity"),Some(&options))?;
            m.getattr("code")?.call_method1("open_without_pin",(request,m.call_method1("_agent",(aid,))?,invoke))
        }).await;
        let found = Python::attach(|py| match answer {
            Err(e) if http(py, &e)? => Ok(None),
            Err(e) => Err(e),
            Ok(result) => {
                let repos = result.bind(py).call_method1("get", ("repositories",))?;
                Ok((repos.is_truthy()? && copy_repositories(&repos)).then(|| repos.unbind()))
            }
        })?;
        if found.is_some() {
            return Ok(found);
        }
    }
    Ok(None)
}

#[pyfunction]
fn mirror_folder_choices(request: Value, cid: Value) -> Task {
    Task::new(move |io| async move {
        let (row, aid) = Python::attach(|py| -> PyResult<_> {
            let m = app(py)?;
            let row = m.call_method1("_own_copy", (&request, &cid))?;
            let aid = row.get_item("agent")?;
            m.getattr("code")?
                .call_method1("require_capability", (&aid, m.getattr("GROUPS_CAP")?))?;
            Ok((row.unbind(), aid.unbind()))
        })?;
        let catalog = io
            .wait(|py| {
                app(py)?.call_method1(
                    "_catalog",
                    (&request, app(py)?.call_method1("_agent", (&aid,))?),
                )
            })
            .await?;
        let (place, items, discover) = Python::attach(|py| -> PyResult<_> {
            let m = app(py)?;
            let place = m.call_method1("_place_of", (&row,))?;
            let items =
                m.call_method1("_choices", (&row, &place, catalog.bind(py).get_item(0)?))?;
            let discover =
                m.call_method1("_can_discover", (&aid,))?.is_truthy()? && items.is_truthy()?;
            Ok((place.unbind(), items.unbind(), discover))
        })?;
        if discover {
            if let Some(repos) = repositories(&io, &request, &row).await? {
                let reply=io.wait(|py|{
                    let name=place.bind(py).get_item("name")?;
                    let options=obj!(py,"name"=>if name.is_truthy()?{name.unbind()}else{"project".into_pyobject(py)?.into_any().unbind()},"repositories"=>repos,"passive"=>true,"timeout"=>25);
                    app(py)?.call_method("_ask",(&request,aid,"mirror_candidates"),Some(&options))
                }).await;
                Python::attach(|py| -> PyResult<()> {
                    match reply {
                        Ok(data) => {
                            checks(py)?.call_method1("match_folders", (&items, data, py.None()))?
                        }
                        Err(e) if http(py, &e)? => checks(py)?
                            .call_method1("match_folders", (&items, py.None(), e.value(py)))?,
                        Err(e) => return Err(e),
                    };
                    Ok(())
                })?;
            }
        }
        Python::attach(|py| {
            let m = app(py)?;
            let verify = (
                m.getattr("_own_copy")?,
                m.getattr("code")?.getattr("_session_open")?,
                m.getattr("_check_address")?,
            );
            Ok(checks(py)?
                .call_method1(
                    "folder_results",
                    (
                        request,
                        cid,
                        row,
                        items,
                        catalog.bind(py).get_item(1)?,
                        verify,
                    ),
                )?
                .unbind())
        })
    })
}

#[pyfunction]
fn mirror_start_transfer(request: Value, aid: Value, pid: Value, cid: Value) -> Task {
    Task::new(move |io| async move {
        let selected = io
            .wait(|py| {
                let m = app(py)?;
                m.call_method1("_pair", (&request, &aid, &pid, &cid))?;
                let limit = 4096 + 8 * m.getattr("MAX_ENTRIES")?.extract::<usize>()?;
                m.call_method1("_body", (&request, m.getattr("Sync")?, limit))
            })
            .await?;
        // Доступ проверяется повторно после чтения тела. Между проверкой
        // занятости компьютера и записью задачи нет точек ожидания.
        Python::attach(|py| {
            let m = app(py)?;
            let (mine, other): (Obj<'_>, Obj<'_>) = m
                .call_method1("_pair", (&request, aid, pid, cid))?
                .extract()?;
            let transfers = m.getattr("TRANSFERS")?;
            let limits = (m.getattr("TRANSFERS_MAX")?, m.getattr("RESULTS_MAX")?);
            let progress = checks(py)?.call_method1(
                "manual",
                (&mine, &other, (&transfers, m.getattr("RESULTS")?), limits),
            )?;
            let id = other.get_item("agent")?;
            let sync = m.call_method1("_sync", (request, mine, other, selected, &progress))?;
            transfers.set_item(
                id,
                py.import("asyncio")?.call_method1("create_task", (sync,))?,
            )?;
            Ok(progress.unbind())
        })
    })
}

#[pyfunction]
fn mirror_edit_exclusions(request: Value, aid: Value, pid: Value, preview: bool) -> Task {
    Task::new(move |io| async move {
        let mine = Python::attach(|py| {
            let m = app(py)?;
            m.call_method1("_owner", (&request, &aid, &pid))?;
            let mine = py
                .import("mirror_groups")?
                .call_method1("find", (&aid, &pid))?;
            if mine.is_none() {
                return Err(PyErr::from_value(m.call_method0("_gone")?));
            }
            Ok(mine.unbind())
        })?;
        let body = io
            .wait(|py| {
                let m = app(py)?;
                let max = m.getattr("code")?.getattr("PATH_MAX")?.extract::<usize>()?;
                let limit = 4096 + 2 * m.getattr("EXCLUDE_MAX")?.extract::<usize>()? * (max + 8);
                m.call_method1("_body", (&request, m.getattr("Exclusions")?, limit))
            })
            .await?;
        let result = Python::attach(|py| -> PyResult<_> {
            let m = app(py)?;
            let code = m.getattr("code")?;
            let (exclude, patterns): (Obj<'_>, Obj<'_>) = checks(py)?
                .call_method1(
                    "exclusions",
                    (body, code.getattr("PATH_MAX")?, m.getattr("BAD_PATH")?),
                )?
                .extract()?;
            if !preview {
                return Ok(checks(py)?
                    .call_method1(
                        "save_exclusions",
                        (
                            db(py)?,
                            (aid, pid),
                            mine.bind(py).get_item("grp")?,
                            (exclude, patterns),
                        ),
                    )?
                    .unbind());
            }
            if m.call_method1("_listing", (aid, pid))?
                .call_method1("get", ("exclude_reenter",))?
                .is_truthy()?
            {
                return Err(PyErr::from_value(code.call_method1(
                    "_refuse",
                    (409, "reenter", m.getattr("REENTER")?),
                )?));
            }
            let patterns = if patterns.is_truthy()? {
                patterns
            } else {
                PyList::empty(py).into_any()
            };
            Ok(
                m.call_method1("_preview_group", (request, mine, (exclude, patterns)))?
                    .unbind(),
            )
        })?;
        if preview {
            io.wait(|py| Ok(result.into_bound(py))).await
        } else {
            Ok(result)
        }
    })
}

struct Auto {
    request: Value,
    mine: Value,
    other: Value,
    progress: Py<PyDict>,
    place: Value,
}

impl Auto {
    fn failed(&self, py: Python<'_>, e: Option<&PyErr>) -> PyResult<()> {
        checks(py)?.call_method1(
            "failed",
            (
                &self.progress,
                (&self.mine, &self.other),
                e.map(|e| e.value(py)),
                true,
                app(py)?.getattr("log")?,
            ),
        )?;
        Ok(())
    }

    async fn compare(&self, io: &Io) -> PyResult<(Value, Value)> {
        let (source, agent) = Python::attach(|py| -> PyResult<_> {
            let (origin, target) = crate::mirror_catalog::mirror_device_pair(
                &db(py)?,
                self.mine.bind(py).get_item("agent")?.extract()?,
                self.other.bind(py).get_item("agent")?.extract()?,
            )?;
            let (Some(a), Some(b)) = (origin, target) else {
                return Err(PyErr::from_value(app(py)?.call_method0("_gone")?));
            };
            Ok((a.unbind(), b.unbind()))
        })?;
        let comparison = io
            .wait(|py| {
                let m = app(py)?;
                let partial = py.import("functools")?.getattr("partial")?;
                let reopen = m.getattr("code")?.getattr("open_without_pin")?;
                let compare = partial.call(
                    (
                        m.getattr("_compare")?,
                        &self.request,
                        &self.mine,
                        &self.other,
                    ),
                    Some(&obj!(py,"background"=>true,"automatic"=>true)),
                )?;
                let fields = obj!(py,"while_locked"=>true);
                let second =
                    partial.call((&reopen, &self.request, &agent, compare), Some(&fields))?;
                reopen.call((&self.request, source, second), Some(&fields))
            })
            .await?;
        Ok((comparison, agent))
    }

    async fn run(&self, io: &Io) -> PyResult<()> {
        let (comparison, agent) = match self.compare(io).await {
            Ok(values) => values,
            Err(e) => {
                return Python::attach(|py| {
                    if !http(py, &e)?
                        && !e.is_instance(py, &app(py)?.getattr("InvalidToken")?)
                        && !e.is_instance_of::<pyo3::exceptions::PyValueError>(py)
                        && !e.is_instance_of::<pyo3::exceptions::PyOSError>(py)
                        && !e.is_instance(py, &py.import("sqlite3")?.getattr("Error")?)
                    {
                        return Err(e);
                    }
                    self.failed(py, Some(&e))
                });
            }
        };
        let selection = Python::attach(|py| -> PyResult<_> {
            let m = app(py)?;
            let uid = self
                .request
                .bind(py)
                .getattr("state")?
                .getattr("user")?
                .getattr("id")?;
            Ok(crate::workspace_mirrors::mirror_after_compare(
                &db(py)?,
                (self.mine.bind(py).clone(), self.other.bind(py).clone()),
                comparison.bind(py),
                self.progress.bind(py),
                (
                    uid,
                    self.place.bind(py).clone(),
                    agent.into_bound(py),
                    m.getattr("DIFFERS")?,
                ),
                (
                    m.getattr("Sync")?,
                    m.getattr("push")?.getattr("notify_later")?,
                    m.getattr("log")?,
                ),
            )?
            .map(Bound::unbind))
        })?;
        if let Some(selected) = selection {
            io.wait(|py| {
                app(py)?.call_method1(
                    "_sync",
                    (
                        &self.request,
                        &self.mine,
                        &self.other,
                        selected,
                        &self.progress,
                        comparison,
                    ),
                )
            })
            .await?;
        }
        Ok(())
    }
}

#[pyfunction]
fn mirror_run_automatic(
    request: Value,
    mine: Value,
    other: Value,
    progress: Py<PyDict>,
    place: Value,
) -> Task {
    Task::new(move |io| async move {
        let work = Auto {
            request,
            mine,
            other,
            progress,
            place,
        };
        let outcome = work.run(&io).await;
        Python::attach(|py| {
            let outcome = outcome.or_else(|e| {
                work.failed(py, None)?;
                Err(e)
            });
            app(py)?.call_method1("_release", (work.other.bind(py).get_item("agent")?,))?;
            outcome.map(|()| py.None())
        })
    })
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(mirror_resolve_address, m)?)?;
    m.add_function(wrap_pyfunction!(mirror_locate_copies, m)?)?;
    m.add_function(wrap_pyfunction!(mirror_create_copy, m)?)?;
    m.add_function(wrap_pyfunction!(mirror_set_folder, m)?)?;
    m.add_function(wrap_pyfunction!(mirror_compare_copies, m)?)?;
    m.add_function(wrap_pyfunction!(mirror_file_diff, m)?)?;
    m.add_function(wrap_pyfunction!(mirror_folder_choices, m)?)?;
    m.add_function(wrap_pyfunction!(mirror_start_transfer, m)?)?;
    m.add_function(wrap_pyfunction!(mirror_edit_exclusions, m)?)?;
    m.add_function(wrap_pyfunction!(mirror_run_automatic, m)?)?;
    Ok(())
}
