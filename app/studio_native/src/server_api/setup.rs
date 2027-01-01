//! Параметры запуска, идентификатор выпуска, состояние HTTPS и служебные страницы.
use super::{Dict, http};
use crate::{
    admin_flow::https_exchange,
    async_task::{Task, Value},
    directory_settings::https_public,
    http_views::invalid_request,
    server_fields::{studio_instance, studio_revision},
    service_security::{service_configuration, service_https_status, service_oidc_config},
    sqlite::Obj,
};
use pyo3::exceptions::{
    PyFileNotFoundError, PyNotImplementedError, PyOSError, PyRuntimeError, PyTypeError,
    PyValueError,
};
use pyo3::prelude::*;
use pyo3::types::PyDict;

fn env(py: Python<'_>) -> PyResult<Obj<'_>> {
    py.import("os")?.getattr("environ")
}
fn cfg(py: Python<'_>) -> PyResult<Obj<'_>> {
    py.import("state")?.getattr("CFG")
}

#[pyfunction]
fn studio_data_key_check(key: &Obj<'_>) -> PyResult<()> {
    let py = key.py();
    match py.import("config")?.call_method1("Fernet", (key,)) {
        Err(e) if e.is_instance_of::<PyTypeError>(py) || e.is_instance_of::<PyValueError>(py) => {
            let error =
                PyRuntimeError::new_err("STUDIO_DATA_KEY — не ключ Fernet (32 байта в base64url)");
            error.value(py).setattr("__suppress_context__", true)?;
            Err(error)
        }
        result => result.map(drop),
    }
}

#[pyfunction]
fn studio_cleaner_oidc<'py>(py: Python<'py>, origin: &str) -> PyResult<Option<Obj<'py>>> {
    let m = py.import("config")?;
    let fields = m.getattr("OIDC_ENV")?;
    service_oidc_config(
        &env(py)?,
        fields.extract()?,
        origin,
        &m.getattr("urlsplit")?,
        &m.getattr("CleanerOidc")?,
        (
            m.getattr("b64decode")?,
            m.getattr("load_pem_private_key")?,
            m.getattr("UnsupportedAlgorithm")?,
            m.getattr("RSAPrivateKey")?,
        ),
    )
}

#[pyfunction]
fn studio_configuration(py: Python<'_>) -> PyResult<Obj<'_>> {
    let m = py.import("config")?;
    service_configuration(
        &env(py)?,
        m.getattr("REQUIRED")?.extract()?,
        &m.getattr("_validate_key")?,
        &m.getattr("Path")?,
        &m.getattr("Config")?,
        &m.getattr("_cleaner_oidc")?,
    )
}

#[pyfunction]
fn studio_deployed_revision(path: &Obj<'_>) -> PyResult<String> {
    let py = path.py();
    let mut revision = env(py)?.call_method1("get", ("STUDIO_REVISION", ""))?;
    if !revision.is_truthy()? {
        match path.call_method("read_text", (), Some(&obj!(py,"encoding"=>"ascii"))) {
            Err(e) if e.is_instance_of::<PyFileNotFoundError>(py) => (),
            result => revision = result?.call_method0("strip")?,
        }
    }
    Ok(studio_revision(revision.extract()?).to_owned())
}

#[pyfunction]
fn studio_https_status(py: Python<'_>) -> PyResult<Dict<'_>> {
    service_https_status(
        cfg(py)?.getattr("managed_https")?.extract()?,
        &py.import("site_https")?.getattr("HOST_DIR")?,
    )
}

#[pyfunction]
fn studio_https_origin(py: Python<'_>) -> PyResult<Obj<'_>> {
    py.import("site_https")?
        .call_method0("status")?
        .call_method1("get", ("origin", ""))
}

#[pyfunction]
fn studio_https_settings(py: Python<'_>) -> PyResult<Dict<'_>> {
    let cfg = cfg(py)?;
    if !cfg.getattr("managed_https")?.is_truthy()? {
        return Err(PyErr::from_value(http(py)?.call1((404,))?));
    }
    https_public(
        cfg.getattr("origin")?.extract()?,
        py.import("site_https")?.call_method0("status")?.cast()?,
    )
}

#[pyfunction]
fn studio_apply_https(payload: Value) -> Task {
    Task::new(move |io| async move {
        let result = io
            .wait(|py| {
                let adapter = py.import("studio_native")?;
                let timeout = py.import("asyncio")?.call_method1("timeout", (40,))?;
                adapter.call_method1(
                    "scoped",
                    (
                        timeout,
                        adapter.getattr("execute")?,
                        https_exchange(payload),
                    ),
                )
            })
            .await;
        Python::attach(|py| match result {
            Err(e)
                if e.is_instance_of::<PyOSError>(py)
                    || e.is_instance_of::<PyValueError>(py)
                    || e.is_instance_of::<PyNotImplementedError>(py) =>
            {
                Ok(obj!(py,"error"=>"unavailable").into_any().unbind())
            }
            other => other,
        })
    })
}

#[pyfunction]
fn studio_health<'py>(app: &Obj<'py>) -> PyResult<Dict<'py>> {
    let py = app.py();
    let r = app.getattr("release")?;
    Ok(
        obj!(py,"status"=>"ok","version"=>r.getattr("VERSION")?,"static"=>app.getattr("STATIC_VERSION")?,
        "revision"=>r.getattr("REVISION")?,"instance"=>studio_instance(cfg(py)?.getattr("origin")?.extract()?)),
    )
}

#[pyfunction]
fn studio_validation_error<'py>(app: &Obj<'py>, exc: &Obj<'py>) -> PyResult<Obj<'py>> {
    let py = app.py();
    let mail = app.getattr("email_accounts")?;
    let detail = invalid_request(
        exc.call_method0("errors")?.cast()?,
        &mail.getattr("BadEmail")?,
        mail.getattr("BAD_EMAIL")?.extract()?,
        app.getattr("chat")?.getattr("ATTACHMENTS")?.extract()?,
    )?;
    app.call_method(
        "JSONResponse",
        (detail,),
        Some(&obj!(py,"status_code"=>422)),
    )
}

#[pyfunction]
fn studio_public_asset<'py>(app: &Obj<'py>, name: &str) -> PyResult<Obj<'py>> {
    let py = app.py();
    let headers = obj!(py,"Cache-Control"=>"no-cache");
    let auth = app.getattr("auth")?;
    let (response, data, mime) = match name {
        "robots.txt" => ("Response", app.getattr("ROBOTS")?, "text/plain"),
        "sw.js" => {
            headers.set_item("Service-Worker-Allowed", "/")?;
            ("Response", app.getattr("SW_BODY")?, "text/javascript")
        }
        "offline.html" => (
            "HTMLResponse",
            auth.call_method1("page", (name,))?,
            "text/html",
        ),
        "manifest.webmanifest" | "manifest.en.webmanifest" => (
            "FileResponse",
            auth.getattr("STATIC")?.call_method1("joinpath", (name,))?,
            "application/manifest+json",
        ),
        "apple-touch-icon.png" | "favicon.ico" => {
            let mime = if name.ends_with("png") {
                "image/png"
            } else {
                "image/x-icon"
            };
            (
                "FileResponse",
                auth.getattr("STATIC")?
                    .call_method1("joinpath", ("icons", name))?,
                mime,
            )
        }
        _ => return Err(PyErr::from_value(http(py)?.call1((404,))?)),
    };
    app.call_method(
        response,
        (data,),
        Some(&obj!(py,"headers"=>headers,"media_type"=>mime)),
    )
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    functions!(
        m,
        studio_data_key_check,
        studio_cleaner_oidc,
        studio_configuration,
        studio_deployed_revision,
        studio_https_status,
        studio_https_origin,
        studio_https_settings,
        studio_apply_https,
        studio_health,
        studio_validation_error,
        studio_public_asset
    )
}
