//! Привязка и замена компьютера. Между проверкой второго фактора
//! и записью ключа управление не возвращается в цикл событий.
use crate::{
    async_task::{Task, Value},
    bridge_enrollment::{enrollment_needs_email, enrollment_request},
    sqlite::Obj,
};
use pyo3::prelude::*;
use pyo3::types::PyDict;

fn app(py: Python<'_>) -> PyResult<Bound<'_, PyModule>> {
    py.import("agents")
}
fn db(py: Python<'_>) -> PyResult<Obj<'_>> {
    py.import("state")?.getattr("DB")
}

#[pyfunction]
fn bridge_enroll_request(request: Value) -> Task {
    Task::new(move |io| async move {
        let ip = Python::attach(|py| {
            let m = app(py)?;
            m.getattr("_devices")?
                .call_method1("origin", (&request, m.getattr("auth")?, false))
                .map(Bound::unbind)
        })?;
        let body = io
            .wait(|py| {
                let auth = app(py)?.getattr("auth")?;
                auth.call_method1("small_body", (&request, auth.getattr("LOGIN_BODY_MAX")?))
            })
            .await?;
        let (name, password, agent, code, hash, device) = Python::attach(|py| -> PyResult<_> {
            let m = app(py)?;
            let (name, password, agent, code, hash, device) = enrollment_request(
                request.bind(py),
                ip.bind(py),
                body.bind(py),
                m.getattr("NAME_MAX")?.extract()?,
                &m.getattr("auth")?,
                &m.getattr("_device")?,
                &m.getattr("_refuse")?,
            )?;
            Ok((
                name.unbind(),
                password.unbind(),
                agent.unbind(),
                code.unbind(),
                hash.unbind(),
                device.unbind(),
            ))
        })?;
        let uid = io
            .wait(|py| {
                app(py)?.getattr("auth")?.call_method(
                    "check_password",
                    (&name, password, &ip),
                    Some(&obj!(py,"source"=>"bridge")),
                )
            })
            .await?;
        let result = Python::attach(|py| -> PyResult<_> {
            let m = app(py)?;
            if enrollment_needs_email(
                &db(py)?,
                uid.bind(py),
                device.bind(py),
                ip.bind(py),
                code.bind(py),
                (
                    m.getattr("email_accounts")?,
                    m.getattr("totp")?,
                    m.getattr("_refuse")?,
                    m.getattr("HTTPException")?,
                ),
            )? {
                return Ok(None);
            }
            let hooks = (
                m.getattr("bridge")?,
                m.getattr("security")?,
                m.getattr("clock")?.getattr("NOW")?,
                m.getattr("security_log")?.getattr("record")?,
            );
            Ok(Some(
                m.getattr("_devices")?
                    .call_method1(
                        "enroll",
                        (db(py)?, &uid, ip, device, (name, agent, hash), hooks),
                    )?
                    .unbind(),
            ))
        })?;
        if let Some(result) = result {
            return Ok(result);
        }
        io.wait(|py| {
            app(py)?
                .getattr("email_accounts")?
                .call_method1("login_code", (uid, request, "", "bridge"))
        })
        .await?;
        Python::attach(|py| {
            let detail =
                obj!(py,"code"=>"email_code","message"=>"Введите код из письма и повторите пароль");
            Err(PyErr::from_value(
                app(py)?.call_method1("HTTPException", (428, detail))?,
            ))
        })
    })
}

#[pyfunction]
fn bridge_replace_device(request: Value, aid: Value, body: Value) -> Task {
    Task::new(move |io| async move {
        let uid = Python::attach(|py| -> PyResult<_> {
            let owner = request
                .bind(py)
                .getattr("state")?
                .getattr("user")?
                .getattr("id")?;
            app(py)?.getattr("_devices")?.call_method1(
                "before_replace",
                (
                    db(py)?,
                    &owner,
                    &aid,
                    body.getattr(py, "new_id")?,
                    py.None(),
                ),
            )?;
            Ok(owner.unbind())
        })?;
        io.wait(|py| {
            let digest = request.bind(py).getattr("state")?.getattr("digest")?;
            app(py)?.getattr("auth")?.call_method(
                "confirm_password",
                (&uid, body.getattr(py, "password")?, "замена компьютера"),
                Some(&obj!(py,"digest"=>digest)),
            )
        })
        .await?;
        let next = Python::attach(|py| {
            let m = app(py)?;
            let hooks = (
                m.getattr("bridge")?,
                m.getattr("auth")?.getattr("client_ip")?,
                m.getattr("security_log")?.getattr("record")?,
            );
            m.getattr("_devices")?
                .call_method1(
                    "replace",
                    (
                        db(py)?,
                        request,
                        uid,
                        &aid,
                        body.getattr(py, "new_id")?,
                        hooks,
                    ),
                )
                .map(Bound::unbind)
        })?;
        io.wait(|py| py.import("bridge")?.call_method1("drop", (&aid,)))
            .await?;
        io.wait(|py| {
            let bridge = py.import("bridge")?;
            bridge.call_method1("drop", (next, bridge.getattr("CLOSE_RESTART")?))
        })
        .await?;
        Python::attach(|py| Ok(obj!(py,"id"=>aid).into_any().unbind()))
    })
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(bridge_enroll_request, m)?)?;
    m.add_function(wrap_pyfunction!(bridge_replace_device, m)?)?;
    Ok(())
}
