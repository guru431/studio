//! Подготовка запросов и изменение подписок. Сетевой обмен остаётся асинхронным.
use crate::{
    agent_json::json_bytes,
    connection_rules::ntfy_origin,
    delivery_rules::push_headers,
    device_updates::{notify_clear_subscriptions, notify_endpoint},
    notices::ntfy_fields,
    notification_store::notify_subscribe,
    service_records::service_setting,
    sqlite::Obj,
    text::trim,
    url_fields::{unurl64, url64},
};
use pyo3::exceptions::{PyException, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{PyBytes, PyDict, PyInt, PyString};

type Dict<'py> = Bound<'py, PyDict>;
type Triple<'py> = (Obj<'py>, Obj<'py>, Obj<'py>);
type Keys<'py> = (Bound<'py, PyBytes>, Bound<'py, PyBytes>);

#[pyfunction]
pub(super) fn push_vapid_key<'py>(
    db: &Obj<'py>,
    decrypt: &Obj<'py>,
    invalid: &Obj<'py>,
    new_key: &Obj<'py>,
    ec: &Obj<'py>,
) -> PyResult<(Obj<'py>, bool)> {
    let py = db.py();
    let row = service_setting(db, &PyString::new(py, "vapid"))?;
    if row.is_none() {
        return Ok((new_key.call0()?, false));
    }
    let restore = || {
        let text = decrypt.call1((row.get_item(0)?.call_method1("encode", ("ascii",))?,))?;
        let raw = unurl64(py, text.extract()?)?;
        let key = py
            .get_type::<PyInt>()
            .call_method1("from_bytes", (raw, "big"))?;
        ec.call_method1("derive_private_key", (key, ec.call_method0("SECP256R1")?))
    };
    match restore() {
        Ok(key) => Ok((key, false)),
        Err(err) if err.matches(py, invalid)? || err.is_instance_of::<PyValueError>(py) => {
            let key = new_key.call0()?;
            notify_clear_subscriptions(db)?;
            Ok((key, true))
        }
        Err(err) => Err(err),
    }
}

#[pyfunction]
pub(super) fn push_signing_input(
    parts: &Obj<'_>,
    now: f64,
    lifetime: i64,
    origin: &Obj<'_>,
) -> PyResult<String> {
    let py = parts.py();
    let header = obj!(py,"typ"=>"JWT","alg"=>"ES256");
    let audience = format!(
        "{}://{}",
        parts.getattr("scheme")?,
        parts.getattr("hostname")?
    );
    let claims = obj!(py,"aud"=>audience,"exp"=>now as i64+lifetime,"sub"=>origin);
    let encode = |data: &Dict<'_>| -> PyResult<String> {
        Ok(url64(json_bytes(data, true, true, None, true)?.as_bytes()))
    };
    Ok(format!("{}.{}", encode(&header)?, encode(&claims)?))
}

#[pyfunction]
pub(super) fn push_authorization(
    signing: &str,
    r: &Obj<'_>,
    s: &Obj<'_>,
    public: &str,
) -> PyResult<String> {
    let mut bytes = Vec::with_capacity(64);
    for value in [r, s] {
        bytes.extend_from_slice(
            value
                .call_method1("to_bytes", (32, "big"))?
                .cast::<PyBytes>()?
                .as_bytes(),
        );
    }
    Ok(format!("vapid t={signing}.{}, k={public}", url64(&bytes)))
}

#[pyfunction]
pub(super) fn push_request<'py>(
    row: &Obj<'py>,
    payload: &Obj<'py>,
    ttl: u64,
    sign: &Obj<'py>,
    encrypt: &Obj<'py>,
) -> PyResult<(Obj<'py>, Dict<'py>, Obj<'py>)> {
    let py = row.py();
    let endpoint = row.get_item("endpoint")?;
    let headers = push_headers(py, ttl, sign.call1((&endpoint,))?.extract()?)?;
    let public = unurl64(py, row.get_item("p256dh")?.extract()?)?;
    let auth = unurl64(py, row.get_item("auth")?.extract()?)?;
    Ok((endpoint, headers, encrypt.call1((payload, public, auth))?))
}

#[pyfunction]
pub(super) fn push_subscription_keys<'py>(
    keys: &Obj<'py>,
    ec: &Obj<'py>,
) -> PyResult<Option<Keys<'py>>> {
    let py = keys.py();
    let checked = || -> PyResult<Option<Keys<'py>>> {
        let public = unurl64(py, keys.getattr("p256dh")?.extract()?)?;
        let auth = unurl64(py, keys.getattr("auth")?.extract()?)?;
        if public.as_bytes().len() != 65 || public.as_bytes()[0] != 4 || auth.as_bytes().len() != 16
        {
            return Ok(None);
        }
        ec.getattr("EllipticCurvePublicKey")?.call_method1(
            "from_encoded_point",
            (ec.call_method0("SECP256R1")?, &public),
        )?;
        Ok(Some((public, auth)))
    };
    match checked() {
        Err(err) if err.is_instance_of::<PyValueError>(py) => Ok(None),
        result => result,
    }
}

#[pyfunction]
pub(super) fn push_current_device<'py>(
    db: &Obj<'py>,
    digest: &Obj<'py>,
    public: &Obj<'py>,
    mark: &Obj<'py>,
) -> PyResult<Dict<'py>> {
    let row = notify_endpoint(db, digest)?;
    let key = public.call0()?;
    let endpoint = if row.is_truthy()? {
        Some(mark.call1((row.get_item("endpoint")?,))?)
    } else {
        None
    };
    Ok(obj!(db.py(),"key"=>key,"subscribed"=>!row.is_none(),"endpoint"=>endpoint))
}

#[pyfunction]
pub(super) fn push_register<'py>(
    db: &Obj<'py>,
    uid: i64,
    digest: &Obj<'py>,
    body: &Obj<'py>,
    validators: (Obj<'py>, Obj<'py>),
    callbacks: Triple<'py>,
) -> PyResult<Option<&'static str>> {
    let py = db.py();
    let (allowed, keys_for) = validators;
    let (vapid_key, session_lang, now) = callbacks;
    let endpoint = body.getattr("endpoint")?;
    if !allowed.call1((&endpoint,))?.is_truthy()? {
        return Ok(Some("endpoint"));
    }
    let Some((public, auth)) = keys_for
        .call1((body.getattr("keys")?,))?
        .extract::<Option<Keys>>()?
    else {
        return Ok(Some("keys"));
    };
    // Перевыпуск ключа может удалить подписки, поэтому проверяем его до записи.
    vapid_key.call0()?;
    let mut lang = body.getattr("lang")?;
    if !lang.is_truthy()? {
        lang = session_lang.call1((digest,))?;
    }
    let encode = |b: &Bound<'py, PyBytes>| PyString::new(py, &url64(b.as_bytes())).into_any();
    notify_subscribe(
        db,
        uid,
        digest,
        &endpoint,
        (encode(&public), encode(&auth)),
        now.call0()?.extract()?,
        &lang,
    )?;
    Ok(None)
}

#[pyfunction]
pub(super) fn ntfy_server(
    value: &str,
    parse: &Obj<'_>,
    allowed: &Obj<'_>,
) -> PyResult<Option<String>> {
    let url = parse.call1((trim(value).trim_end_matches('/'),))?;
    if ntfy_origin(&url)? && allowed.call1((&url,))?.is_truthy()? {
        return Ok(Some(url.str()?.to_str()?.trim_end_matches('/').to_owned()));
    }
    Ok(None)
}

#[pyfunction]
pub(super) fn ntfy_request<'py>(
    row: &Obj<'py>,
    title: &Obj<'py>,
    body: &Obj<'py>,
    origin: &str,
    href: &str,
    fallback: &str,
    decrypt: &Obj<'py>,
) -> PyResult<(String, Dict<'py>, Dict<'py>)> {
    let headers = PyDict::new(row.py());
    let token = row.get_item("token_enc")?;
    if !token.is_none() {
        headers.set_item(
            "Authorization",
            format!("Bearer {}", decrypt.call1((token,))?),
        )?;
    }
    let click = format!("{}/#/{href}", origin.trim_end_matches('/'));
    let fields = ntfy_fields(
        title,
        body,
        row.get_item("lang")?.extract()?,
        fallback,
        &row.get_item("topic")?,
        &PyString::new(row.py(), &click),
    )?;
    Ok((format!("{}/", row.get_item("server")?), headers, fields))
}

#[pyfunction]
pub(super) fn notification_failures(
    results: &Obj<'_>,
    test: bool,
) -> PyResult<Vec<(usize, String)>> {
    let mut failures = Vec::new();
    for (index, result) in results.try_iter()?.enumerate() {
        let result = result?;
        if result.is_instance_of::<PyException>() {
            if test {
                return Err(PyErr::from_value(result));
            }
            failures.push((index, result.get_type().name()?.to_string()));
        }
    }
    Ok(failures)
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(push_vapid_key, m)?)?;
    m.add_function(wrap_pyfunction!(push_signing_input, m)?)?;
    m.add_function(wrap_pyfunction!(push_authorization, m)?)?;
    m.add_function(wrap_pyfunction!(push_request, m)?)?;
    m.add_function(wrap_pyfunction!(push_subscription_keys, m)?)?;
    m.add_function(wrap_pyfunction!(push_current_device, m)?)?;
    m.add_function(wrap_pyfunction!(push_register, m)?)?;
    m.add_function(wrap_pyfunction!(ntfy_server, m)?)?;
    m.add_function(wrap_pyfunction!(ntfy_request, m)?)?;
    m.add_function(wrap_pyfunction!(notification_failures, m)?)?;
    Ok(())
}
