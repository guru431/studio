//! Значения атрибутов Active Directory и параметры обмена Cleaner.
//! Запросы, криптографическая проверка и однократное погашение выполняются сервером.
use crate::agent_json::{json_bytes, json_decode};
use crate::server_fields::quoted;
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyBytes, PyDict, PyList, PySet, PyString};
use std::fmt::Write;
type Value<'py> = Bound<'py, PyAny>;
type Dict<'py> = Bound<'py, PyDict>;

#[pyfunction]
pub(super) fn ldap_connection<'py>(
    config: &Dict<'py>,
    factory: &Value<'py>,
) -> PyResult<Value<'py>> {
    let py = config.py();
    let get = |key: &str| config.as_any().call_method1("get", (key, ""));
    let (base, group, dn) = (get("base")?, get("group")?, get("bind_dn")?);
    let (host, port, tls) = crate::directory_settings::ldap_endpoint(
        py,
        get("url")?.extract()?,
        base.extract()?,
        group.extract()?,
        dn.extract()?,
    )?;
    let password = get("bind_password")?;
    if !password.is_truthy()? {
        return Err(PyValueError::new_err(()));
    }
    let ca = get("ca_pem")?;
    factory.call1((
        host,
        port,
        tls,
        base,
        group,
        dn,
        password,
        ca.is_truthy()?.then_some(ca),
    ))
}

// RFC 4515. Не экранируем весь фильтр, только вставляемые значения.
fn filter_value(value: &str) -> String {
    let mut out = String::with_capacity(value.len());
    for c in value.chars() {
        match c {
            '\\' | '*' | '(' | ')' | '\0' => write!(out, "\\{:02x}", c as u32).unwrap(),
            _ => out.push(c),
        }
    }
    out
}

#[pyfunction]
pub(super) fn ldap_filter(group: &str, selector: &str) -> String {
    format!(
        "(&(objectCategory=person)(objectClass=user)(!(userAccountControl:1.2.840.113556.1.4.803:=2))\
        (memberOf:1.2.840.113556.1.4.1941:={}){selector})",
        filter_value(group)
    )
}

#[pyfunction]
pub(super) fn ldap_login(login: &str) -> String {
    let attr = if login.contains('@') {
        "userPrincipalName"
    } else {
        "sAMAccountName"
    };
    format!("({attr}={})", filter_value(login))
}

fn swap_guid(data: &mut [u8; 16]) {
    data[..4].reverse();
    data[4..6].reverse();
    data[6..8].reverse();
}

#[pyfunction]
pub(super) fn ldap_guid_filter(py: Python<'_>, guid: &str) -> PyResult<String> {
    // UUID в базе канонический. Для прочих записей сохраняем синтаксис uuid.UUID.
    let mut data = [0u8; 16];
    if guid.len() == 36
        && guid.is_ascii()
        && [8, 13, 18, 23].iter().all(|i| guid.as_bytes()[*i] == b'-')
        && guid.bytes().filter(u8::is_ascii_hexdigit).count() == 32
    {
        for (i, pair) in guid.replace('-', "").as_bytes().chunks_exact(2).enumerate() {
            let hex = |c: u8| (c as char).to_digit(16).unwrap() as u8;
            data[i] = hex(pair[0]) * 16 + hex(pair[1]);
        }
        swap_guid(&mut data);
    } else {
        data = py
            .import("uuid")?
            .getattr("UUID")?
            .call1((guid,))?
            .getattr("bytes_le")?
            .extract()?;
    }
    let mut result = String::from("(objectGUID=");
    for b in data {
        write!(result, "\\{b:02x}").unwrap();
    }
    result.push(')');
    Ok(result)
}

#[pyfunction]
pub(super) fn ldap_batches(py: Python<'_>, guids: Vec<String>) -> PyResult<Vec<(String, usize)>> {
    guids
        .chunks(100)
        .map(|batch| {
            let mut query = String::from("(|");
            for guid in batch {
                query += &ldap_guid_filter(py, guid)?;
            }
            query.push(')');
            Ok((query, batch.len()))
        })
        .collect()
}

#[pyfunction]
pub(super) fn ldap_identities<'py>(entries: &Value<'py>) -> PyResult<Bound<'py, PySet>> {
    let invalid = || PyValueError::new_err(());
    let result = PySet::empty(entries.py())?;
    for entry in entries.try_iter()? {
        let entry = entry?;
        let values =
            crate::schema::at(&entry, &["raw_attributes", "objectGUID"]).ok_or_else(invalid)?;
        if !entry.get_item("type")?.eq("searchResEntry")? || values.len()? != 1 {
            return Err(invalid());
        }
        let raw = values.get_item(0)?;
        let mut data: [u8; 16] = raw
            .cast::<PyBytes>()
            .map_err(|_| invalid())?
            .as_bytes()
            .try_into()
            .map_err(|_| invalid())?;
        swap_guid(&mut data);
        let mut guid = String::with_capacity(36);
        for (i, b) in data.into_iter().enumerate() {
            if matches!(i, 4 | 6 | 8 | 10) {
                guid.push('-');
            }
            write!(guid, "{b:02x}").unwrap();
        }
        result.add(guid)?;
    }
    Ok(result)
}

#[pyfunction]
pub(super) fn ldap_removed<'py>(
    rows: &Value<'py>,
    allowed: &Value<'py>,
) -> PyResult<Bound<'py, PyList>> {
    let result = PyList::empty(rows.py());
    for row in rows.try_iter()? {
        let row = row?;
        if !allowed.contains(row.get_item("ldap_guid")?)? {
            result.append(row)?;
        }
    }
    Ok(result)
}

#[pyfunction]
pub(super) fn oidc_basic<'py>(
    headers: &Bound<'py, PyList>,
) -> PyResult<Option<Bound<'py, PyBytes>>> {
    if headers.len() != 1 {
        return Ok(None);
    }
    let header = headers.get_item(0)?;
    if header.len()? > 384 {
        return Ok(None);
    }
    let Some((scheme, raw)) = header
        .extract::<&str>()
        .ok()
        .map(|s| s.split_once(' ').unwrap_or((s, "")))
    else {
        return Ok(None);
    };
    if !scheme.eq_ignore_ascii_case("basic") {
        return Ok(None);
    }
    match crate::binary::base64_data(PyString::new(headers.py(), raw).as_any()) {
        Ok(value) => Ok(Some(value)),
        Err(err) if err.is_instance_of::<PyValueError>(headers.py()) => Ok(None),
        Err(err) => Err(err),
    }
}

#[pyfunction]
pub(super) fn oidc_continuation<'py>(cfg: &Value<'py>, flow: &Value<'py>) -> PyResult<Value<'py>> {
    let fields = (
        "cleaner-oidc",
        cfg.getattr("issuer")?,
        cfg.getattr("redirect_uri")?,
        flow.getattr("state")?,
        flow.getattr("nonce")?,
        flow.getattr("challenge")?,
    )
        .into_pyobject(cfg.py())?;
    Ok(json_bytes(&fields, true, false, None, true)?.into_any())
}

#[pyfunction]
pub(super) fn oidc_pending<'py>(
    cfg: &Value<'py>,
    plaintext: &Value<'py>,
    flow: &Value<'py>,
) -> PyResult<Option<Value<'py>>> {
    let values = json_decode(plaintext)?;
    let fields = values
        .cast::<PyList>()
        .map_err(|_| PyValueError::new_err(()))?;
    if fields.len() != 6 {
        return Err(PyValueError::new_err(()));
    }
    if !fields.get_item(0)?.eq("cleaner-oidc")?
        || !fields.get_item(1)?.eq(cfg.getattr("issuer")?)?
        || !fields.get_item(2)?.eq(cfg.getattr("redirect_uri")?)?
    {
        return Ok(None);
    }
    flow.call1((
        fields.get_item(3)?,
        fields.get_item(4)?,
        fields.get_item(5)?,
    ))
    .map(Some)
}

#[pyfunction]
fn oidc_return(redirect: &str, state: &str, params: &Dict<'_>, resumed: bool) -> PyResult<String> {
    let mut location = format!("{redirect}?");
    let fields = params.copy()?;
    fields.set_item("state", state)?;
    for (i, (k, v)) in fields.iter().enumerate() {
        if i > 0 {
            location.push('&');
        }
        location += &quoted(k.extract()?, false);
        location.push('=');
        location += &quoted(v.extract()?, false);
    }
    if !resumed {
        return Ok(location);
    }
    let mut target = String::new();
    crate::selection::escape(&mut target, &location, false);
    Ok(format!(
        r#"<!doctype html><html lang="ru"><meta charset="utf-8"><title>Cleaner</title><meta http-equiv="refresh" content="0;url={target}"><p><a href="{target}">Перейти в Cleaner</a></p></html>"#
    ))
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(ldap_connection, m)?)?;
    m.add_function(wrap_pyfunction!(ldap_filter, m)?)?;
    m.add_function(wrap_pyfunction!(ldap_login, m)?)?;
    m.add_function(wrap_pyfunction!(ldap_guid_filter, m)?)?;
    m.add_function(wrap_pyfunction!(ldap_batches, m)?)?;
    m.add_function(wrap_pyfunction!(ldap_identities, m)?)?;
    m.add_function(wrap_pyfunction!(ldap_removed, m)?)?;
    m.add_function(wrap_pyfunction!(oidc_basic, m)?)?;
    m.add_function(wrap_pyfunction!(oidc_continuation, m)?)?;
    m.add_function(wrap_pyfunction!(oidc_pending, m)?)?;
    m.add_function(wrap_pyfunction!(oidc_return, m)?)?;
    Ok(())
}
