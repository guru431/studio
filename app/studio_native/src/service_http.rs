//! Вход, повторная авторизация после чтения тела и выдача оболочки Studio.
use crate::{
    agent_json::default_json,
    async_task::{Task, Value},
    http_views::page_field,
    login_flow::login_submit,
    session_rules::session_revalidate,
    session_state::response_headers,
    sqlite::Obj,
};
use pyo3::prelude::*;
use pyo3::types::PyDict;

#[pyfunction]
fn service_index<'py>(app: &Obj<'py>, request: &Obj<'py>) -> PyResult<Obj<'py>> {
    let py = request.py();
    let auth = app.getattr("auth")?;
    let cookie = request
        .getattr("cookies")?
        .call_method1("get", (auth.getattr("COOKIE")?,))?;
    // Страница не обновляет cookie. Её срок продлит первый запрос API.
    let session = auth.call_method("session_user", (&cookie,), Some(&obj!(py,"renew"=>false)))?;
    let redirect = |target: &str| {
        app.call_method(
            "RedirectResponse",
            (target,),
            Some(&obj!(py,"status_code"=>303)),
        )
    };
    if session.is_none() {
        return redirect("/login");
    }
    let (user, csrf): (Obj<'_>, Obj<'_>) = session.extract()?;
    let uid = user.getattr("id")?;
    if !app
        .getattr("email_accounts")?
        .call_method1("has_email", (&uid,))?
        .is_truthy()?
    {
        return redirect("/account/email");
    }
    let digest = app.getattr("security")?.call_method1("digest", (cookie,))?;
    let lock = app
        .getattr("screenlock")?
        .call_method1("snapshot", (uid, digest, csrf, "security"))?;
    let template = auth.call_method1("page", ("index.html",))?;
    let page = page_field(
        template.extract()?,
        "{{lock_state}}",
        default_json(&lock)?.extract()?,
    );
    app.call_method(
        "HTMLResponse",
        (page,),
        Some(&obj!(py,"headers"=>obj!(py,"Cache-Control"=>"no-store"))),
    )
}

#[pyfunction]
fn service_http_response(app: Value, request: Value, next: Value) -> Task {
    Task::new(move |io| async move {
        let response = io
            .wait(|py| {
                app.bind(py)
                    .getattr("chat_shares")?
                    .call_method1("public_guard", (&request, next))
            })
            .await?;
        Python::attach(|py| {
            let m = app.bind(py);
            let request = request.bind(py);
            let path = request.getattr("url")?.getattr("path")?;
            let path = path.extract::<&str>()?;
            let assets = if path.starts_with("/static/") {
                Some((
                    request.getattr("query_params")?.contains("v")?,
                    response.getattr(py, "status_code")?.extract(py)?,
                    m.getattr("STATIC_VERSION")?.extract()?,
                    m.getattr("VERSIONED")?.extract()?,
                ))
            } else {
                None
            };
            response_headers(
                &response.bind(py).getattr("headers")?,
                path,
                &m.getattr("chat_shares")?.getattr("PUBLIC_HEADERS")?,
                &m.getattr("email_accounts")?.getattr("PUBLIC_HEADERS")?,
                m.getattr("CSP")?.extract()?,
                &m.getattr("cleaner_manual")?.getattr("workspace_origin")?,
                assets,
            )?;
            Ok(response)
        })
    })
}

#[pyfunction]
fn session_check_body(request: &Obj<'_>) -> PyResult<()> {
    let py = request.py();
    let auth = py.import("auth")?;
    let status = session_revalidate(
        request,
        &auth.getattr("COOKIE")?,
        &auth.getattr("SCREEN_LOCK_PATHS")?,
        &auth.getattr("_live")?,
        &auth.getattr("lock_policy")?,
        &auth.getattr("require_admin")?,
    )?;
    let error = match status {
        401 => auth.call_method1(
            "HTTPException",
            (status, obj!(py,"code"=>"login","message"=>"нужен вход")),
        )?,
        423 => {
            let detail = obj!(py,"code"=>"screen_locked","message"=>"студия заперта");
            let options = obj!(py,"headers"=>obj!(py,"Cache-Control"=>"no-store"));
            auth.call_method("HTTPException", (status, detail), Some(&options))?
        }
        _ => return Ok(()),
    };
    Err(PyErr::from_value(error))
}

#[pyfunction]
fn session_login_request(request: Value) -> Task {
    Task::new(move |io| async move {
        let (ip, foreign) = Python::attach(|py| -> PyResult<_> {
            let auth = py.import("auth")?;
            let ip = auth.call_method1("client_ip", (&request,))?;
            Ok((
                ip.unbind(),
                auth.call_method1("foreign_origin", (&request,))?
                    .is_truthy()?,
            ))
        })?;
        let body = if foreign {
            Python::attach(|py| py.None())
        } else {
            io.wait(|py| {
                let auth = py.import("auth")?;
                auth.call_method1("small_body", (&request, auth.getattr("LOGIN_BODY_MAX")?))
            })
            .await?
        };
        io.wait(|py| {
            let submit = login_submit(
                request.bind(py),
                ip.bind(py),
                foreign,
                body.bind(py).extract()?,
            )?;
            py.import("studio_native")?
                .call_method1("execute", (submit,))
        })
        .await
    })
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(service_index, m)?)?;
    m.add_function(wrap_pyfunction!(service_http_response, m)?)?;
    m.add_function(wrap_pyfunction!(session_check_body, m)?)?;
    m.add_function(wrap_pyfunction!(session_login_request, m)?)?;
    Ok(())
}
