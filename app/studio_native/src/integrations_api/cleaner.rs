//! Политика доставки через Cleaner и ручная очистка. Проверяем актуальный
//! маршрут перед выдачей ключа, даже когда соединение уже было выбрано ранее.
use super::{Dict, List, Obj, db};
use crate::cleaner_context::cleaner_should_route;
use crate::cleaner_delivery::{
    cleaner_check_delivery, cleaner_dialog_route, cleaner_failure_words, cleaner_forced_message,
    cleaner_network_error, cleaner_ready, cleaner_request_target, cleaner_studio_token,
    cleaner_web_access,
};
use crate::cleaner_gateway::{
    cleaner_connection, cleaner_manual_credentials, cleaner_workspace_address,
};
use crate::cleaner_records::{
    cleaner_forget_route, cleaner_manual_active, cleaner_manual_context, cleaner_manual_info,
    cleaner_private_upload, cleaner_public_endpoint, cleaner_restore_settings,
    cleaner_stalled_by_owner,
};
use crate::cleaner_store::cleaner_rejected_key;
use crate::cleaner_tickets::cleaner_ticket_forget;
use crate::connection_rules::cleaner_public;
use crate::gateway::{cleaner_refusal, cleaner_words};
use crate::source_exchange::cleaner_route_owner;
use pyo3::IntoPyObjectExt;
use pyo3::exceptions::{PyTypeError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::PyDict;

type Three<'py> = (Obj<'py>, Obj<'py>, Obj<'py>);

fn keys<'py>(app: &Bound<'py, PyModule>) -> PyResult<(Obj<'py>, Obj<'py>)> {
    Ok((app.getattr("SETTINGS_KEY")?, app.getattr("POLICY_KEY")?))
}

#[pyfunction]
fn cleaner_recover_settings(py: Python<'_>) -> PyResult<()> {
    let app = py.import("cleaner_route")?;
    let core = app.getattr("core")?;
    let policy = (
        core.getattr("cleaner_saved_policy")?,
        core.getattr("cleaner_policy_value")?,
    );
    cleaner_restore_settings(
        &db(py)?,
        keys(&app)?,
        &app.getattr("settings")?,
        policy,
        &app.getattr("log")?,
    )
}

#[pyfunction]
fn cleaner_current_settings(py: Python<'_>) -> PyResult<Obj<'_>> {
    let app = py.import("cleaner_route")?;
    let errors = (
        app.getattr("InvalidToken")?,
        py.get_type::<PyTypeError>(),
        py.get_type::<PyValueError>(),
    );
    app.getattr("_replies")?.call_method1(
        "settings",
        (
            db(py)?,
            keys(&app)?,
            py.import("security")?.getattr("decrypt")?,
            errors,
            app.getattr("_WARNED")?,
        ),
    )
}

#[pyfunction]
fn cleaner_write_settings<'py>(body: &Obj<'py>) -> PyResult<Obj<'py>> {
    let py = body.py();
    let app = py.import("cleaner_route")?;
    app.getattr("_replies")?.call_method1(
        "save_settings",
        (
            db(py)?,
            body,
            keys(&app)?,
            app.getattr("settings")?,
            py.import("security")?.getattr("encrypt")?,
        ),
    )
}

fn settings(py: Python<'_>) -> PyResult<Obj<'_>> {
    py.import("cleaner_route")?.call_method0("settings")
}

#[pyfunction]
fn cleaner_visible_settings(py: Python<'_>) -> PyResult<Dict<'_>> {
    cleaner_public(settings(py)?.cast()?)
}

#[pyfunction]
fn cleaner_configured(py: Python<'_>) -> PyResult<bool> {
    cleaner_ready(&settings(py)?)
}

#[pyfunction]
fn cleaner_forced(py: Python<'_>) -> PyResult<bool> {
    settings(py)?.get_item("forced")?.is_truthy()
}

#[pyfunction]
fn cleaner_web_only(py: Python<'_>) -> PyResult<bool> {
    settings(py)?.get_item("web")?.is_truthy()
}

#[pyfunction]
fn cleaner_web_allowed(conn: &Obj<'_>) -> PyResult<bool> {
    cleaner_web_access(
        conn.py()
            .import("cleaner_route")?
            .call_method0("web_only")?
            .is_truthy()?,
        conn,
    )
}

#[pyfunction]
fn cleaner_external_url(url: &Obj<'_>) -> PyResult<bool> {
    let py = url.py();
    cleaner_public_endpoint(
        url,
        &py.import("upstream")?.getattr("is_allowed")?,
        &py.import("httpx")?.getattr("URL")?,
        &py.import("ipaddress")?.getattr("ip_address")?,
    )
}

#[pyfunction]
fn cleaner_external(conn: &Obj<'_>) -> PyResult<bool> {
    Ok(!conn.getattr("cleaner")?.is_truthy()?
        && conn
            .py()
            .import("cleaner_route")?
            .call_method1("is_external_url", (conn.getattr("base_url")?,))?
            .is_truthy()?)
}

#[pyfunction]
fn cleaner_routes(conn: &Obj<'_>) -> PyResult<bool> {
    let app = conn.py().import("cleaner_route")?;
    cleaner_should_route(conn, &app.getattr("is_external")?, &app.getattr("forced")?)
}

#[pyfunction]
fn cleaner_forced_refusal<'py>(
    conn: &Obj<'py>,
    section: &Obj<'py>,
    model: &Obj<'py>,
) -> PyResult<Option<Obj<'py>>> {
    let py = conn.py();
    let app = py.import("cleaner_route")?;
    let sections = py.import("sections")?;
    let hooks = (
        app.getattr("is_external")?,
        app.getattr("routes")?,
        sections.getattr("is_local")?,
    );
    let messages = obj!(py,"section"=>app.getattr("FORCED_SECTION")?,"gateway"=>app.getattr("FORCED_GATEWAY")?,"srvllm"=>app.getattr("FORCED_SRVLLM")?);
    cleaner_forced_message(
        conn,
        section,
        model,
        app.call_method0("forced")?.is_truthy()?,
        &sections.getattr("CLEANER")?,
        hooks,
        &messages,
    )
}

#[pyfunction]
fn cleaner_dialog_routed(user_id: &Obj<'_>, connection_id: &Obj<'_>) -> PyResult<bool> {
    let py = user_id.py();
    cleaner_dialog_route(
        user_id,
        connection_id,
        &py.import("connections")?.getattr("get")?,
        &py.import("cleaner_route")?.getattr("HTTPException")?,
    )
}

#[pyfunction]
fn cleaner_attachment_routed(attachment_id: &Obj<'_>) -> PyResult<bool> {
    let py = attachment_id.py();
    cleaner_private_upload(
        &db(py)?,
        attachment_id,
        &py.import("cleaner_route")?.getattr("dialog_routed")?,
    )
}

fn check_delivery(
    conn: &Obj<'_>,
    section: &Obj<'_>,
    model: &Obj<'_>,
    protected: bool,
) -> PyResult<()> {
    let app = conn.py().import("cleaner_route")?;
    let hooks = (app.getattr("forced_refusal")?, app.getattr("is_external")?);
    cleaner_check_delivery(
        conn,
        section,
        model,
        protected,
        hooks,
        &app.getattr("OCR_PRIVATE")?,
        &app.getattr("HTTPException")?,
    )
}

#[pyfunction]
fn cleaner_check_ocr(conn: &Obj<'_>, protected: bool) -> PyResult<()> {
    let py = conn.py();
    check_delivery(
        conn,
        &"ocr".into_bound_py_any(py)?,
        &"".into_bound_py_any(py)?,
        protected,
    )
}

#[pyfunction]
fn cleaner_check_forced(conn: &Obj<'_>, section: &Obj<'_>, model: &Obj<'_>) -> PyResult<()> {
    check_delivery(conn, section, model, false)
}

#[pyfunction]
fn cleaner_gateway_connection<'py>(base_url: &Obj<'py>) -> PyResult<Obj<'py>> {
    let py = base_url.py();
    cleaner_connection(
        &py.import("connections")?.getattr("Connection")?,
        &py.None().into_bound(py),
        base_url,
        true,
    )
}

#[pyfunction]
fn cleaner_service_config(py: Python<'_>) -> PyResult<Obj<'_>> {
    let app = py.import("cleaner_route")?;
    app.getattr("_replies")?
        .call_method1("config", (settings(py)?, app.getattr("UNSET")?))
}

#[pyfunction]
fn cleaner_service_target<'py>(
    conn: &Obj<'py>,
    path: &str,
    remote: &Obj<'py>,
    hold: &Obj<'py>,
) -> PyResult<(Obj<'py>, String, Obj<'py>)> {
    let app = conn.py().import("cleaner_route")?;
    let hooks = (app.getattr("_gateway")?, app.getattr("_headers")?);
    cleaner_request_target(
        &app.call_method0("_config")?,
        conn,
        app.getattr("AGENT_PATH")?.extract()?,
        path,
        remote,
        hold,
        hooks,
    )
}

#[pyfunction]
fn cleaner_response_refusal(response: &Obj<'_>) -> PyResult<Option<(String, String)>> {
    Ok(cleaner_refusal(
        &response
            .py()
            .import("upstream")?
            .call_method1("json_body", (response,))?,
    ))
}

#[pyfunction]
fn cleaner_response_words(response: &Obj<'_>) -> PyResult<String> {
    let py = response.py();
    let app = py.import("cleaner_route")?;
    let body = py
        .import("upstream")?
        .call_method1("json_body", (response,))?;
    cleaner_words(
        response.getattr("status_code")?.extract()?,
        &body,
        app.getattr("ROLE")?.extract()?,
        app.getattr("KEY_REFUSED")?.extract()?,
    )
}

#[pyfunction]
fn cleaner_provider_failure(response: &Obj<'_>, conn: &Obj<'_>) -> PyResult<String> {
    let py = response.py();
    let app = py.import("cleaner_route")?;
    cleaner_failure_words(
        response,
        conn,
        py.import("upstream")?.as_any(),
        app.getattr("ROLE")?.extract()?,
        app.getattr("KEY_REFUSED")?.extract()?,
    )
}

#[pyfunction]
fn cleaner_request_failed(e: &Obj<'_>, seconds: &Obj<'_>) -> PyResult<String> {
    let py = e.py();
    cleaner_network_error(
        e,
        seconds,
        py.import("httpx")?.as_any(),
        py.import("cleaner_route")?.getattr("DOWN")?.extract()?,
    )
}

#[pyfunction]
fn cleaner_unreachable<'py>(e: &Obj<'py>, conn: &Obj<'py>) -> PyResult<Obj<'py>> {
    let py = e.py();
    let reason = e.getattr("reason")?;
    if reason.eq("changed")? || reason.eq("token")? {
        return py
            .import("upstream")?
            .call_method1("refused_words", (e, conn));
    }
    py.import("cleaner_route")?.getattr("UNLISTED")
}

#[pyfunction]
fn cleaner_context_owner<'py>(resource: &str, item_id: &Obj<'py>) -> PyResult<Option<Obj<'py>>> {
    cleaner_route_owner(&db(item_id.py())?, resource, item_id)
}

#[pyfunction]
fn cleaner_request_value(remote: &str, rid: &str, conn: &Obj<'_>) -> PyResult<String> {
    let mut value = format!("{remote}/{rid}");
    if conn.getattr("shared")?.is_truthy()? {
        value.push('/');
        value.push_str(
            conn.py()
                .import("cleaner_route")?
                .getattr("SHARED_MARK")?
                .extract()?,
        );
    }
    Ok(value)
}

#[pyfunction]
fn cleaner_remove_context(conn: &Obj<'_>, resource: &Obj<'_>, item_id: &Obj<'_>) -> PyResult<()> {
    cleaner_forget_route(&db(conn.py())?, resource, item_id, &conn.getattr("id")?)
}

#[pyfunction]
fn cleaner_reject_key(base_url: &Obj<'_>, route: &Obj<'_>, token: &Obj<'_>) -> PyResult<usize> {
    let py = base_url.py();
    let app = py.import("cleaner_client")?;
    let invalid =
        (app.getattr("InvalidToken")?, py.get_type::<PyValueError>()).into_bound_py_any(py)?;
    let retry = (
        py.import("clock")?.getattr("NOW")?,
        app.getattr("REFUSED_SEC")?,
    );
    cleaner_rejected_key(
        &db(py)?,
        base_url,
        route,
        token,
        &py.import("security")?.getattr("decrypt")?,
        &invalid,
        retry,
    )
}

#[pyfunction]
fn cleaner_stalled(py: Python<'_>, user_id: i64) -> PyResult<List<'_>> {
    cleaner_stalled_by_owner(&db(py)?, user_id, &py.import("clock")?.call_method0("NOW")?)
}

#[pyfunction]
#[pyo3(signature=(user_id,item_id=None))]
fn cleaner_forget_ticket<'py>(user_id: &Obj<'py>, item_id: Option<Obj<'py>>) -> PyResult<()> {
    let py = user_id.py();
    cleaner_ticket_forget(
        py.import("cleaner_client")?.getattr("TICKETS")?.cast()?,
        user_id,
        &item_id.into_bound_py_any(py)?,
    )
}

#[pyfunction]
fn cleaner_active_account<'py>(uid: &Obj<'py>) -> PyResult<Obj<'py>> {
    cleaner_manual_active(&db(uid.py())?, uid)
}

fn oidc(py: Python<'_>) -> PyResult<Obj<'_>> {
    py.import("state")?.getattr("CFG")?.getattr("cleaner_oidc")
}

#[pyfunction]
fn cleaner_automatic_address(py: Python<'_>) -> PyResult<String> {
    let cfg = oidc(py)?;
    if !cfg.is_truthy()? {
        return Ok(String::new());
    }
    let parts = py
        .import("cleaner_manual")?
        .call_method1("urlsplit", (cfg.getattr("redirect_uri")?,))?;
    parts
        .call_method("_replace", (), Some(&obj!(py,"path"=>"")))?
        .call_method0("geturl")?
        .extract()
}

#[pyfunction]
fn cleaner_workspace_origin(py: Python<'_>) -> PyResult<Obj<'_>> {
    cleaner_workspace_address(
        &oidc(py)?,
        &py.import("cleaner_manual")?
            .call_method0("_automatic_address")?,
        &py.import("httpx")?.getattr("URL")?,
        &py.import("upstream")?.getattr("is_allowed")?,
    )
}

#[pyfunction]
fn cleaner_manual_token<'py>(request: &Obj<'py>, address: &Obj<'py>) -> PyResult<Obj<'py>> {
    let py = request.py();
    cleaner_studio_token(
        request,
        address,
        &py.import("cleaner_manual")?
            .call_method0("_automatic_address")?,
        &py.import("upstream")?.getattr("is_allowed")?,
        &py.import("cleaner_oidc")?.getattr("manual_access")?,
        &py.import("cleaner_client")?.getattr("refused")?,
    )
}

#[pyfunction]
fn cleaner_access_status<'py>(uid: &Obj<'py>) -> PyResult<Dict<'py>> {
    let py = uid.py();
    let app = py.import("cleaner_manual")?;
    cleaner_manual_info(
        &app.call_method1("_active", (uid,))?,
        app.call_method0("_automatic_address")?.extract()?,
        &py.import("upstream")?.getattr("is_allowed")?,
    )
}

#[pyfunction]
fn cleaner_manual_reference<'py>(uid: &Obj<'py>, chat_id: &Obj<'py>) -> PyResult<Obj<'py>> {
    cleaner_manual_context(&db(uid.py())?, uid, chat_id)
}

#[pyfunction]
fn cleaner_require_reference<'py>(uid: &Obj<'py>, chat_id: &Obj<'py>) -> PyResult<Obj<'py>> {
    let py = uid.py();
    let app = py.import("cleaner_manual")?;
    let row = app.call_method1("_reference", (uid, chat_id))?;
    if row.is_none() {
        let detail = obj!(py,"code"=>"missing","message"=>"Диалог не найден");
        return Err(PyErr::from_value(
            app.call_method1("HTTPException", (404, detail))?,
        ));
    }
    Ok(row)
}

#[pyfunction]
fn cleaner_manual_secret<'py>(row: &Obj<'py>) -> PyResult<Obj<'py>> {
    let py = row.py();
    match py
        .import("security")?
        .call_method1("decrypt", (row.get_item("token_enc")?,))
    {
        Err(err)
            if err.is_instance_of::<PyValueError>(py)
                || err.matches(py, &py.import("cleaner_manual")?.getattr("InvalidToken")?)? =>
        {
            Err(PyErr::from_value(
                py.import("cleaner_client")?
                    .call_method1("refused", ("Введите личный ключ Cleaner заново",))?,
            ))
        }
        result => result,
    }
}

#[pyfunction]
fn cleaner_require_credentials<'py>(request: &Obj<'py>, uid: &Obj<'py>) -> PyResult<Three<'py>> {
    let py = uid.py();
    let app = py.import("cleaner_manual")?;
    let hooks = (
        app.getattr("_studio_token")?,
        app.getattr("_active")?,
        app.getattr("_secret")?,
    );
    if let Some(credentials) = cleaner_manual_credentials(
        request,
        uid,
        &app.call_method0("_automatic_address")?,
        hooks,
    )? {
        return Ok(credentials);
    }
    Err(PyErr::from_value(
        py.import("cleaner_client")?.call_method1(
            "refused",
            ("Подключите ручную очистку Cleaner в настройках",),
        )?,
    ))
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(cleaner_recover_settings, m)?)?;
    m.add_function(wrap_pyfunction!(cleaner_current_settings, m)?)?;
    m.add_function(wrap_pyfunction!(cleaner_write_settings, m)?)?;
    m.add_function(wrap_pyfunction!(cleaner_visible_settings, m)?)?;
    m.add_function(wrap_pyfunction!(cleaner_configured, m)?)?;
    m.add_function(wrap_pyfunction!(cleaner_forced, m)?)?;
    m.add_function(wrap_pyfunction!(cleaner_web_only, m)?)?;
    m.add_function(wrap_pyfunction!(cleaner_web_allowed, m)?)?;
    m.add_function(wrap_pyfunction!(cleaner_external_url, m)?)?;
    m.add_function(wrap_pyfunction!(cleaner_external, m)?)?;
    m.add_function(wrap_pyfunction!(cleaner_routes, m)?)?;
    m.add_function(wrap_pyfunction!(cleaner_forced_refusal, m)?)?;
    m.add_function(wrap_pyfunction!(cleaner_dialog_routed, m)?)?;
    m.add_function(wrap_pyfunction!(cleaner_attachment_routed, m)?)?;
    m.add_function(wrap_pyfunction!(cleaner_check_ocr, m)?)?;
    m.add_function(wrap_pyfunction!(cleaner_check_forced, m)?)?;
    m.add_function(wrap_pyfunction!(cleaner_gateway_connection, m)?)?;
    m.add_function(wrap_pyfunction!(cleaner_service_config, m)?)?;
    m.add_function(wrap_pyfunction!(cleaner_service_target, m)?)?;
    m.add_function(wrap_pyfunction!(cleaner_response_refusal, m)?)?;
    m.add_function(wrap_pyfunction!(cleaner_response_words, m)?)?;
    m.add_function(wrap_pyfunction!(cleaner_provider_failure, m)?)?;
    m.add_function(wrap_pyfunction!(cleaner_request_failed, m)?)?;
    m.add_function(wrap_pyfunction!(cleaner_unreachable, m)?)?;
    m.add_function(wrap_pyfunction!(cleaner_context_owner, m)?)?;
    m.add_function(wrap_pyfunction!(cleaner_request_value, m)?)?;
    m.add_function(wrap_pyfunction!(cleaner_remove_context, m)?)?;
    m.add_function(wrap_pyfunction!(cleaner_reject_key, m)?)?;
    m.add_function(wrap_pyfunction!(cleaner_stalled, m)?)?;
    m.add_function(wrap_pyfunction!(cleaner_forget_ticket, m)?)?;
    m.add_function(wrap_pyfunction!(cleaner_active_account, m)?)?;
    m.add_function(wrap_pyfunction!(cleaner_automatic_address, m)?)?;
    m.add_function(wrap_pyfunction!(cleaner_workspace_origin, m)?)?;
    m.add_function(wrap_pyfunction!(cleaner_manual_token, m)?)?;
    m.add_function(wrap_pyfunction!(cleaner_access_status, m)?)?;
    m.add_function(wrap_pyfunction!(cleaner_manual_reference, m)?)?;
    m.add_function(wrap_pyfunction!(cleaner_require_reference, m)?)?;
    m.add_function(wrap_pyfunction!(cleaner_manual_secret, m)?)?;
    m.add_function(wrap_pyfunction!(cleaner_require_credentials, m)?)
}
