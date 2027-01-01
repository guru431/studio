//! Параметры службы, формат записей паролей, состояние адреса сайта и устройства.
use crate::{
    agent_json::{json_bytes, json_decode},
    directory_settings::https_error,
    service_inputs::{service_config_fields, service_oidc_fields},
    service_records::service_setting,
    session_store::session_remember,
    sqlite::Obj,
};
use base64::{Engine, engine::general_purpose::STANDARD};
use pyo3::exceptions::{PyRuntimeError, PyTypeError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{PyBytes, PyDict, PyInt};
use std::path::PathBuf;

type Dict<'py> = Bound<'py, PyDict>;
type Crypto<'py> = (Obj<'py>, Obj<'py>, Obj<'py>, Obj<'py>);

#[pyfunction]
pub(super) fn service_oidc_config<'py>(
    env: &Obj<'py>,
    names: (&str, &str, &str),
    origin: &str,
    split: &Obj<'py>,
    create: &Obj<'py>,
    crypto: Crypto<'py>,
) -> PyResult<Option<Obj<'py>>> {
    let py = env.py();
    let Some(fields) = service_oidc_fields(env, names, origin, split)? else {
        return Ok(None);
    };
    let (decode, load, unsupported, rsa) = crypto;
    let read = || -> PyResult<Obj<'py>> {
        let decoded = decode.call((fields.get_item(3)?,), Some(&obj!(py,"validate"=>true)))?;
        load.call((decoded,), Some(&obj!(py,"password"=>py.None())))
    };
    let key = match read() {
        Ok(key) => key,
        Err(err)
            if err.is_instance_of::<PyValueError>(py)
                || err.is_instance_of::<PyTypeError>(py)
                || err.matches(py, unsupported)? =>
        {
            return Err(PyRuntimeError::new_err(
                "STUDIO_CLEANER_OIDC_SIGNING_KEY — нужен PEM RSA в Base64",
            ));
        }
        Err(err) => return Err(err),
    };
    if !key.is_instance(&rsa)?
        || !matches!(
            key.getattr("key_size")?.extract::<usize>()?,
            2048 | 3072 | 4096
        )
    {
        return Err(PyRuntimeError::new_err(
            "STUDIO_CLEANER_OIDC_SIGNING_KEY — нужен ключ RSA 2048, 3072 или 4096 бит",
        ));
    }
    create
        .call1((
            fields.get_item(0)?,
            fields.get_item(1)?,
            fields.get_item(2)?,
            key,
        ))
        .map(Some)
}

#[pyfunction]
pub(super) fn service_configuration<'py>(
    env: &Obj<'py>,
    required: Vec<String>,
    validate: &Obj<'py>,
    path: &Obj<'py>,
    config: &Obj<'py>,
    oidc: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    let fields = service_config_fields(
        env,
        required,
        validate,
        path,
        &config.getattr("hairpin_ip")?,
    )?;
    fields.set_item(
        "cleaner_oidc",
        oidc.call1((fields.as_any().get_item("origin")?,))?,
    )?;
    config.call((), Some(&fields))
}

// Вычисление scrypt и сравнение сохраняют существующие параметры и реализации.
// Rust отвечает за сериализацию и разбор старых записей, включая обновление стоимости.
#[pyfunction]
fn service_password_record(
    password: &Obj<'_>,
    cost: (u64, u64, u64),
    salt: &Bound<'_, PyBytes>,
    scrypt: &Obj<'_>,
) -> PyResult<String> {
    let (n, r, p) = cost;
    let encoded = STANDARD.encode(salt.as_bytes());
    let hash = scrypt.call1((password, salt, n, r, p))?;
    let result = STANDARD.encode(hash.cast::<PyBytes>()?.as_bytes());
    Ok(format!("scrypt${n}${r}${p}${encoded}${result}"))
}

#[pyfunction]
fn service_password_upgrade(py: Python<'_>, stored: &str, minimum: u64) -> PyResult<bool> {
    let mut fields = stored.split('$');
    let algo = fields.next();
    let Some(n) = fields.next() else {
        return Err(PyValueError::new_err(
            "not enough values to unpack (expected at least 2, got 1)",
        ));
    };
    Ok(algo == Some("scrypt") && py.get_type::<PyInt>().call1((n,))?.lt(minimum)?)
}

#[pyfunction]
fn service_password_matches<'py>(
    password: &Obj<'py>,
    stored: &Obj<'py>,
    scrypt: &Obj<'py>,
    compare: &Obj<'py>,
    decode: &Obj<'py>,
) -> PyResult<bool> {
    let py = password.py();
    let verify = || -> PyResult<bool> {
        let record = stored.extract::<&str>()?;
        let mut fields = record.split('$');
        if fields.next() != Some("scrypt") {
            return Ok(false);
        }
        let (Some(n), Some(r), Some(p), Some(salt), Some(want), None) = (
            fields.next(),
            fields.next(),
            fields.next(),
            fields.next(),
            fields.next(),
            fields.next(),
        ) else {
            return Ok(false);
        };
        let integer = py.get_type::<PyInt>();
        let raw = decode.call1((salt,))?;
        let got = scrypt.call1((
            password,
            raw,
            integer.call1((n,))?,
            integer.call1((r,))?,
            integer.call1((p,))?,
        ))?;
        compare.call1((got, decode.call1((want,))?))?.is_truthy()
    };
    match verify() {
        Err(err) if err.is_instance_of::<PyValueError>(py) => Ok(false),
        result => result,
    }
}

#[pyfunction]
fn service_identifier_seed<'py>(
    db: &Obj<'py>,
    name: &Obj<'py>,
    decrypt: &Obj<'py>,
    config: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    let row = service_setting(db, name)?;
    if row.is_none() {
        config.getattr("data_key")
    } else {
        decrypt.call1((row.get_item(0)?,))
    }
}

#[pyfunction]
fn service_session_device<'py>(
    db: &Obj<'py>,
    digest: &Obj<'py>,
    user_agent: Option<&str>,
    ip: &Obj<'py>,
    device: &Obj<'py>,
    parse: &Obj<'py>,
) -> PyResult<()> {
    let address = match parse.call1((ip,)).and_then(|value| value.str()) {
        Ok(value) => value.into_any(),
        Err(err) if err.is_instance_of::<PyValueError>(db.py()) => {
            db.py().None().into_bound(db.py())
        }
        Err(err) => return Err(err),
    };
    session_remember(db, digest, user_agent, &address, device)
}

#[pyfunction]
pub(super) fn service_https_status<'py>(
    managed: bool,
    directory: &Obj<'py>,
) -> PyResult<Dict<'py>> {
    let py = directory.py();
    if managed {
        let path = directory.extract::<PathBuf>()?.join("status.json");
        if let Ok(bytes) = py.detach(move || std::fs::read(path)) {
            match json_decode(&PyBytes::new(py, &bytes)) {
                Ok(value) => {
                    if let Ok(status) = value.cast_into::<PyDict>() {
                        return Ok(status);
                    }
                }
                Err(err) if err.is_instance_of::<PyValueError>(py) => {}
                Err(err) => return Err(err),
            }
        }
    }
    Ok(PyDict::new(py))
}

#[pyfunction]
pub(super) fn service_https_message<'py>(payload: &Obj<'py>) -> PyResult<Bound<'py, PyBytes>> {
    let data = json_bytes(payload, false, true, None, true)?;
    let raw = data.as_bytes();
    PyBytes::new_with(payload.py(), raw.len() + 1, |output| {
        output[..raw.len()].copy_from_slice(raw);
        output[raw.len()] = b'\n';
        Ok(())
    })
}

#[pyfunction]
pub(super) fn service_https_failure<'py>(
    reply: &Obj<'py>,
    messages: &Dict<'py>,
) -> PyResult<Option<(u16, Dict<'py>)>> {
    if reply
        .call_method1("get", ("ok",))?
        .is(pyo3::types::PyBool::new(reply.py(), true))
    {
        return Ok(None);
    }
    https_error(
        &reply.call_method1("get", ("error", "unavailable"))?,
        messages,
    )
    .map(Some)
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(service_oidc_config, m)?)?;
    m.add_function(wrap_pyfunction!(service_configuration, m)?)?;
    m.add_function(wrap_pyfunction!(service_password_record, m)?)?;
    m.add_function(wrap_pyfunction!(service_password_upgrade, m)?)?;
    m.add_function(wrap_pyfunction!(service_password_matches, m)?)?;
    m.add_function(wrap_pyfunction!(service_identifier_seed, m)?)?;
    m.add_function(wrap_pyfunction!(service_session_device, m)?)?;
    m.add_function(wrap_pyfunction!(service_https_status, m)?)?;
    m.add_function(wrap_pyfunction!(service_https_message, m)?)?;
    m.add_function(wrap_pyfunction!(service_https_failure, m)?)?;
    Ok(())
}
