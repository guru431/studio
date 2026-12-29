//! Согласование версии MCP, проверка ответов и выбор доступных каталогов хода.
use crate::mcp_catalogue::mcp_full_card;
use crate::mcp_delivery::{mcp_contract_flags, rpc_initialized, rpc_payload};
use crate::mcp_exchange::mcp_enabled_sources;
use crate::mcp_registry::mcp_catalog_selection;
use crate::mcp_session::mcp_session_valid;
use crate::sqlite::Obj;
use pyo3::IntoPyObjectExt;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList};

type Dict<'py> = Bound<'py, PyDict>;
type Handlers<'py> = (Obj<'py>, Obj<'py>, Obj<'py>, Obj<'py>);

#[pyfunction]
fn mcp_start_request<'py>(
    session: &Obj<'py>,
    method: &str,
    params: &Obj<'py>,
    notification: bool,
) -> PyResult<Dict<'py>> {
    let seq = session.getattr("seq")?.add(1)?;
    session.setattr("seq", &seq)?;
    rpc_payload(&seq, method, params, notification)
}

#[pyfunction]
fn mcp_response_header(
    session: &Obj<'_>,
    method: &str,
    response: &Obj<'_>,
    refused: &Obj<'_>,
) -> PyResult<()> {
    let status = response.getattr("status_code")?.extract::<i64>()?;
    match status {
        413 => {
            return Err(PyErr::from_value(refused.call1((
                "Запрос больше предела сервера MCP",
                "too_big",
                413,
            ))?));
        }
        200 | 202 | 204 => {}
        _ => {
            return Err(PyErr::from_value(
                refused.call1((format!("MCP ответил HTTP {status}"),))?,
            ));
        }
    }
    if method == "initialize" {
        let sid = response
            .getattr("headers")?
            .call_method1("get", ("mcp-session-id",))?;
        if !mcp_session_valid(&sid) {
            return Err(PyErr::from_value(
                refused.call1(("MCP вернул неверный идентификатор сессии",))?,
            ));
        }
        session.setattr("session", sid)?;
    }
    Ok(())
}

#[pyfunction]
fn mcp_session_handshake<'py>(
    session: &Obj<'py>,
    result: &Dict<'py>,
    protocol: &str,
) -> PyResult<bool> {
    let supported = ("2024-11-05", "2025-03-26", protocol).into_bound_py_any(session.py())?;
    let Some((version, instructions, capabilities)) = rpc_initialized(result, &supported)? else {
        return Ok(false);
    };
    session.setattr("version", version)?;
    session.setattr("instructions", instructions)?;
    session.setattr("capabilities", capabilities)?;
    Ok(true)
}

#[pyfunction]
fn mcp_cache_key<'py>(
    session: &Obj<'py>,
    studio_user: &Obj<'py>,
    stamp: &Obj<'py>,
) -> PyResult<(Obj<'py>, Obj<'py>, Obj<'py>)> {
    let mut user = session.getattr("uid")?;
    let sid = session.getattr("sid")?;
    if session.getattr("owner_id")?.is_none() && !user.is_none() {
        user = studio_user.call1((&user, &sid))?;
    }
    Ok((sid, stamp.call1((session.getattr("stamp")?,))?, user))
}

#[pyfunction]
fn mcp_cache_lookup<'py>(
    cache: &Dict<'py>,
    key: &Obj<'py>,
    now: &Obj<'py>,
    lifetime: f64,
) -> PyResult<Option<Obj<'py>>> {
    if let Some(item) = cache.get_item(key)? {
        if !item.is_none()
            && now.call0()?.extract::<f64>()? - item.getattr("at")?.extract::<f64>()? < lifetime
        {
            return Ok(Some(item));
        }
    }
    Ok(None)
}

#[pyfunction]
fn mcp_catalog_view<'py>(
    db: &Obj<'py>,
    uid: &Obj<'py>,
    item: &Obj<'py>,
    source: &Dict<'py>,
    found: &Obj<'py>,
    hints: (Obj<'py>, usize, usize),
    handlers: Handlers<'py>,
) -> PyResult<Dict<'py>> {
    let (allowed, features, files, sources) = handlers;
    let (rules, tools) = mcp_catalog_selection(db, uid, item, found, &allowed, hints)?;
    let contracts = mcp_contract_flags(&features.call1((found,))?, &tools)?;
    let limit = files.call_method1("limit_of", (found,))?;
    let hint = if limit.is_none() {
        db.py().None().into_bound(db.py())
    } else {
        sources.call_method1(
            "effective",
            (
                files.call_method1("upload_tool", (found,))?,
                rules.get_item(files.getattr("UPLOAD")?)?,
            ),
        )?
    };
    mcp_full_card(
        source,
        found,
        &tools,
        &contracts,
        &limit,
        &hint,
        sources.getattr("INSTRUCTIONS_MAX")?.extract()?,
    )
}

#[pyfunction]
fn mcp_discovery_plan<'py>(
    task: &Obj<'py>,
    chat: &Obj<'py>,
    web: &Obj<'py>,
    limits: (Obj<'py>, usize, usize),
    lookups: Handlers<'py>,
    factory: &Obj<'py>,
    periods: (Obj<'py>, Obj<'py>),
) -> PyResult<Obj<'py>> {
    let py = task.py();
    let (max_tools, local_max, remote_max) = limits;
    let (maximum, is_local, allowed, servers) = lookups;
    let conn = task.getattr("conn")?;
    let model = task.getattr("model")?;
    let cap = if conn.is_none() {
        max_tools
    } else {
        maximum.call1((&conn, &model))?
    };
    let local =
        !conn.is_none() && !model.is_none() && is_local.call1((&conn, &model))?.is_truthy()?;
    let web = if web.is_none() {
        chat.get_item("web")?.is_truthy()? && !chat.get_item("protected_used")?.is_truthy()?
    } else {
        web.is_truthy()?
    };
    let web = web && allowed.call1((&conn,))?.is_truthy()?;
    let uid = task.getattr("uid")?;
    let enabled = servers.call((&uid,), Some(&obj!(py,"enabled_only"=>true)))?;
    let items = mcp_enabled_sources(
        &enabled,
        &task.getattr("ids")?,
        &task.getattr("_allowed_source")?,
        chat,
    )?;
    let sessions = PyList::empty(py);
    let waits = PyList::empty(py);
    let explicit = task.getattr("explicit")?;
    let kwargs = obj!(py,"uid"=>uid);
    for item in &items {
        sessions.append(factory.call((&item,), Some(&kwargs))?)?;
        waits.append(if explicit.contains(item.get_item("id")?)? {
            &periods.0
        } else {
            &periods.1
        })?;
    }
    task.setattr("sessions", sessions)?;
    (
        items,
        waits,
        web,
        cap,
        if local { local_max } else { remote_max },
    )
        .into_bound_py_any(py)
}

#[pyfunction]
fn mcp_review_catalog<'py>(
    session: &Obj<'py>,
    catalog: &Obj<'py>,
    expected: &Obj<'py>,
    policy: &Obj<'py>,
    sources: &Obj<'py>,
    refused: &Obj<'py>,
) -> PyResult<Dict<'py>> {
    session.call_method0("headers")?;
    let sid = session.getattr("sid")?;
    let rule = policy.call_method1("rule", (&sid,))?;
    if rule.get_item(0)?.eq("inherit")? {
        return Err(PyErr::from_value(refused.call1((
            "Сначала выберите политику новых инструментов",
            "catalog_policy",
        ))?));
    }
    let mut approved = rule.get_item(1)?;
    let stamp = sources.call_method1("stamp", (session.getattr("stamp")?,))?;
    let version = policy.call_method1("version", (catalog, stamp, &approved))?;
    if !expected.is_none() {
        if !expected.eq(&version)? {
            return Err(PyErr::from_value(refused.call1((
                "Каталог инструментов MCP изменился — проверьте его заново",
                "catalog_changed",
            ))?));
        }
        policy.call_method1("approve", (&sid, catalog))?;
        approved = catalog.clone();
        sources.call_method1("forget", (sid,))?;
    }
    Ok(obj!(session.py(),"version"=>version,"approved"=>approved,"observed"=>catalog))
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(mcp_start_request, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_response_header, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_session_handshake, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_cache_key, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_cache_lookup, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_catalog_view, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_discovery_plan, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_review_catalog, m)?)?;

    Ok(())
}
