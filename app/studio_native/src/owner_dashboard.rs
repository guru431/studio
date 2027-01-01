//! Account dashboard, session issuance and event metadata.
use crate::connection_state::section_ready;
use crate::device_settings::session_device_kind;
use crate::identity_records::authenticator_remaining;
use crate::notification_store::notify_languages;
use crate::owner_records::owner_profile;
use crate::session_store::{session_event, session_start};
use crate::sqlite::Obj;
use pyo3::IntoPyObjectExt;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList};
use sha2::{Digest, Sha256};
type Three<'py> = (Obj<'py>, Obj<'py>, Obj<'py>);
type Services<'py> = (Obj<'py>, Obj<'py>, Obj<'py>, Obj<'py>, Obj<'py>, Obj<'py>);
type Event<'py> = (Obj<'py>, Obj<'py>, Obj<'py>, Obj<'py>);
type Retention<'py> = (isize, f64, Obj<'py>, f64, i64);

#[pyfunction]
pub(super) fn owner_dashboard<'py>(
    db: &Obj<'py>,
    uid: i64,
    accents: &Obj<'py>,
    managed: bool,
    session: Three<'py>,
    providers: Three<'py>,
    services: Services<'py>,
) -> PyResult<Bound<'py, PyDict>> {
    let py = db.py();
    let (csrf, digest, version) = session;
    let (snapshot, server, dropped) = providers;
    let (member, status, limit, prompts, web, forced) = services;
    let result = owner_profile(db, uid, accents, managed)?;
    let choices = PyList::empty(py);
    let mut chat = None;
    // The default shown in the profile and capabilities belong to the same snapshot.
    for entry in snapshot.call1((uid,))?.try_iter()? {
        let entry = entry?;
        let section = entry.get_item(0)?;
        let chosen = entry.get_item(2)?;
        if section.eq("chat")? && !chosen.is_none() {
            chat = Some((chosen.get_item(0)?.getattr("id")?, chosen.get_item(1)?));
        }
        choices.append((section, chosen))?;
    }
    let (connection, model) = chat.unzip();
    result.set_item("yandex_disk", member.call1((uid, "yandex_disk"))?)?;
    result.set_item("totp", status.call1((uid,))?)?;
    result.set_item(
        "totp_backup_left",
        authenticator_remaining(db, &uid.into_bound_py_any(py)?)?,
    )?;
    result.set_item("studio_version", version)?;
    result.set_item("default_connection_id", connection)?;
    result.set_item("default_model", model)?;
    result.set_item("csrf", csrf)?;
    result.set_item("photo_series_max", limit.call0()?)?;
    result.call_method1("update", (prompts.call0()?,))?;
    result.set_item("capabilities", section_ready(&choices, &server, &dropped)?)?;
    result.set_item("cleaner_web", web.call0()?)?;
    result.set_item("cleaner_forced", forced.call0()?)?;
    result.set_item("notify_langs", notify_languages(db, &digest)?)?;
    Ok(result)
}

#[pyfunction]
pub(super) fn login_start<'py>(
    db: &Obj<'py>,
    uid: i64,
    device: &Obj<'py>,
    now: f64,
    age: f64,
    generate: &Obj<'py>,
    digest: &Obj<'py>,
) -> PyResult<(Obj<'py>, Obj<'py>)> {
    let value = generate.call0()?;
    let csrf = generate.call0()?;
    let key = digest.call1((&value,))?;
    session_start(db, uid, &key, &csrf, now, age, device)?;
    Ok((value, csrf))
}

/// Признак сессии для списка сессий и журнала: из него не получить ни дайджест, ни токен.
#[pyfunction]
fn session_handle(digest: &str) -> String {
    let mut hash = Sha256::new();
    hash.update(b"studio-session\0");
    hash.update(digest.as_bytes());
    format!("{:x}", hash.finalize())[..16].to_owned()
}

#[pyfunction]
fn account_record_event<'py>(
    db: &Obj<'py>,
    uid: &Obj<'py>,
    kind: &Obj<'py>,
    fields: Event<'py>,
    now: &Obj<'py>,
    categories: (Obj<'py>, Obj<'py>),
    limits: Retention<'py>,
) -> PyResult<()> {
    let (detail, digest, device, ip) = fields;
    let (kinds, noisy) = categories;
    if !kinds.contains(kind)? {
        return Err(pyo3::exceptions::PyValueError::new_err(
            kind.clone().unbind(),
        ));
    }
    let device = if !digest.is_none() && device.is_none() {
        session_device_kind(db, &digest)?.into_bound_py_any(db.py())?
    } else {
        device
    };
    let timestamp = now.call0()?.extract()?;
    let handle = if digest.is_truthy()? {
        session_handle(digest.extract()?).into_bound_py_any(db.py())?
    } else {
        db.py().None().into_bound(db.py())
    };
    session_event(
        db,
        uid,
        kind,
        (detail, device, handle, ip),
        timestamp,
        &noisy,
        limits,
    )
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(owner_dashboard, m)?)?;
    m.add_function(wrap_pyfunction!(login_start, m)?)?;
    m.add_function(wrap_pyfunction!(session_handle, m)?)?;
    m.add_function(wrap_pyfunction!(account_record_event, m)?)?;
    Ok(())
}
