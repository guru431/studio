//! Проверка обеих сторон передачи, запуск сверки и публикация состояния.
use super::{Dict, db, http, uid};
use crate::{
    async_task::{Task, Value},
    mirror_catalog::{
        mirror_account_map, mirror_available_folders, mirror_catalog_agents, mirror_find_copy,
        mirror_get_copy,
    },
    mirror_changes::mirror_status,
    mirror_operations::{mirror_display_name, mirror_private, mirror_project_list},
    mirror_run::mirror_transfer_run,
    mirror_sync::mirror_display_address,
    mirror_view::mirror_peer,
    sqlite::Obj,
    startup::service_cancel,
    workspace_controls::workspace_mirror_support,
};
use pyo3::exceptions::{PyOSError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList};

fn mirrors(py: Python<'_>) -> PyResult<Bound<'_, PyModule>> {
    py.import("project_mirrors")
}
fn links(py: Python<'_>) -> PyResult<Dict<'_>> {
    Ok(py.import("bridge")?.getattr("LINKS")?.cast_into()?)
}
fn groups(py: Python<'_>) -> PyResult<Bound<'_, PyModule>> {
    py.import("mirror_groups")
}
fn checks(py: Python<'_>) -> PyResult<Obj<'_>> {
    mirrors(py)?.getattr("_checks")
}
fn code(py: Python<'_>) -> PyResult<Bound<'_, PyModule>> {
    py.import("claude_code")
}
fn owner(py: Python<'_>) -> PyResult<Obj<'_>> {
    py.import("project_access")?.getattr("owner")
}
fn refusal<T>(py: Python<'_>, status: u16, kind: &str, text: &str) -> PyResult<T> {
    Err(PyErr::from_value(
        code(py)?.call_method1("_refuse", (status, kind, text))?,
    ))
}

#[pyfunction]
fn mirror_settings_body(request: Value, model: Value, limit: usize) -> Task {
    Task::new(move |io| async move {
        let raw = io
            .wait(|py| {
                py.import("auth")?
                    .call_method1("small_body", (request, limit))
            })
            .await?;
        Python::attach(|py| {
            if raw.is_none(py) {
                return refusal(py, 413, "too_large", "настройки зеркала превышают предел");
            }
            match model.call_method1(py, "model_validate_json", (raw,)) {
                Err(e) if e.is_instance(py, &mirrors(py)?.getattr("ValidationError")?) => {
                    refusal(py, 422, "invalid", "неверные настройки зеркала")
                }
                result => result,
            }
        })
    })
}

#[pyfunction(signature=(request,aid,pid,background=false))]
fn mirror_require_owner(
    request: &Obj<'_>,
    aid: i64,
    pid: &Obj<'_>,
    background: bool,
) -> PyResult<()> {
    let py = request.py();
    checks(py)?.call_method1(
        "guard",
        (request, aid, pid, background, owner(py)?, code(py)?),
    )?;
    Ok(())
}

#[pyfunction]
fn mirror_agent_copy(py: Python<'_>, cid: i64) -> PyResult<Obj<'_>> {
    mirror_get_copy(&db(py)?, cid, true)
}

#[pyfunction(signature=(agent,root,name,project=None))]
fn mirror_at_location<'py>(
    agent: i64,
    root: Obj<'py>,
    name: &Obj<'py>,
    project: Option<Value>,
) -> PyResult<Obj<'py>> {
    let py = name.py();
    mirror_find_copy(
        &db(py)?,
        agent,
        project.unwrap_or_else(|| py.None()).bind(py),
        Some((root, groups(py)?.call_method1("name_key", (name,))?)),
    )
}

#[pyfunction]
fn mirror_named_copy<'py>(row: &Obj<'py>) -> PyResult<Dict<'py>> {
    let py = row.py();
    mirror_display_name(
        row,
        &groups(py)?.getattr("location")?,
        &mirrors(py)?.getattr("InvalidToken")?,
    )
}

#[pyfunction]
fn mirror_item_view<'py>(mine: &Obj<'py>, row: &Obj<'py>) -> PyResult<Dict<'py>> {
    let py = row.py();
    let m = mirrors(py)?;
    let online = links(py)?.contains(row.get_item("agent")?)?;
    let place = m.call_method1("_place_of", (row,))?;
    let key = (mine.get_item("id")?, row.get_item("id")?);
    let synced = groups(py)?.call_method1("synced", (&key.0, &key.1))?;
    let state = m.getattr("RESULTS")?.call_method1("get", (key,))?;
    mirror_peer(row, online, &place, &synced, &state)
}

#[pyfunction]
fn mirror_current_listing<'py>(aid: i64, pid: &Obj<'py>) -> PyResult<Dict<'py>> {
    let py = pid.py();
    let m = mirrors(py)?;
    mirror_project_list(
        &db(py)?,
        aid,
        pid,
        &links(py)?,
        m.getattr("RESULTS")?.cast()?,
        (
            m.getattr("_place_of")?,
            groups(py)?.getattr("exclusion_policy")?,
            m.getattr("InvalidToken")?,
        ),
    )
}

#[pyfunction]
fn mirror_current_pair<'py>(
    request: &Obj<'py>,
    aid: i64,
    pid: &Obj<'py>,
    cid: i64,
) -> PyResult<Obj<'py>> {
    let py = request.py();
    mirrors(py)?.call_method1("_owner", (request, aid, pid))?;
    checks(py)?.call_method1("pair", (db(py)?, request, aid, pid, cid, owner(py)?))
}

#[pyfunction]
fn mirror_owner_listing<'py>(request: &Obj<'py>, aid: i64, pid: &Obj<'py>) -> PyResult<Obj<'py>> {
    let m = mirrors(request.py())?;
    m.call_method1("_owner", (request, aid, pid))?;
    m.call_method1("_listing", (aid, pid))
}

#[pyfunction]
fn mirror_owner_item<'py>(
    request: &Obj<'py>,
    aid: i64,
    pid: &Obj<'py>,
    cid: i64,
) -> PyResult<Obj<'py>> {
    let m = mirrors(request.py())?;
    let pair = m.call_method1("_pair", (request, aid, pid, cid))?;
    let copy = m.call_method1("_copy", (pair.get_item(1)?.get_item("id")?,))?;
    m.call_method1("_item", (pair.get_item(0)?, copy))
}

#[pyfunction]
fn mirror_unlink_request(
    request: &Obj<'_>,
    cid: i64,
    source: Option<(i64, Value)>,
) -> PyResult<()> {
    let py = request.py();
    let m = mirrors(py)?;
    let single = source.is_none();
    let row = if let Some((aid, pid)) = source {
        m.call_method1("_pair", (request, aid, pid, cid))?
            .get_item(1)?
    } else {
        m.call_method1("_own_copy", (request, cid))?
    };
    checks(py)?.call_method1("remove_copy", (db(py)?, row, single))?;
    Ok(())
}

fn capability(py: Python<'_>, aid: i64, discovery: bool) -> PyResult<bool> {
    let flag = mirrors(py)?.getattr(if discovery {
        "DISCOVERY_CAP"
    } else {
        "GROUPS_CAP"
    })?;
    workspace_mirror_support(
        &links(py)?.call_method1("get", (aid,))?,
        flag.extract()?,
        discovery,
    )
}

#[pyfunction]
fn mirror_groups_available(py: Python<'_>, aid: i64) -> PyResult<bool> {
    capability(py, aid, false)
}

#[pyfunction]
fn mirror_discovery_available(py: Python<'_>, aid: i64) -> PyResult<bool> {
    capability(py, aid, true)
}

#[pyfunction]
fn mirror_reason_options(py: Python<'_>, aid: i64) -> PyResult<Dict<'_>> {
    if mirrors(py)?.call_method1("_groups", (aid,))?.is_truthy()? {
        Ok(obj!(py,"reasons"=>true))
    } else {
        Ok(PyDict::new(py))
    }
}

#[pyfunction]
fn mirror_guarded_call(
    request: Value,
    aid: i64,
    op: String,
    timeout: Value,
    background: bool,
    args: Py<PyDict>,
) -> Task {
    Task::new(move |io| async move {
        io.wait(|py| {
            // Передача, запущенная до блокировки экрана, продолжает проверять
            // владельца и живую сессию перед каждым блоком в обоих направлениях.
            let c = code(py)?;
            checks(py)?.call_method1(
                "guard",
                (&request, aid, py.None(), background, owner(py)?, &c),
            )?;
            let args = args.bind(py);
            args.set_item("quiet", true)?;
            args.set_item("reply_timeout", timeout)?;
            args.set_item("while_locked", background)?;
            c.call_method("ask", (request, aid, op), Some(args))
        })
        .await
    })
}

#[pyfunction]
fn mirror_read_list(request: Value, aid: i64, op: String, args: Py<PyDict>) -> Task {
    Task::new(move |io| async move {
        let result = io
            .wait(|py| mirrors(py)?.call_method("_ask", (request, aid, op), Some(args.bind(py))))
            .await;
        Python::attach(|py| match result {
            Err(error) if error.is_instance(py, &http(py)?) => {
                let m = mirrors(py)?;
                Err(PyErr::from_value(checks(py)?.call_method1(
                    "listing_failure",
                    (
                        db(py)?,
                        aid,
                        error.value(py),
                        m.getattr("OLD_SQLITE")?,
                        m.getattr("_groups")?,
                    ),
                )?))
            }
            other => other,
        })
    })
}

#[pyfunction]
fn mirror_require_private(aid: &Obj<'_>, project: &Obj<'_>) -> PyResult<()> {
    let py = aid.py();
    if mirror_private(&db(py)?, aid, project)? {
        return Ok(());
    }
    refusal(
        py,
        409,
        "conflict",
        "папка назначения открыта другим пользователям Студии",
    )
}

#[pyfunction]
fn mirror_release_slot(destination: &Obj<'_>) -> PyResult<()> {
    let py = destination.py();
    let transfers = mirrors(py)?.getattr("TRANSFERS")?;
    if transfers
        .call_method1("get", (destination,))?
        .is(&py.import("asyncio")?.call_method0("current_task")?)
    {
        transfers.del_item(destination)?;
    }
    Ok(())
}

#[pyfunction]
fn report_error(
    progress: &Obj<'_>,
    mine: &Obj<'_>,
    other: &Obj<'_>,
    error: &Obj<'_>,
) -> PyResult<()> {
    let py = error.py();
    let m = mirrors(py)?;
    if !error.is_instance(&http(py)?)?
        && !error.is_instance(&m.getattr("InvalidToken")?)?
        && !error.is_instance_of::<PyValueError>()
        && !error.is_instance_of::<PyOSError>()
        && !error.is_instance(&py.import("sqlite3")?.getattr("Error")?)?
    {
        return Err(PyErr::from_value(error.clone()));
    }
    checks(py)?.call_method1(
        "failed",
        (progress, (mine, other), error, false, m.getattr("log")?),
    )?;
    Ok(())
}

#[pyfunction]
fn mirror_sync_copies(
    request: Value,
    mine: Value,
    other: Value,
    selected: Value,
    progress: Py<PyDict>,
    comparison: Option<Value>,
) -> Task {
    Task::new(move |io| async move {
        let result = io
            .wait(|py| {
                let report = py.import("functools")?.call_method1(
                    "partial",
                    (
                        wrap_pyfunction!(report_error, py)?,
                        &progress,
                        &mine,
                        &other,
                    ),
                )?;
                let ticket = py
                    .import("secrets")?
                    .call_method1("token_hex", (16,))?
                    .extract()?;
                let transfer = mirror_transfer_run(
                    request,
                    (mine.clone_ref(py), other.clone_ref(py)),
                    selected,
                    progress.clone_ref(py),
                    ticket,
                    comparison,
                    report.unbind(),
                );
                py.import("studio_native")?
                    .call_method1("execute", (transfer,))
            })
            .await;
        Python::attach(|py| {
            let result = match result {
                Err(error) => report_error(
                    progress.bind(py),
                    mine.bind(py),
                    other.bind(py),
                    error.value(py),
                ),
                Ok(_) => Ok(()),
            };
            mirrors(py)?.call_method1("_release", (other.bind(py).get_item("agent")?,))?;
            result.map(|_| py.None())
        })
    })
}

#[pyfunction]
fn mirror_copy_address<'py>(row: &Obj<'py>) -> PyResult<Obj<'py>> {
    let py = row.py();
    mirror_display_address(
        row,
        &groups(py)?.getattr("location")?,
        &mirrors(py)?.getattr("InvalidToken")?,
    )
}

#[pyfunction]
fn mirror_query_catalog(request: Value, agent: Value) -> Task {
    Task::new(move |io| async move {
        let data = io
            .wait(|py| {
                let c = code(py)?;
                let id = agent.bind(py).get_item("id")?;
                let query = py.import("functools")?.call_method(
                    "partial",
                    (c.getattr("ask")?, &request, id, "projects"),
                    Some(
                        &obj!(py,"refresh"=>true,"quiet"=>true,"passive"=>true,"reply_timeout"=>10),
                    ),
                )?;
                c.call_method1("open_without_pin", (request, agent, query))
            })
            .await?;
        Python::attach(|py| {
            checks(py)?
                .call_method1("catalog", (data,))
                .map(Bound::unbind)
        })
    })
}

#[pyfunction]
fn mirror_path_api(py: Python<'_>, aid: i64) -> PyResult<Obj<'_>> {
    let link = links(py)?.call_method1("get", (aid,))?;
    let windows = !link.is_none()
        && link
            .getattr("hello")?
            .call_method1("get", ("platform",))?
            .eq("win32")?;
    mirrors(py)?.getattr(if windows { "ntpath" } else { "posixpath" })
}

#[pyfunction]
fn mirror_current_folders<'py>(
    row: &Obj<'py>,
    place: &Obj<'py>,
    items: &Dict<'py>,
) -> PyResult<Bound<'py, PyList>> {
    let py = row.py();
    mirror_available_folders(
        &db(py)?,
        row,
        &place.call_method1("get", ("name",))?,
        &mirror_path_api(py, row.get_item("agent")?.extract()?)?,
        items,
    )
}

#[pyfunction]
fn mirror_current_status(
    row: &Obj<'_>,
    place: &Obj<'_>,
    inventories: &Dict<'_>,
) -> PyResult<(String, bool)> {
    let py = row.py();
    mirror_status(
        row,
        place,
        inventories,
        &mirror_path_api(py, row.get_item("agent")?.extract()?)?,
        &mirrors(py)?.getattr("_choices")?,
    )
}

#[pyfunction]
fn mirror_account_request(request: Value) -> Task {
    Task::new(move |io| async move {
        let id = Python::attach(|py| uid(request.bind(py))?.extract())?;
        let inventories = io
            .wait(|py| {
                mirrors(py)?.call_method1(
                    "_inventories",
                    (&request, mirror_catalog_agents(&db(py)?, id)?),
                )
            })
            .await?;
        Python::attach(|py| {
            let digest = request.bind(py).getattr("state")?.getattr("digest")?;
            if !code(py)?
                .call_method1("_session_open", (digest,))?
                .is_truthy()?
            {
                return refusal(py, 409, "closed", "Сеанс Студии закрыт");
            }
            let m = mirrors(py)?;
            let result = mirror_account_map(
                &db(py)?,
                id,
                inventories.bind(py).cast()?,
                &m.getattr("_place_of")?,
                &m.getattr("_status")?,
                &links(py)?,
                m.getattr("RESULTS")?.cast()?,
            )?;
            Ok(result.into_any().unbind())
        })
    })
}

#[pyfunction]
fn mirror_auto_request(request: Value, cid: i64) -> Task {
    Task::new(move |io| async move {
        let body = io
            .wait(|py| {
                let m = mirrors(py)?;
                m.call_method1("_body", (&request, m.getattr("Auto")?))
            })
            .await?;
        Python::attach(|py| {
            let m = mirrors(py)?;
            let row = m.call_method1("_own_copy", (request, cid))?;
            checks(py)?
                .call_method1("configure", (db(py)?, m.getattr("RESULTS")?, row, body))
                .map(Bound::unbind)
        })
    })
}

#[pyfunction]
fn mirror_stop_all() -> Task {
    Task::new(move |io| async move {
        io.wait(|py| {
            let tasks = mirrors(py)?.getattr("TRANSFERS")?.call_method0("values")?;
            py.import("studio_native")?
                .call_method1("execute", (service_cancel(tasks.unbind()),))
        })
        .await?;
        Python::attach(|py| {
            let m = mirrors(py)?;
            m.getattr("TRANSFERS")?.call_method0("clear")?;
            m.getattr("RESULTS")?
                .call_method0("clear")
                .map(Bound::unbind)
        })
    })
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    functions!(
        m,
        mirror_settings_body,
        mirror_require_owner,
        mirror_agent_copy,
        mirror_at_location,
        mirror_named_copy,
        mirror_item_view,
        mirror_current_listing,
        mirror_current_pair,
        mirror_owner_listing,
        mirror_owner_item,
        mirror_unlink_request,
        mirror_groups_available,
        mirror_discovery_available,
        mirror_reason_options,
        mirror_guarded_call,
        mirror_read_list,
        mirror_require_private,
        mirror_release_slot,
        mirror_sync_copies,
        mirror_copy_address,
        mirror_query_catalog,
        mirror_path_api,
        mirror_current_folders,
        mirror_current_status,
        mirror_account_request,
        mirror_auto_request,
        mirror_stop_all
    )
}
