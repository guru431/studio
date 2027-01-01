//! Личные и общие подключения MCP. Проверка назначения и прав повторяется
//! при каждом запросе, даже если исходный каталог пришёл из кэша.
use super::{Dict, List, Obj, Task, Value, db};
use crate::agent_json::json_decode;
use crate::contracts::mcp_features;
use crate::instructions::{mcp_effective, upload_hint};
use crate::mcp_activity::mcp_dialog_media;
use crate::mcp_catalog_state::{mcp_approve_catalog, mcp_observe_catalog};
use crate::mcp_catalog_state::{
    mcp_cipher_stamp, mcp_delete_server, mcp_read_policy, mcp_rotated_stamp,
};
use crate::mcp_registry::mcp_catalog_rule;
use crate::mcp_registry::{mcp_dialog_set, mcp_load_selection};
use crate::mcp_server_settings::{
    mcp_save_server, mcp_selected_servers, mcp_server_detail, mcp_server_list,
};
use crate::mcp_session::mcp_cache_forget;
use crate::mcp_session_state::mcp_cache_key;
use crate::mcp_source_rules::mcp_user_scope;
use crate::mcp_source_rules::{mcp_address_key, mcp_shared_clause};
use crate::preferences::tool_state;
use crate::source_exchange::{mcp_get_server, mcp_list_servers};
use crate::tool_policy::mcp_contract_failure;
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyTuple};

#[pyfunction]
fn mcp_require_destination(url: &Obj<'_>) -> PyResult<()> {
    let py = url.py();
    let cleaner = py.import("cleaner_route")?;
    if cleaner.call_method0("forced")?.is_truthy()?
        && cleaner
            .call_method1("is_external_url", (url,))?
            .is_truthy()?
    {
        return Err(PyErr::from_value(py.import("mcp_client")?.call_method1(
            "refused",
            (
                "Внешний MCP недоступен при обязательном Cleaner",
                "cleaner_forced",
            ),
        )?));
    }
    Ok(())
}

#[pyfunction]
fn mcp_visible_clause<'py>(uid: &Obj<'py>) -> PyResult<(String, Obj<'py>)> {
    mcp_shared_clause(uid, &uid.py().import("access")?.getattr("shared_filter")?)
}

#[pyfunction]
#[pyo3(signature=(uid, sid, *, own=false))]
fn mcp_visible_server<'py>(uid: &Obj<'py>, sid: &Obj<'py>, own: bool) -> PyResult<Obj<'py>> {
    let py = uid.py();
    let app = py.import("mcp_client")?;
    let found = mcp_get_server(&db(py)?, uid, sid, own, &app.getattr("_gate")?)?;
    if found.is_none() {
        return Err(PyErr::from_value(app.call_method1(
            "refused",
            ("Подключение MCP не найдено", "not_found", 404),
        )?));
    }
    Ok(found)
}

#[pyfunction]
fn mcp_server_credentials<'py>(item: &Obj<'py>) -> PyResult<Obj<'py>> {
    let py = item.py();
    let app = py.import("mcp_client")?;
    let decoded = py
        .import("security")?
        .call_method1("decrypt", (item.get_item("secret_enc")?,))
        .and_then(|v| json_decode(&v));
    match decoded {
        Err(err)
            if err.is_instance_of::<PyValueError>(py)
                || err.matches(py, &app.getattr("InvalidToken")?)? =>
        {
            Err(PyErr::from_value(app.call_method1(
                "refused",
                ("Ключ MCP не расшифрован — введите его заново",),
            )?))
        }
        other => other,
    }
}

#[pyfunction]
#[pyo3(signature=(uid, *, enabled_only=false))]
fn mcp_visible_servers<'py>(uid: &Obj<'py>, enabled_only: bool) -> PyResult<Obj<'py>> {
    let py = uid.py();
    mcp_list_servers(
        &db(py)?,
        uid,
        enabled_only,
        &py.import("mcp_client")?.getattr("_gate")?,
    )
}

#[pyfunction]
fn mcp_choose_servers<'py>(uid: &Obj<'py>, ids: &Obj<'py>) -> PyResult<List<'py>> {
    let app = uid.py().import("mcp_client")?;
    mcp_selected_servers(
        uid,
        ids,
        app.getattr("MAX_SERVERS")?.extract()?,
        &app.getattr("row")?,
        &app.getattr("refused")?,
    )
}

#[pyfunction]
fn mcp_existing_servers<'py>(uid: &Obj<'py>, raw: &Obj<'py>) -> PyResult<List<'py>> {
    let py = uid.py();
    mcp_load_selection(
        &db(py)?,
        uid,
        raw,
        &py.import("mcp_client")?.getattr("_gate")?,
    )
}

#[pyfunction]
fn mcp_server_address<'py>(url: &Obj<'py>) -> PyResult<Obj<'py>> {
    let py = url.py();
    mcp_address_key(
        &py.import("httpx")?.call_method1("URL", (url,))?,
        &py.import("upstream")?.getattr("DEFAULT_PORTS")?,
    )
}

#[pyfunction]
fn mcp_server_cards<'py>(uid: &Obj<'py>) -> PyResult<Dict<'py>> {
    let py = uid.py();
    mcp_server_list(
        &db(py)?,
        uid,
        &py.import("mcp_client")?.call_method1("servers", (uid,))?,
    )
}

fn owned<'py>(uid: &Obj<'py>, sid: &Obj<'py>) -> PyResult<Obj<'py>> {
    let py = uid.py();
    py.import("mcp_client")?
        .call_method("row", (uid, sid), Some(&obj!(py,"own"=>true)))
}

#[pyfunction]
fn mcp_server_settings<'py>(uid: &Obj<'py>, sid: &Obj<'py>) -> PyResult<Dict<'py>> {
    let py = uid.py();
    mcp_server_detail(
        &db(py)?,
        uid,
        &owned(uid, sid)?,
        &py.import("mcp_client")?.getattr("secret")?,
    )
}

#[pyfunction]
fn mcp_write_server<'py>(uid: &Obj<'py>, sid: &Obj<'py>, body: &Obj<'py>) -> PyResult<Dict<'py>> {
    let py = uid.py();
    let app = py.import("mcp_client")?;
    let settings = (
        app.getattr("MAX_SERVERS")?.extract()?,
        app.getattr("FORBIDDEN")?,
        py.import("upstream")?.getattr("is_allowed")?,
        py.import("httpx")?.getattr("URL")?,
    );
    let secrets = (
        app.getattr("secret")?,
        app.getattr("_address")?,
        py.import("security")?.getattr("encrypt")?,
        app.getattr("HTTPException")?,
    );
    let actions = (
        app.getattr("row")?,
        py.import("protected_policy")?.getattr("protect_dialogs")?,
        py.import("mcp_sources")?.getattr("forget")?,
        app.getattr("refused")?,
    );
    mcp_save_server(&db(py)?, uid, sid, body, settings, secrets, actions)
}

#[pyfunction]
fn mcp_remove_server(uid: &Obj<'_>, sid: &Obj<'_>) -> PyResult<()> {
    let py = uid.py();
    owned(uid, sid)?;
    mcp_delete_server(&db(py)?, sid, uid)?;
    py.import("mcp_sources")?.call_method1("forget", (sid,))?;
    Ok(())
}

#[pyfunction]
fn mcp_server_stamp(secret_enc: &Obj<'_>) -> PyResult<String> {
    let py = secret_enc.py();
    let prefix = py.import("mcp_sources")?.getattr("STAMP_ALIAS_PREFIX")?;
    mcp_rotated_stamp(&db(py)?, prefix.extract()?, &mcp_cipher_stamp(secret_enc)?)
}

#[pyfunction]
fn mcp_dialog_servers<'py>(uid: &Obj<'py>, row: &Obj<'py>, conn: &Obj<'py>) -> PyResult<List<'py>> {
    let py = uid.py();
    let app = py.import("mcp_client")?;
    mcp_dialog_set(
        &db(py)?,
        uid,
        row,
        conn,
        app.getattr("MAX_SERVERS")?.extract()?,
        &app.getattr("_gate")?,
    )
}

#[pyfunction]
fn mcp_current_policy<'py>(sid: &Obj<'py>) -> PyResult<Dict<'py>> {
    mcp_read_policy(&db(sid.py())?, sid)
}

#[pyfunction]
#[pyo3(signature=(tool, rule=None))]
fn mcp_effective_hints<'py>(tool: &Dict<'py>, rule: Option<Obj<'py>>) -> PyResult<Dict<'py>> {
    let py = tool.py();
    let app = py.import("mcp_sources")?;
    mcp_effective(
        py,
        tool,
        &rule.unwrap_or_else(|| py.None().into_bound(py)),
        &app.getattr("PUBLIC_WEB_TOOLS")?,
        app.getattr("CONFIRM_MESSAGE_MAX")?.extract()?,
        app.getattr("CONFIRM_WHEN_MAX")?.extract()?,
    )
}

#[pyfunction]
fn mcp_ensure_session(session: Value) -> Task {
    Task::new(move |io| async move {
        if Python::attach(|py| session.getattr(py, "version").map(|v| v.is_none(py)))? {
            io.wait(|py| session.bind(py).call_method0("initialize"))
                .await?;
        }
        Ok(Python::attach(|py| py.None()))
    })
}

#[pyfunction]
fn mcp_session_entries(session: Value, resources: bool) -> Task {
    Task::new(move |io| async move {
        let (kind, key) = if resources {
            ("resources", "RESOURCES_MAX")
        } else {
            ("prompts", "PROMPTS_MAX")
        };
        let pages = io
            .wait(|py| {
                let maximum = py.import("mcp_client")?.getattr(key)?;
                session.bind(py).call_method1("_pages", (kind, maximum))
            })
            .await?;
        Python::attach(|py| pages.bind(py).get_item(0).map(Bound::unbind))
    })
}

#[pyfunction]
fn mcp_close_sessions(sessions: Value) -> Task {
    Task::new(move |io| async move {
        io.wait(|py| {
            let closing = sessions
                .bind(py)
                .try_iter()?
                .map(|s| s?.call_method0("close"))
                .collect::<PyResult<Vec<_>>>()?;
            py.import("asyncio")?
                .call_method1("gather", PyTuple::new(py, closing)?)
        })
        .await?;
        Ok(Python::attach(|py| py.None()))
    })
}

#[pyfunction]
fn mcp_source_cache_key<'py>(session: &Obj<'py>) -> PyResult<(Obj<'py>, Obj<'py>, Obj<'py>)> {
    let py = session.py();
    mcp_cache_key(
        session,
        &py.import("access")?.getattr("studio_user")?,
        &py.import("mcp_sources")?.getattr("stamp")?,
    )
}

#[pyfunction]
fn mcp_forget_source(sid: &Obj<'_>) -> PyResult<()> {
    mcp_cache_forget(
        sid.py().import("mcp_sources")?.getattr("CACHE")?.cast()?,
        sid,
    )
}

#[pyfunction]
fn mcp_source_hints<'py>(tool: &Dict<'py>) -> PyResult<Dict<'py>> {
    mcp_effective_hints(tool, None)
}

#[pyfunction]
fn mcp_catalog_upload_limit<'py>(found: &Obj<'py>) -> PyResult<Option<Obj<'py>>> {
    upload_hint(&found.getattr("tools")?)
}

#[pyfunction]
fn mcp_dialog_tool_state<'py>(raw: &Obj<'py>) -> PyResult<(Dict<'py>, Dict<'py>)> {
    tool_state(
        raw,
        raw.py().import("mcp_sources")?.getattr("ON")?.extract()?,
    )
}

#[pyfunction]
fn mcp_catalog_policy<'py>(sid: &Obj<'py>) -> PyResult<(String, Dict<'py>, Dict<'py>)> {
    mcp_catalog_rule(&db(sid.py())?, sid)
}

#[pyfunction]
fn mcp_observe_source(sid: &Obj<'_>, catalog: &Dict<'_>) -> PyResult<bool> {
    mcp_observe_catalog(&db(sid.py())?, sid, catalog)
}

#[pyfunction]
fn mcp_approve_source(sid: &Obj<'_>, catalog: &Dict<'_>) -> PyResult<()> {
    mcp_approve_catalog(&db(sid.py())?, sid, catalog)
}

#[pyfunction]
fn mcp_dialog_media_rows<'py>(chat_id: &Obj<'py>) -> PyResult<List<'py>> {
    mcp_dialog_media(&db(chat_id.py())?, chat_id)
}

#[pyfunction]
fn mcp_source_contracts<'py>(catalog: &Obj<'py>) -> PyResult<Obj<'py>> {
    let py = catalog.py();
    let app = py.import("mcp_contracts")?;
    let limits = (
        app.getattr("USER_FILE_MAX")?.extract()?,
        app.getattr("USER_FILES_MAX")?.extract()?,
        app.getattr("TITLE_MAX")?.extract()?,
        app.getattr("ACCEPT_MAX")?.extract()?,
    );
    app.call_method1(
        "Features",
        mcp_features(py, &catalog.getattr("capabilities")?, limits)?,
    )
}

#[pyfunction]
fn mcp_contract_refusal<'py>(code: i64, body: &Obj<'py>) -> PyResult<Obj<'py>> {
    let py = body.py();
    let limit = py
        .import("mcp_contracts")?
        .getattr("MESSAGE_MAX")?
        .extract()?;
    py.import("mcp_client")?
        .call_method1("refused", mcp_contract_failure(code, body, limit)?)
}

#[pyfunction]
fn mcp_contract_session<'py>(request: &Obj<'py>, sid: &Obj<'py>) -> PyResult<Obj<'py>> {
    let py = request.py();
    let app = py.import("mcp_client")?;
    let uid = request.getattr("state")?.getattr("user")?.getattr("id")?;
    let row = app.call_method1("row", (&uid, sid))?;
    app.call_method("Session", (row,), Some(&obj!(py,"uid"=>uid)))
}

#[pyfunction]
fn mcp_contract_user<'py>(session: &Obj<'py>) -> PyResult<Obj<'py>> {
    mcp_user_scope(
        session,
        &session.py().import("access")?.getattr("studio_user")?,
    )
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(mcp_source_cache_key, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_forget_source, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_source_hints, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_catalog_upload_limit, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_dialog_tool_state, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_catalog_policy, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_observe_source, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_approve_source, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_dialog_media_rows, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_source_contracts, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_contract_refusal, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_contract_session, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_contract_user, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_require_destination, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_visible_clause, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_visible_server, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_server_credentials, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_visible_servers, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_choose_servers, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_existing_servers, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_server_address, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_server_cards, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_server_settings, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_write_server, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_remove_server, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_server_stamp, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_dialog_servers, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_current_policy, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_effective_hints, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_ensure_session, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_session_entries, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_close_sessions, m)?)
}
