//! Параметры каталога и привязка. Завершение соединения остаётся в контекстном менеджере.
use crate::{
    agent_json::json_decode,
    directory_identity::{ldap_batches, ldap_filter, ldap_identities},
    directory_settings::{ldap_fields, ldap_public},
    gateway_settings::{ldap_environment, ldap_location_found, ldap_reuse},
    service_records::service_setting,
    sqlite::Obj,
};
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PySet, PyString};

type Dict<'py> = Bound<'py, PyDict>;
type Triple<'py> = (Obj<'py>, Obj<'py>, Obj<'py>);
type Control<'py> = (Obj<'py>, Obj<'py>);

#[pyfunction]
pub(super) fn directory_config<'py>(
    db: &Obj<'py>,
    environment: &Obj<'py>,
    decrypt: &Obj<'py>,
    invalid: &Obj<'py>,
) -> PyResult<(Dict<'py>, bool)> {
    let py = db.py();
    if !db.is_none() {
        let row = service_setting(db, &PyString::new(py, "ldap"))?;
        if !row.is_none() {
            let decoded = decrypt
                .call1((row.get_item(0)?,))
                .and_then(|data| json_decode(&data));
            return match decoded {
                Err(err) if err.matches(py, invalid)? || err.is_instance_of::<PyValueError>(py) => {
                    Ok((PyDict::new(py), true))
                }
                Err(err) => Err(err),
                Ok(value) => match value.cast_into::<PyDict>() {
                    Ok(config) => Ok((config, false)),
                    Err(_) => Ok((PyDict::new(py), true)),
                },
            };
        }
    }
    let field = |key: &str| environment.call_method1("get", (format!("STUDIO_LDAP_{key}"), ""));
    let (config, reenter) = ldap_environment(
        &field("URL")?,
        &field("BASE_DN")?,
        &field("GROUP_DN")?,
        &field("BIND_DN")?,
        &field("CA_PEM_B64")?,
    )?;
    config.set_item("bind_password", field("BIND_PASSWORD")?)?;
    Ok((config, reenter))
}

#[pyfunction]
pub(super) fn directory_view<'py>(config: &Dict<'py>, reenter: bool) -> PyResult<Dict<'py>> {
    // ldap_public перечисляет открытые поля явно.
    let set = config
        .call_method1("get", ("bind_password", ""))?
        .is_truthy()?;
    ldap_public(config, set, reenter)
}

#[pyfunction]
fn directory_prepare<'py>(body: &Obj<'py>, previous: (Dict<'py>, bool)) -> PyResult<Dict<'py>> {
    let py = body.py();
    let (old, reenter) = previous;
    let skip = PySet::new(py, ["admin_password", "bind_password"])?;
    let fields = body.call_method("model_dump", (), Some(&obj!(py,"exclude"=>skip)))?;
    let config = ldap_fields(fields.cast()?)?;
    let password = body.getattr("bind_password")?;
    if !password.is_none() {
        config.set_item("bind_password", password)?;
    } else if ldap_reuse(&config, &old, reenter)? {
        config.set_item(
            "bind_password",
            old.call_method1("get", ("bind_password", ""))?,
        )?;
    } else {
        config.set_item("bind_password", "")?;
    }
    Ok(config)
}

#[pyfunction]
fn directory_transport<'py>(
    cfg: &Obj<'py>,
    dn: &Obj<'py>,
    password: &Obj<'py>,
    timeout: i64,
    protocol: Triple<'py>,
    factories: Triple<'py>,
) -> PyResult<Obj<'py>> {
    let (verify, info, simple) = protocol;
    let (tls, server, connection) = factories;
    let py = cfg.py();
    let host = cfg.getattr("host")?;
    let context = tls.call(
        (),
        Some(&obj!(py,"validate"=>verify,"ca_certs_data"=>cfg.getattr("ca_pem")?,"sni"=>&host)),
    )?;
    let target=server.call((host,),Some(&obj!(py,"port"=>cfg.getattr("port")?,"use_ssl"=>cfg.getattr("ldaps")?,"tls"=>context,"get_info"=>info,"connect_timeout"=>timeout)))?;
    connection.call((target,),Some(&obj!(py,"user"=>dn,"password"=>password,"authentication"=>simple,"auto_referrals"=>false,"receive_timeout"=>timeout,"raise_exceptions"=>true)))
}

#[pyfunction]
fn directory_bind(conn: &Obj<'_>, ldaps: bool) -> PyResult<bool> {
    let options = obj!(conn.py(),"read_server_info"=>false);
    conn.call_method("open", (), Some(&options))?;
    if !ldaps
        && !conn
            .call_method("start_tls", (), Some(&options))?
            .is_truthy()?
    {
        return Ok(false);
    }
    conn.call_method("bind", (), Some(&options))?.is_truthy()
}

fn directory_query<'py>(
    timeout: i64,
    limit: usize,
    attr: &Obj<'py>,
    control: &Control<'py>,
) -> PyResult<Dict<'py>> {
    let py = attr.py();
    let controls = PyList::new(py, [control.0.call1((&control.1, true, py.None()))?])?;
    Ok(
        obj!(py,"attributes"=>PyList::new(py,[attr])?,"size_limit"=>limit,"time_limit"=>timeout,"controls"=>controls),
    )
}

#[pyfunction]
pub(super) fn directory_locations<'py>(
    conn: &Obj<'py>,
    cfg: &Obj<'py>,
    timeout: i64,
    scope: &Obj<'py>,
    attr: &Obj<'py>,
    control: Control<'py>,
) -> PyResult<bool> {
    for (field, selector) in [
        ("base", "(objectClass=*)"),
        ("group", "(objectClass=group)"),
    ] {
        let options = directory_query(timeout, 1, attr, &control)?;
        options.set_item("search_scope", scope)?;
        conn.call_method("search", (cfg.getattr(field)?, selector), Some(&options))?;
        if !ldap_location_found(&conn.getattr("result")?, &conn.getattr("response")?)? {
            return Ok(false);
        }
    }
    Ok(true)
}

#[pyfunction]
pub(super) fn directory_find<'py>(
    conn: &Obj<'py>,
    cfg: &Obj<'py>,
    selector: &str,
    limit: usize,
    timeout: i64,
    control: Control<'py>,
) -> PyResult<Option<Bound<'py, PySet>>> {
    let py = conn.py();
    let filter = ldap_filter(cfg.getattr("group")?.extract()?, selector);
    let options = directory_query(timeout, limit, &PyString::new(py, "objectGUID"), &control)?;
    conn.call_method("search", (cfg.getattr("base")?, filter), Some(&options))?;
    if !conn.getattr("result")?.get_item("result")?.eq(0)? {
        return Ok(None);
    }
    match ldap_identities(&conn.getattr("response")?) {
        Ok(values) => Ok(Some(values)),
        Err(err) if err.is_instance_of::<PyValueError>(py) => Ok(None),
        Err(err) => Err(err),
    }
}

#[pyfunction]
pub(super) fn directory_eligible<'py>(
    conn: &Obj<'py>,
    cfg: &Obj<'py>,
    guids: Vec<String>,
    search: &Obj<'py>,
) -> PyResult<Bound<'py, PySet>> {
    let allowed = PySet::empty(conn.py())?;
    for (selector, size) in ldap_batches(conn.py(), guids)? {
        allowed.call_method1("update", (search.call1((conn, cfg, selector, size))?,))?;
    }
    Ok(allowed)
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(directory_config, m)?)?;
    m.add_function(wrap_pyfunction!(directory_view, m)?)?;
    m.add_function(wrap_pyfunction!(directory_prepare, m)?)?;
    m.add_function(wrap_pyfunction!(directory_transport, m)?)?;
    m.add_function(wrap_pyfunction!(directory_bind, m)?)?;
    m.add_function(wrap_pyfunction!(directory_locations, m)?)?;
    m.add_function(wrap_pyfunction!(directory_find, m)?)?;
    m.add_function(wrap_pyfunction!(directory_eligible, m)?)?;
    Ok(())
}
