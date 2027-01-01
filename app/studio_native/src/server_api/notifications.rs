//! Управление подписками браузера и ntfy. Ключи и операции Web Push
//! остаются в cryptography, параметры записей и подписей задаёт ядро.
use super::{Dict, db, now, reject};
use crate::{
    delivery_rules::notice_visible,
    delivery_settings::{
        ntfy_server, push_authorization, push_current_device, push_signing_input,
        push_subscription_keys, push_vapid_key,
    },
    device_settings::notify_preferences,
    notice_delivery::{ntfy_save_device, push_record},
    notices::{notice_screens, notice_text},
    notification_store::{
        notify_device, notify_language, notify_muted, notify_reminders, notify_set_language,
        notify_unread,
    },
    service_records::service_put_setting,
    sqlite::Obj,
    url_fields::{push_target, url64},
};
use pyo3::exceptions::{PyUnicodeError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{PyBytes, PyFrozenSet, PySet};
use sha2::{Digest, Sha256};

type Bytes<'py> = Bound<'py, PyBytes>;

fn push(py: Python<'_>) -> PyResult<Bound<'_, PyModule>> {
    py.import("push")
}
fn ntfy(py: Python<'_>) -> PyResult<Bound<'_, PyModule>> {
    py.import("ntfy")
}
fn fallback(py: Python<'_>) -> PyResult<Obj<'_>> {
    ntfy(py)?.getattr("LANGS")?.get_item(0)
}

#[pyfunction]
fn ntfy_pick<'py>(text: &Obj<'py>, lang: &str) -> PyResult<Obj<'py>> {
    notice_text(text, lang, fallback(text.py())?.extract()?)
}

#[pyfunction]
fn ntfy_session_lang<'py>(digest: &Obj<'py>) -> PyResult<Obj<'py>> {
    let py = digest.py();
    notify_language(&db(py)?, digest, &fallback(py)?)
}

#[pyfunction]
fn ntfy_set_session_lang(digest: &Obj<'_>, lang: &Obj<'_>) -> PyResult<()> {
    notify_set_language(&db(digest.py())?, digest, lang)
}

#[pyfunction]
fn ntfy_checked_server(py: Python<'_>, value: &str) -> PyResult<String> {
    let http = ntfy(py)?.getattr("httpx")?;
    let result = ntfy_server(
        value,
        &http.getattr("URL")?,
        &py.import("upstream")?.getattr("is_allowed")?,
    );
    match result {
        Ok(Some(url)) => return Ok(url),
        Err(e)
            if !e.is_instance_of::<PyUnicodeError>(py)
                && !e.is_instance_of::<PyValueError>(py)
                && !e.is_instance(py, &http.getattr("InvalidURL")?) =>
        {
            return Err(e);
        }
        _ => (),
    }
    reject(
        py,
        422,
        "ntfy_server",
        "укажите HTTPS-сервер ntfy из списка администратора, без пути",
    )
}

#[pyfunction]
fn ntfy_device_settings<'py>(user_id: i64, digest: &Obj<'py>) -> PyResult<Dict<'py>> {
    let py = digest.py();
    notify_device(
        &db(py)?,
        user_id,
        digest,
        &ntfy(py)?.getattr("DEFAULT_SERVER")?,
    )
}

#[pyfunction]
fn ntfy_apply<'py>(user_id: &Obj<'py>, digest: &Obj<'py>, body: &Obj<'py>) -> PyResult<Dict<'py>> {
    let py = digest.py();
    let m = ntfy(py)?;
    let result = ntfy_save_device(
        &db(py)?,
        user_id,
        digest,
        body,
        &now(py)?,
        &m.getattr("DEFAULT_SERVER")?,
        (
            m.getattr("check_server")?,
            py.import("security")?.getattr("encrypt")?,
            m.getattr("session_lang")?,
        ),
    )?;
    let Some(settings) = result else {
        return reject(py, 401, "login", "сессия завершена");
    };
    m.getattr("log")?.call_method1(
        "info",
        ("пользователь %d: настройки ntfy сохранены", user_id),
    )?;
    Ok(settings)
}

fn generate<'py>(ec: &Obj<'py>) -> PyResult<Obj<'py>> {
    ec.call_method1("generate_private_key", (ec.call_method0("SECP256R1")?,))
}

#[pyfunction]
fn webpush_point<'py>(key: &Obj<'py>) -> PyResult<Obj<'py>> {
    let m = push(key.py())?;
    key.call_method1(
        "public_bytes",
        (
            m.getattr("Encoding")?.getattr("X962")?,
            m.getattr("PublicFormat")?.getattr("UncompressedPoint")?,
        ),
    )
}

#[pyfunction(signature=(payload,p256dh,auth,*,salt=None,private=None))]
fn webpush_encrypt<'py>(
    payload: &[u8],
    p256dh: &Bytes<'py>,
    auth: Obj<'py>,
    salt: Option<Bytes<'py>>,
    private: Option<Obj<'py>>,
) -> PyResult<Bytes<'py>> {
    let py = auth.py();
    let m = push(py)?;
    let ec = m.getattr("ec")?;
    let key = match private {
        Some(k) if k.is_truthy()? => k,
        _ => generate(&ec)?,
    };
    let sender = webpush_point(&key.call_method0("public_key")?)?;
    let receiver = ec.getattr("EllipticCurvePublicKey")?.call_method1(
        "from_encoded_point",
        (ec.call_method0("SECP256R1")?, p256dh),
    )?;
    let shared = key.call_method1("exchange", (ec.call_method0("ECDH")?, receiver))?;
    let salt = match salt {
        Some(s) if !s.as_bytes().is_empty() => s,
        _ => py
            .import("os")?
            .call_method1("urandom", (16,))?
            .cast_into()?,
    };
    push_record(
        payload,
        p256dh.as_bytes(),
        sender.extract()?,
        (auth, shared),
        &salt,
        m.getattr("RECORD_SIZE")?.extract()?,
        (
            m.getattr("HKDF")?,
            m.getattr("hashes")?.call_method0("SHA256")?,
            m.getattr("AESGCM")?,
        ),
    )
}

#[pyfunction]
fn webpush_new_key(py: Python<'_>) -> PyResult<Obj<'_>> {
    let key = generate(&push(py)?.getattr("ec")?)?;
    let raw = key
        .call_method0("private_numbers")?
        .getattr("private_value")?
        .call_method1("to_bytes", (32, "big"))?;
    let sealed = py
        .import("security")?
        .call_method1("encrypt", (url64(raw.extract()?),))?
        .call_method1("decode", ("ascii",))?;
    service_put_setting(&db(py)?, "vapid".into_pyobject(py)?.as_any(), &sealed)?;
    Ok(key)
}

#[pyfunction]
fn webpush_vapid_key(py: Python<'_>) -> PyResult<Obj<'_>> {
    let m = push(py)?;
    let cached = m.getattr("KEY")?;
    if !cached.is_none() {
        return Ok(cached);
    }
    let (key, replaced) = push_vapid_key(
        &db(py)?,
        &py.import("security")?.getattr("decrypt")?,
        &m.getattr("InvalidToken")?,
        &m.getattr("_new_key")?,
        &m.getattr("ec")?,
    )?;
    m.setattr("KEY", &key)?;
    if replaced {
        m.getattr("log")?
            .call_method1("warning", ("push: ключ VAPID заменён, подписки сброшены",))?;
    }
    Ok(key)
}

#[pyfunction]
fn webpush_public_key(py: Python<'_>) -> PyResult<String> {
    let key = push(py)?
        .call_method0("vapid_key")?
        .call_method0("public_key")?;
    Ok(url64(webpush_point(&key)?.extract()?))
}

#[pyfunction]
fn webpush_header(endpoint: &Obj<'_>) -> PyResult<String> {
    let py = endpoint.py();
    let m = push(py)?;
    let signing = push_signing_input(
        &m.call_method1("urlsplit", (endpoint,))?,
        now(py)?.extract()?,
        m.getattr("JWT_SEC")?.extract()?,
        &py.import("state")?.getattr("CFG")?.getattr("origin")?,
    )?;
    let scheme = m
        .getattr("ec")?
        .call_method1("ECDSA", (m.getattr("hashes")?.call_method0("SHA256")?,))?;
    let signature = m
        .call_method0("vapid_key")?
        .call_method1("sign", (PyBytes::new(py, signing.as_bytes()), scheme))?;
    let pair = m.call_method1("decode_dss_signature", (signature,))?;
    push_authorization(
        &signing,
        &pair.get_item(0)?,
        &pair.get_item(1)?,
        m.call_method0("public_key")?.extract()?,
    )
}

#[pyfunction]
fn webpush_target(endpoint: &Obj<'_>) -> PyResult<bool> {
    let m = push(endpoint.py())?;
    push_target(
        endpoint,
        m.getattr("ENDPOINT_MAX")?.extract()?,
        m.getattr("HOSTS")?.extract()?,
    )
}

#[pyfunction]
fn webpush_keys<'py>(keys: &Obj<'py>) -> PyResult<Option<(Bytes<'py>, Bytes<'py>)>> {
    push_subscription_keys(keys, &push(keys.py())?.getattr("ec")?)
}

#[pyfunction]
fn webpush_device<'py>(request: &Obj<'py>) -> PyResult<Dict<'py>> {
    let py = request.py();
    let m = push(py)?;
    push_current_device(
        &db(py)?,
        &request.getattr("state")?.getattr("digest")?,
        &m.getattr("public_key")?,
        &m.getattr("endpoint_mark")?,
    )
}

#[pyfunction]
fn notification_handle(endpoint: &str) -> String {
    crate::digests::hex(Sha256::digest(endpoint.as_bytes()).into())[..16].to_owned()
}

#[pyfunction]
fn notification_screen(py: Python<'_>, digest: &str, visible: bool) -> PyResult<()> {
    let m = push(py)?;
    notice_visible(
        m.getattr("ON_SCREEN")?.cast()?,
        &now(py)?,
        m.getattr("SCREEN_SEC")?.extract()?,
        digest,
        visible,
    )
}

#[pyfunction]
fn notification_visible(py: Python<'_>) -> PyResult<Bound<'_, PyFrozenSet>> {
    let m = push(py)?;
    let visible = notice_screens(
        m.getattr("ON_SCREEN")?.cast()?,
        now(py)?.extract()?,
        m.getattr("SCREEN_SEC")?.extract()?,
        false,
    )?;
    PyFrozenSet::new(py, visible)
}

#[pyfunction]
fn notification_muted<'py>(
    py: Python<'py>,
    user_id: i64,
    kind: &str,
) -> PyResult<Bound<'py, PyFrozenSet>> {
    notify_muted(
        &db(py)?,
        user_id,
        kind,
        now(py)?.extract()?,
        &push(py)?.getattr("_local_minute")?,
    )
}

#[pyfunction]
fn notification_reminders(py: Python<'_>, user_id: i64) -> PyResult<Dict<'_>> {
    notify_reminders(
        &db(py)?,
        user_id,
        push(py)?.getattr("REMIND_DEFAULT")?.extract()?,
        now(py)?.extract()?,
    )
}

#[pyfunction]
fn notification_unread<'py>(scan_ids: &Obj<'py>) -> PyResult<Bound<'py, PySet>> {
    notify_unread(&db(scan_ids.py())?, scan_ids)
}

#[pyfunction]
fn notification_settings<'py>(user_id: &Obj<'py>, digest: &Obj<'py>) -> PyResult<Dict<'py>> {
    let py = digest.py();
    let m = push(py)?;
    notify_preferences(
        &db(py)?,
        user_id,
        digest,
        &m.getattr("KINDS")?,
        m.getattr("REMIND_DEFAULT")?.extract()?,
    )
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    functions!(
        m,
        ntfy_pick,
        ntfy_session_lang,
        ntfy_set_session_lang,
        ntfy_checked_server,
        ntfy_device_settings,
        ntfy_apply,
        webpush_point,
        webpush_encrypt,
        webpush_new_key,
        webpush_vapid_key,
        webpush_public_key,
        webpush_header,
        webpush_target,
        webpush_keys,
        webpush_device,
        notification_handle,
        notification_screen,
        notification_visible,
        notification_muted,
        notification_reminders,
        notification_unread,
        notification_settings
    )
}
