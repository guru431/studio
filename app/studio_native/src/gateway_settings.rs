//! Подготовка адресов исходящих запросов, параметры LDAP и профили моделей.
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PyTuple};
type Value<'py> = Bound<'py, PyAny>;
type Dict<'py> = Bound<'py, PyDict>;
type List<'py> = Bound<'py, PyList>;
type Tuple<'py> = Bound<'py, PyTuple>;
use crate::binary::base64_data;
use crate::endpoints::{endpoint_key, endpoint_named, host_header};
use crate::providers::profile_values;
use crate::text::trim;
use pyo3::exceptions::PyValueError;
use pyo3::types::PyString;

#[pyfunction]
pub(super) fn gateway_allowed(
    parsed: &Value<'_>,
    ports: &Dict<'_>,
    allowlist: &Value<'_>,
) -> PyResult<bool> {
    if parsed.is_none() {
        return Ok(false);
    }
    let Some(entry) = endpoint_key(parsed, ports)? else {
        return Ok(false);
    };
    Ok(allowlist.call0()?.contains(entry)?
        && (parsed.getattr("scheme")?.eq("https")?
            || !endpoint_named(parsed.getattr("host")?.extract()?)))
}

#[pyfunction]
pub(super) fn gateway_same_origin(
    base: &Value<'_>,
    parsed: &Value<'_>,
    ports: &Dict<'_>,
) -> PyResult<bool> {
    if base.is_none() || parsed.is_none() {
        return Ok(false);
    }
    let scheme = base.getattr("scheme")?;
    if !parsed.getattr("scheme")?.eq(&scheme)?
        || !parsed.getattr("host")?.eq(base.getattr("host")?)?
    {
        return Ok(false);
    }
    let default = ports.call_method1("get", (scheme,))?;
    // httpx может разобрать порт за пределами u16. Допустимость проверит список адресов.
    let left = base.getattr("port")?;
    let right = parsed.getattr("port")?;
    let left = if left.is_truthy()? { &left } else { &default };
    let right = if right.is_truthy()? { &right } else { &default };
    left.eq(right)
}

fn copy_map<'py>(options: &Dict<'py>, key: &str) -> PyResult<Dict<'py>> {
    let py = options.py();
    if let Some(fields) = options.get_item(key)? {
        if fields.is_truthy()? {
            return Ok(py.get_type::<PyDict>().call1((fields,))?.cast_into()?);
        }
    }
    Ok(PyDict::new(py))
}

#[pyfunction]
pub(super) fn gateway_options<'py>(
    parsed: &Value<'py>,
    options: &Dict<'py>,
    ports: &Dict<'py>,
) -> PyResult<(bool, Dict<'py>)> {
    let headers = copy_map(options, "headers")?;
    let result = options.copy()?;
    let named = endpoint_named(parsed.getattr("host")?.extract()?);
    if named {
        headers.set_item("Host", host_header(parsed, ports)?)?;
        let extensions = copy_map(options, "extensions")?;
        extensions.set_item(
            "sni_hostname",
            parsed
                .getattr("raw_host")?
                .call_method1("decode", ("ascii",))?,
        )?;
        result.set_item("extensions", extensions)?;
    }
    result.set_item("headers", headers)?;
    result.set_item("follow_redirects", false)?;
    Ok((named, result))
}

#[pyfunction]
pub(super) fn gateway_addresses<'py>(infos: &Value<'py>) -> PyResult<List<'py>> {
    let found = PyDict::new(infos.py());
    for info in infos.try_iter()? {
        found.set_item(info?.get_item(4)?.get_item(0)?, infos.py().None())?;
    }
    Ok(found.keys())
}

#[pyfunction]
fn profile_text<'py>(value: &Bound<'py, PyString>) -> PyResult<Bound<'py, PyString>> {
    if value.to_str().is_ok_and(|s| !s.contains('\0')) {
        Ok(value.clone())
    } else {
        Err(PyValueError::new_err("недопустимые знаки"))
    }
}

#[pyfunction]
pub(super) fn profile_write<'py>(
    cid: &Value<'py>,
    data: &Value<'py>,
    now: &Value<'py>,
) -> PyResult<(&'static str, Tuple<'py>)> {
    let Some(fields) = profile_values(data)? else {
        return Ok((
            "DELETE FROM connection_profiles WHERE connection_id = ?",
            (cid,).into_pyobject(cid.py())?,
        ));
    };
    let mut args = vec![cid.clone()];
    args.extend(fields.iter());
    args.push(now.call0()?);
    Ok((
        "INSERT INTO connection_profiles(connection_id, system_text, params, suggestions, model_params, updated) \
        VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT(connection_id) DO UPDATE SET system_text = excluded.system_text, \
        params = excluded.params, suggestions = excluded.suggestions, model_params = excluded.model_params, \
        updated = excluded.updated",
        PyTuple::new(cid.py(), args)?,
    ))
}

#[pyfunction]
pub(super) fn ldap_environment<'py>(
    address: &Value<'py>,
    base: &Value<'py>,
    group: &Value<'py>,
    bind: &Value<'py>,
    ca: &Value<'py>,
) -> PyResult<(Dict<'py>, bool)> {
    let py = ca.py();
    let result = obj!(py,"url"=>address,"base"=>base,"group"=>group,"bind_dn"=>bind,"enabled"=>address.is_truthy()?);
    let bytes = match base64_data(ca) {
        Ok(bytes) => bytes,
        Err(e) if e.is_instance_of::<PyValueError>(py) => return Ok((result, true)),
        Err(e) => return Err(e),
    };
    if !bytes.as_bytes().is_ascii() {
        return Ok((result, true));
    }
    result.set_item("ca_pem", trim(std::str::from_utf8(bytes.as_bytes())?))?;
    Ok((result, false))
}

#[pyfunction]
pub(super) fn ldap_reuse(config: &Value<'_>, old: &Dict<'_>, reenter: bool) -> PyResult<bool> {
    if reenter {
        return Ok(false);
    }
    for key in ["url", "bind_dn", "ca_pem"] {
        if !config
            .get_item(key)?
            .eq(old.call_method1("get", (key, ""))?)?
        {
            return Ok(false);
        }
    }
    Ok(true)
}

#[pyfunction]
pub(super) fn ldap_location_found(result: &Value<'_>, entries: &Value<'_>) -> PyResult<bool> {
    Ok(result.get_item("result")?.eq(0)?
        && entries.len()? == 1
        && entries
            .get_item(0)?
            .get_item("type")?
            .eq("searchResEntry")?)
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(gateway_allowed, m)?)?;
    m.add_function(wrap_pyfunction!(gateway_same_origin, m)?)?;
    m.add_function(wrap_pyfunction!(gateway_options, m)?)?;
    m.add_function(wrap_pyfunction!(gateway_addresses, m)?)?;
    m.add_function(wrap_pyfunction!(profile_text, m)?)?;
    m.add_function(wrap_pyfunction!(profile_write, m)?)?;
    m.add_function(wrap_pyfunction!(ldap_environment, m)?)?;
    m.add_function(wrap_pyfunction!(ldap_reuse, m)?)?;
    m.add_function(wrap_pyfunction!(ldap_location_found, m)?)?;
    Ok(())
}
