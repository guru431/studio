//! Согласование версии MCP, проверка ответов и выбор доступных каталогов хода.
use crate::discovery::{mcp_prompt_text, mcp_resource_text, prompt_valid};
use crate::mcp_catalogue::{McpReply, mcp_full_card};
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

// Состояние одного соединения. Python-подкласс обеспечивает асинхронный транспорт.
#[pyclass(module = "studio_native._core", subclass, get_all, set_all)]
struct McpSession {
    uid: Option<i64>,
    sid: i64,
    owner_id: Option<i64>,
    url: String,
    stamp: Py<PyAny>,
    disabled_ok: bool,
    session: Option<String>,
    version: Option<String>,
    instructions: Py<PyAny>,
    capabilities: Py<PyDict>,
    error: Py<PyAny>,
    trimmed: bool,
    seq: u64,
}

#[pymethods]
impl McpSession {
    #[new]
    #[pyo3(signature=(item,*,uid,disabled_ok=false))]
    fn new(item: &Obj<'_>, uid: Option<i64>, disabled_ok: bool) -> PyResult<Self> {
        let py = item.py();
        Ok(Self {
            uid,
            sid: item.get_item("id")?.extract()?,
            owner_id: item.get_item("user_id")?.extract()?,
            url: item.get_item("url")?.extract()?,
            stamp: item.get_item("secret_enc")?.unbind(),
            disabled_ok,
            session: None,
            version: None,
            instructions: py.None(),
            capabilities: PyDict::new(py).unbind(),
            error: py.None(),
            trimmed: false,
            seq: 0,
        })
    }

    fn checked_headers<'py>(
        slf: &Bound<'py, Self>,
        destination: &Obj<'py>,
        on_call: &Obj<'py>,
    ) -> PyResult<Obj<'py>> {
        destination.call1((slf.getattr("url")?,))?;
        let headers = slf.call_method0("headers")?;
        if !on_call.is_none() {
            on_call.call0()?;
        }
        Ok(headers)
    }

    fn response<'py>(
        slf: &Bound<'py, Self>,
        method: &str,
        response: &Obj<'py>,
        notify: bool,
        limits: (usize, usize),
        refused: &Obj<'py>,
    ) -> PyResult<Option<McpReply>> {
        mcp_response_header(slf.as_any(), method, response, refused)?;
        if notify {
            return Ok(None);
        }
        let mime = response
            .getattr("headers")?
            .call_method1("get", ("content-type", ""))?;
        Ok(Some(McpReply::new(
            mime.extract()?,
            limits.0,
            limits.1,
            slf.borrow().seq,
        )))
    }

    fn negotiate<'py>(
        slf: &Bound<'py, Self>,
        result: &Dict<'py>,
        protocol: &str,
        refused: &Obj<'py>,
    ) -> PyResult<()> {
        if !mcp_session_handshake(slf.as_any(), result, protocol)? {
            return Err(PyErr::from_value(
                refused.call1(("Версия протокола MCP не поддерживается",))?,
            ));
        }
        Ok(())
    }

    #[staticmethod]
    fn prompt_request<'py>(
        name: &Obj<'py>,
        arguments: &Obj<'py>,
        maximum: usize,
        limit: usize,
        refused: &Obj<'py>,
    ) -> PyResult<Dict<'py>> {
        if !prompt_valid(name, arguments, maximum, limit)? {
            return Err(PyErr::from_value(refused.call1((
                "Неверные параметры подсказки MCP",
                "invalid",
                422,
            ))?));
        }
        Ok(obj!(name.py(),"name"=>name,"arguments"=>arguments))
    }

    #[staticmethod]
    fn prompt_result<'py>(
        result: &Obj<'py>,
        maximum: isize,
        refused: &Obj<'py>,
    ) -> PyResult<Obj<'py>> {
        let text = mcp_prompt_text(result, maximum)?;
        if !text.call_method0("strip")?.is_truthy()? {
            return Err(PyErr::from_value(
                refused.call1(("MCP вернул подсказку без текста",))?,
            ));
        }
        Ok(text)
    }

    #[staticmethod]
    fn resource_result<'py>(
        result: &Obj<'py>,
        maximum: usize,
        refused: &Obj<'py>,
    ) -> PyResult<Obj<'py>> {
        if let Some(text) = mcp_resource_text(result, maximum)? {
            return Ok(text);
        }
        Err(PyErr::from_value(
            refused.call1(("Ресурс MCP больше 1 МиБ",))?,
        ))
    }
}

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
    m.add_class::<McpSession>()?;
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
