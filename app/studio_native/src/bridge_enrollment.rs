//! Сценарий привязки и повторная проверка устройства перед заменой его ключа.
use crate::agent_json::json_decode;
use crate::bridge_connections::{bridge_email_codes, bridge_enroll_device, bridge_rotate_key};
use crate::device_catalog::enrollment_fields;
use crate::sqlite::Obj;
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::PyDict;

type Three<'py> = (Obj<'py>, Obj<'py>, Obj<'py>);
type Four<'py> = (Obj<'py>, Obj<'py>, Obj<'py>, Obj<'py>);
type Six<'py> = (Obj<'py>, Obj<'py>, Obj<'py>, Obj<'py>, Obj<'py>, Obj<'py>);

fn wrong_device(ip: &Obj<'_>, refuse: &Obj<'_>) -> PyResult<PyErr> {
    Ok(PyErr::from_value(refuse.call1((
        ip,
        401,
        "key",
        "ключ компьютера не принят",
        "замена ключа",
    ))?))
}

#[pyfunction]
pub(super) fn enrollment_request<'py>(
    request: &Obj<'py>,
    ip: &Obj<'py>,
    body: &Obj<'py>,
    maximum: usize,
    auth: &Obj<'py>,
    lookup: &Obj<'py>,
    refuse: &Obj<'py>,
) -> PyResult<Six<'py>> {
    if body.is_none() {
        return Err(PyErr::from_value(refuse.call1((
            ip,
            413,
            "too_long",
            "слишком длинный запрос",
        ))?));
    }
    let py = body.py();
    let data = match json_decode(body) {
        Err(e) if e.is_instance_of::<PyValueError>(py) => py.None().into_bound(py),
        result => result?,
    };
    let rotate = request
        .getattr("url")?
        .getattr("path")?
        .eq("/api/agent/rotate")?;
    let fields = match enrollment_fields(&data, maximum, rotate) {
        Err(e) if e.is_instance_of::<PyValueError>(py) => {
            let args = e.value(py).getattr("args")?;
            return Err(PyErr::from_value(refuse.call1((
                ip,
                422,
                args.get_item(0)?,
                args.get_item(1)?,
            ))?));
        }
        result => result?,
    };
    let name = auth.call_method1("identity_name", (fields.get_item(0)?,))?;
    let hash = fields.get_item(4)?;
    let device = if rotate {
        let d = lookup.call1((request,))?;
        if d.is_none() {
            return Err(wrong_device(ip, refuse)?);
        }
        let os = d.get_item("platform")?;
        if (!os.is_none() && !os.eq("linux")?) || d.get_item("key_hash")?.eq(&hash)? {
            return Err(wrong_device(ip, refuse)?);
        }
        d
    } else {
        py.None().into_bound(py)
    };
    if auth.call_method1("locked", (&name, ip))?.is_truthy()? {
        return Err(PyErr::from_value(refuse.call1((
            ip,
            429,
            "locked",
            "слишком много попыток — подождите 15 минут",
        ))?));
    }
    Ok((
        name,
        fields.get_item(1)?,
        fields.get_item(2)?,
        fields.get_item(3)?,
        hash,
        device,
    ))
}

#[pyfunction]
pub(super) fn enrollment_needs_email<'py>(
    db: &Obj<'py>,
    uid: &Obj<'py>,
    device: &Obj<'py>,
    ip: &Obj<'py>,
    code: &Obj<'py>,
    services: Four<'py>,
) -> PyResult<bool> {
    let (accounts, totp, refuse, error) = services;
    if uid.is_none() {
        return Err(PyErr::from_value(refuse.call1((
            ip,
            401,
            "login",
            "неверный логин или пароль",
        ))?));
    }
    if !device.is_none() && device.get_item("user_id")?.ne(uid)? {
        return Err(wrong_device(ip, &refuse)?);
    }
    if !accounts.call_method1("has_email", (uid,))?.is_truthy()? {
        return Err(PyErr::from_value(refuse.call1((
            ip,
            428,
            "email_required",
            "Сначала подтвердите почту в браузере Студии",
        ))?));
    }
    if totp.call_method1("enabled", (uid,))?.is_truthy()? {
        if !code.is_truthy()? {
            let detail = obj!(db.py(),"code"=>"totp_code","message"=>"Введите код приложения-аутентификатора и повторите пароль");
            return Err(PyErr::from_value(error.call1((428, detail))?));
        }
        if !totp
            .call_method1("verify", (uid, code, "bridge", ip))?
            .is_truthy()?
        {
            return Err(PyErr::from_value(refuse.call1((
                ip,
                400,
                "wrong_code",
                "Неверный код приложения-аутентификатора",
            ))?));
        }
    } else if bridge_email_codes(db, uid)? {
        if !code.is_truthy()? {
            return Ok(true);
        }
        accounts.call_method("bridge_code", (uid, code), Some(&obj!(db.py(),"ip"=>ip)))?;
    }
    Ok(false)
}

#[pyfunction]
pub(super) fn enrollment_commit<'py>(
    db: &Obj<'py>,
    uid: &Obj<'py>,
    ip: &Obj<'py>,
    device: &Obj<'py>,
    fields: Three<'py>,
    services: Four<'py>,
    refuse: &Obj<'py>,
) -> PyResult<Bound<'py, PyDict>> {
    let (name, agent, hash) = fields;
    let (bridge, security, now, record) = services;
    if device.is_none() {
        let (id, key) = bridge_enroll_device(db, uid, &agent, &security, &now)?;
        bridge.call_method(
            "record",
            (uid, &id, &agent, "enroll"),
            Some(&obj!(db.py(),"ip"=>ip)),
        )?;
        return Ok(obj!(db.py(),"agent_id"=>id,"device_key"=>key,"login"=>name));
    }
    let outcome = bridge_rotate_key(
        db,
        uid.extract()?,
        device,
        &hash,
        bridge.getattr("LINKS")?.cast()?,
    )?;
    if outcome != "rotated" {
        let message = if outcome == "device_online" {
            "Остановите мост перед заменой ключа"
        } else {
            "ключ изменился. Проверьте привязку и повторите"
        };
        return Err(PyErr::from_value(refuse.call1((
            ip,
            409,
            outcome,
            message,
            "замена ключа",
        ))?));
    }
    record.call(
        (uid, "agent_key_rotate"),
        Some(&obj!(db.py(),"device"=>"мост","ip"=>ip)),
    )?;
    Ok(obj!(db.py(),"agent_id"=>device.get_item("id")?))
}

#[pyfunction]
pub(super) fn enrollment_replaced<'py>(
    request: &Obj<'py>,
    uid: &Obj<'py>,
    aid: &Obj<'py>,
    old: &Obj<'py>,
    new: &Obj<'py>,
    services: Three<'py>,
) -> PyResult<()> {
    let (bridge, client_ip, record) = services;
    let device = bridge.call_method1("device", (request,))?;
    let ip = client_ip.call1((request,))?;
    let context = obj!(uid.py(),"ip"=>&ip,"device"=>device);
    for (id, row, action) in [
        (&new.get_item("id")?, new, "revoke"),
        (aid, old, "revoke"),
        (aid, old, "enroll"),
    ] {
        bridge.call_method(
            "record",
            (uid, id, row.get_item("name")?, action),
            Some(&context),
        )?;
    }
    let details = obj!(uid.py(),"digest"=>request.getattr("state")?.getattr("digest")?,"ip"=>ip);
    record.call((uid, "agent_replace"), Some(&details))?;
    Ok(())
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(enrollment_request, m)?)?;
    m.add_function(wrap_pyfunction!(enrollment_needs_email, m)?)?;
    m.add_function(wrap_pyfunction!(enrollment_commit, m)?)?;
    m.add_function(wrap_pyfunction!(enrollment_replaced, m)?)?;
    Ok(())
}
