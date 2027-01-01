//! Параметры каталога и почты, работа внутри открытых подключений.
//! Каналы ldap3 и smtplib закрываются теми же контекстами и при исключении.
use super::{Dict, db, reject};
use crate::{
    account_actions::directory_enabled_accounts,
    account_requirements::{directory_identity_lookup, directory_settings_active},
    agent_json::default_json,
    async_task::{Task, Value},
    directory_access::{
        directory_config, directory_eligible, directory_find, directory_locations, directory_view,
    },
    directory_identity::{ldap_connection, ldap_guid_filter},
    mail_forms::smtp_public,
    mail_workflow::{smtp_configured, smtp_message},
    request_state::scope,
    service_inputs::{
        smtp_delivery_status, smtp_env_fields, smtp_prepare_settings, smtp_read_settings,
        smtp_record_delivery, smtp_save_settings,
    },
    sqlite::Obj,
};
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyList, PySet};

fn ldap(py: Python<'_>) -> PyResult<Bound<'_, PyModule>> {
    py.import("ldap_auth")
}
fn smtp(py: Python<'_>) -> PyResult<Bound<'_, PyModule>> {
    py.import("account_mail")
}
fn env(py: Python<'_>) -> PyResult<Obj<'_>> {
    py.import("os")?.getattr("environ")
}

#[pyfunction]
fn ldap_configuration(py: Python<'_>) -> PyResult<(Dict<'_>, bool)> {
    directory_config(
        &db(py)?,
        &env(py)?,
        &py.import("security")?.getattr("decrypt")?,
        &ldap(py)?.getattr("InvalidToken")?,
    )
}

#[pyfunction]
fn ldap_public_settings(py: Python<'_>) -> PyResult<Dict<'_>> {
    let (config, reenter) = ldap_configuration(py)?;
    directory_view(&config, reenter)
}

#[pyfunction]
fn ldap_client_settings<'py>(config: &Dict<'py>) -> PyResult<Obj<'py>> {
    ldap_connection(config, &ldap(config.py())?.getattr("Settings")?)
}

#[pyfunction]
fn ldap_active_settings(py: Python<'_>) -> PyResult<Obj<'_>> {
    let m = ldap(py)?;
    let (config, reenter) = ldap_configuration(py)?;
    directory_settings_active(
        (config.into_any(), reenter),
        &m.getattr("_connection_settings")?,
        &m.getattr("Unavailable")?,
    )
}

#[pyfunction]
fn ldap_configured(py: Python<'_>) -> PyResult<bool> {
    let m = ldap(py)?;
    match m.call_method0("settings") {
        Ok(_) => Ok(true),
        Err(e) if e.is_instance(py, &m.getattr("Unavailable")?) => Ok(false),
        Err(e) => Err(e),
    }
}

fn service<'py, T>(
    cfg: &Obj<'py>,
    call: impl FnOnce(&Bound<'py, PyModule>, Obj<'py>) -> PyResult<T>,
) -> PyResult<T> {
    let m = ldap(cfg.py())?;
    scope(&m.call_method1("_service", (cfg,))?, |conn| call(&m, conn))
}

#[pyfunction]
fn ldap_check_service(config: &Obj<'_>) -> PyResult<()> {
    let cfg = ldap(config.py())?.call_method1("_connection_settings", (config,))?;
    service(&cfg, |m, conn| {
        if !directory_locations(
            &conn,
            &cfg,
            m.getattr("NETWORK_SEC")?.extract()?,
            &m.getattr("BASE")?,
            &m.getattr("NO_ATTRIBUTES")?,
            (m.getattr("build_control")?, m.getattr("DOMAIN_SCOPE")?),
        )? {
            return Err(PyErr::from_value(m.call_method0("Unavailable")?));
        }
        Ok(())
    })
}

#[pyfunction]
fn ldap_search<'py>(
    conn: &Obj<'py>,
    cfg: &Obj<'py>,
    selector: &str,
    limit: usize,
) -> PyResult<Bound<'py, PySet>> {
    let m = ldap(conn.py())?;
    match directory_find(
        conn,
        cfg,
        selector,
        limit,
        m.getattr("NETWORK_SEC")?.extract()?,
        (m.getattr("build_control")?, m.getattr("DOMAIN_SCOPE")?),
    )? {
        Some(found) => Ok(found),
        None => Err(PyErr::from_value(m.call_method0("Unavailable")?)),
    }
}

#[pyfunction]
fn ldap_find_user<'py>(cfg: &Obj<'py>, login: &str) -> PyResult<Option<Obj<'py>>> {
    service(cfg, |m, conn| {
        directory_identity_lookup(&conn, cfg, login, &m.getattr("_search")?)
    })
}

#[pyfunction]
fn ldap_find_guid<'py>(cfg: &Obj<'py>, guid: &str) -> PyResult<Obj<'py>> {
    service(cfg, |m, conn| {
        m.call_method1("_search", (conn, cfg, ldap_guid_filter(cfg.py(), guid)?, 1))
    })
}

#[pyfunction]
fn ldap_verify_bind(cfg: &Obj<'_>, identity: &Obj<'_>, password: &Obj<'_>) -> PyResult<()> {
    scope(
        &ldap(cfg.py())?.call_method1("_connection", (cfg, identity, password))?,
        |_| Ok(()),
    )
}

#[pyfunction]
fn ldap_eligible<'py>(cfg: &Obj<'py>, guids: Vec<String>) -> PyResult<Bound<'py, PySet>> {
    service(cfg, |m, conn| {
        directory_eligible(&conn, cfg, guids, &m.getattr("_search")?)
    })
}

#[pyfunction]
fn ldap_linked_accounts(py: Python<'_>) -> PyResult<Obj<'_>> {
    directory_enabled_accounts(&db(py)?)
}

#[pyfunction]
fn ldap_save_config(config: Value) -> Task {
    Task::new(move |io| async move {
        io.wait(|py| {
            let m = ldap(py)?;
            let config = config.bind(py);
            let users = if config.get_item("enabled")?.is_truthy()? {
                PyList::empty(py).into_any()
            } else {
                m.call_method0("linked_active")?
            };
            m.call_method1("_apply_revocation", (users, seal_service_settings(config)?))
        })
        .await?;
        Python::attach(|py| ldap(py)?.call_method0("public_settings").map(Bound::unbind))
    })
}

#[pyfunction]
fn smtp_current_environment(py: Python<'_>) -> PyResult<Dict<'_>> {
    smtp_env_fields(
        &env(py)?,
        &smtp(py)?.getattr("SMTPMode")?.getattr("STARTTLS")?,
    )
}

#[pyfunction]
fn smtp_current_settings(py: Python<'_>) -> PyResult<Obj<'_>> {
    let m = smtp(py)?;
    let (config, reenter) = smtp_read_settings(
        &db(py)?,
        &m.getattr("_environment")?,
        &py.import("security")?.getattr("decrypt")?,
        &m.getattr("InvalidToken")?,
    )?;
    if reenter {
        m.getattr("log")?.call_method1(
            "warning",
            ("smtp settings: not decryptable with the current data key",),
        )?;
    }
    Ok(config)
}

#[pyfunction]
fn smtp_public_settings(py: Python<'_>) -> PyResult<Dict<'_>> {
    let m = smtp(py)?;
    let cfg = m.call_method0("settings")?;
    smtp_public(
        cfg.cast()?,
        cfg.call_method1("get", ("password",))?.is_truthy()?,
        &m.call_method1("delivery_status", (&cfg,))?,
    )
}

#[pyfunction]
fn smtp_status_for<'py>(config: &Obj<'py>) -> PyResult<Dict<'py>> {
    smtp_delivery_status(
        &db(config.py())?,
        config,
        &smtp(config.py())?.getattr("configured")?,
    )
}

#[pyfunction]
fn smtp_note_delivery(config: &Obj<'_>, code: &str) -> PyResult<()> {
    let py = config.py();
    let m = smtp(py)?;
    match smtp_record_delivery(
        &db(py)?,
        config,
        code,
        &m.getattr("settings")?,
        &py.import("clock")?.getattr("NOW")?,
    ) {
        Err(e) if e.is_instance(py, &py.import("sqlite3")?.getattr("Error")?) => {
            m.getattr("log")?.call_method1(
                "warning",
                ("account email: could not record delivery status",),
            )?;
            Ok(())
        }
        result => result,
    }
}

#[pyfunction]
fn smtp_candidate<'py>(body: &Obj<'py>) -> PyResult<Dict<'py>> {
    let py = body.py();
    match smtp_prepare_settings(body) {
        Err(e) if e.is_instance_of::<PyValueError>(py) => {
            let message = if e.value(py).str()?.eq("control") {
                "Поля SMTP не должны содержать управляющие символы"
            } else {
                "Проверьте сервер SMTP, IP и адрес отправителя"
            };
            reject(py, 422, "smtp", message)
        }
        result => result,
    }
}

#[pyfunction]
fn seal_service_settings<'py>(config: &Obj<'py>) -> PyResult<Obj<'py>> {
    config
        .py()
        .import("security")?
        .call_method1("encrypt", (default_json(config)?,))
}

#[pyfunction]
fn smtp_update_settings<'py>(config: &Dict<'py>, previous: &Dict<'py>) -> PyResult<Obj<'py>> {
    let py = config.py();
    let m = smtp(py)?;
    if !smtp_save_settings(&db(py)?, config, previous, &m.getattr("_seal")?)? {
        return reject(
            py,
            422,
            "smtp_password",
            "Для другого адреса или режима TLS введите пароль SMTP заново или удалите его",
        );
    }
    m.call_method0("public_settings")
}

#[pyfunction(signature=(recipient,subject,body,config=None))]
fn smtp_send_message(
    recipient: &Obj<'_>,
    subject: &Obj<'_>,
    body: &Obj<'_>,
    config: Option<Obj<'_>>,
) -> PyResult<()> {
    let m = smtp(recipient.py())?;
    let cfg = match config {
        Some(c) => c,
        None => m.call_method0("_environment")?,
    };
    let message = smtp_message(
        &cfg,
        &m.getattr("SMTPMode")?,
        &m.getattr("EmailMessage")?,
        recipient,
        subject,
        body,
    )?;
    scope(&m.call_method1("_connection", (cfg,))?, |client| {
        client.call_method1("send_message", (message,)).map(drop)
    })
}

#[pyfunction]
fn smtp_is_configured(config: &Obj<'_>) -> PyResult<bool> {
    smtp_configured(config, &smtp(config.py())?.getattr("SMTPMode")?)
}

#[pyfunction]
fn smtp_probe_connection(config: &Obj<'_>) -> PyResult<()> {
    scope(
        &smtp(config.py())?.call_method1("_connection", (config,))?,
        |_| Ok(()),
    )
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    functions!(
        m,
        ldap_configuration,
        ldap_public_settings,
        ldap_client_settings,
        ldap_active_settings,
        ldap_configured,
        ldap_check_service,
        ldap_search,
        ldap_find_user,
        ldap_find_guid,
        ldap_verify_bind,
        ldap_eligible,
        ldap_linked_accounts,
        ldap_save_config,
        smtp_current_environment,
        smtp_current_settings,
        smtp_public_settings,
        smtp_status_for,
        smtp_note_delivery,
        smtp_candidate,
        seal_service_settings,
        smtp_update_settings,
        smtp_send_message,
        smtp_is_configured,
        smtp_probe_connection
    )
}
