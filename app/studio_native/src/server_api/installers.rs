//! Пакеты моста, одноразовая установка и отзыв устройства.
use super::{Dict, db, now, reject, uid};
use crate::{
    async_task::{Task, Value},
    bridge_access::bridge_device,
    bridge_connections::bridge_install_command,
    file_intake::{android_package, desktop_package},
    sqlite::Obj,
};
use pyo3::prelude::*;
use pyo3::types::PyDict;

fn agents(py: Python<'_>) -> PyResult<Bound<'_, PyModule>> {
    py.import("agents")
}
fn release(py: Python<'_>) -> PyResult<Bound<'_, PyModule>> {
    py.import("agent_release")
}

#[pyfunction]
fn installer_android_package(py: Python<'_>) -> PyResult<Option<(Obj<'_>, Obj<'_>)>> {
    let m = release(py)?;
    android_package(&m.getattr("APK")?, &m.getattr("_android")?)
}

#[pyfunction]
fn installer_android_version(py: Python<'_>) -> PyResult<Option<Obj<'_>>> {
    let published = release(py)?.call_method0("android_package")?;
    if published.is_truthy()? {
        Ok(Some(published.get_item(1)?))
    } else {
        Ok(None)
    }
}

#[pyfunction]
fn installer_desktop_package<'py>(path: &Obj<'py>) -> PyResult<Option<Obj<'py>>> {
    let m = release(path.py())?;
    desktop_package(
        path,
        m.getattr("MAX_PACKAGE")?.extract()?,
        &m.getattr("_read")?,
        &m.getattr("zipfile")?.getattr("BadZipFile")?,
    )
}

#[pyfunction]
fn installer_device<'py>(request: &Obj<'py>) -> PyResult<Option<Obj<'py>>> {
    let py = request.py();
    let header = request
        .getattr("headers")?
        .call_method1("get", ("authorization", ""))?;
    bridge_device(
        &db(py)?,
        header.extract()?,
        "active",
        &py.import("security")?.getattr("digest")?,
    )
}

#[pyfunction]
fn installer_remove_device(request: Value, aid: Option<i64>) -> Task {
    Task::new(move |io| async move {
        io.wait(|py| {
            let devices = agents(py)?.getattr("_devices")?;
            let auth = py.import("auth")?;
            let bridge = py.import("bridge")?;
            let id = if let Some(id) = aid {
                devices.call_method1(
                    "revoke",
                    (db(py)?, request, id, &bridge, auth.getattr("client_ip")?),
                )?;
                id
            } else {
                devices
                    .call_method1(
                        "unenroll",
                        (
                            db(py)?,
                            request,
                            auth,
                            py.import("security")?.getattr("digest")?,
                            bridge.getattr("record")?,
                        ),
                    )?
                    .extract()?
            };
            bridge.call_method1("drop", (id,))
        })
        .await?;
        Ok(Python::attach(|py| py.None()))
    })
}

#[pyfunction]
fn installer_android_file() -> Task {
    Task::new(move |io| async move {
        let package = io
            .wait(|py| {
                py.import("asyncio")?
                    .call_method1("to_thread", (release(py)?.getattr("android_package")?,))
            })
            .await?;
        Python::attach(|py| {
            if !package.is_truthy(py)? {
                return reject(py, 404, "no_agent", "Нет проверенного выпуска для Android");
            }
            let options = obj!(py,"media_type"=>"application/vnd.android.package-archive",
                "filename"=>release(py)?.getattr("APK")?.getattr("name")?,"headers"=>obj!(py,"Cache-Control"=>"no-store"));
            agents(py)?
                .call_method(
                    "FileResponse",
                    (package.bind(py).get_item(0)?,),
                    Some(&options),
                )
                .map(Bound::unbind)
        })
    })
}

#[pyfunction]
fn installer_response<'py>(package: &Obj<'py>) -> PyResult<Obj<'py>> {
    let py = package.py();
    let options = obj!(py,"media_type"=>"application/octet-stream","filename"=>package.getattr("name")?,
        "headers"=>obj!(py,"Cache-Control"=>"private, no-cache"));
    agents(py)?.call_method("FileResponse", (package,), Some(&options))
}

#[pyfunction]
fn installer_package_request(request: Value, update: bool) -> Task {
    Task::new(move |io| async move {
        let result = Python::attach(|py| -> PyResult<Option<Value>> {
            let m = agents(py)?;
            let devices = m.getattr("_devices")?;
            let selected = if update {
                let packages = (
                    m.getattr("AGENT_ZIP")?,
                    m.getattr("AGENT_MACOS")?,
                    m.getattr("AGENT_ANTIGRAVITY")?,
                );
                devices.call_method1(
                    "update",
                    (
                        &request,
                        m.getattr("_device")?,
                        py.import("auth")?,
                        packages,
                    ),
                )?
            } else {
                let packages = (
                    m.getattr("AGENT_SETUP")?,
                    m.getattr("AGENT_MACOS")?,
                    m.getattr("AGENT_LINUX")?,
                );
                devices.call_method1("download", (&request, packages))?
            };
            if selected.is_none() {
                return Ok(None);
            }
            let response = if update {
                m.call_method("FileResponse",(selected.get_item(0)?,),Some(&obj!(py,"media_type"=>selected.get_item(1)?,"headers"=>obj!(py,"Cache-Control"=>"no-store"))))?
            } else {
                let response = m.call_method1("_installer_file", (selected,))?;
                m.getattr("log")?.call_method1(
                    "info",
                    ("пользователь %d: скачан мост", uid(request.bind(py))?),
                )?;
                response
            };
            Ok(Some(response.unbind()))
        })?;
        match result {
            Some(r) => Ok(r),
            None => io.wait(|py| agents(py)?.call_method0("_apk")).await,
        }
    })
}

#[pyfunction]
fn installer_linux_command<'py>(request: &Obj<'py>) -> PyResult<Dict<'py>> {
    let py = request.py();
    let m = agents(py)?;
    let command = bridge_install_command(
        &request.getattr("state")?.getattr("digest")?,
        &now(py)?,
        py.import("state")?
            .getattr("CFG")?
            .getattr("origin")?
            .extract()?,
        m.getattr("LINUX_INSTALL_PATH")?.extract()?,
        &py.import("security")?.getattr("encrypt")?,
        &py.import("shlex")?.getattr("quote")?,
    )?;
    Ok(obj!(py,"command"=>command))
}

#[pyfunction]
fn installer_linux_file<'py>(request: &Obj<'py>) -> PyResult<Obj<'py>> {
    let py = request.py();
    let m = agents(py)?;
    let package = m.getattr("AGENT_LINUX")?;
    let checks = (
        py.import("security")?.getattr("decrypt")?,
        py.import("email_accounts")?.getattr("has_email")?,
        py.import("lock_policy")?.getattr("locked")?,
        m.getattr("InvalidToken")?,
    );
    m.getattr("_devices")?.call_method1(
        "linux_installer",
        (
            db(py)?,
            request,
            (now(py)?, m.getattr("INSTALL_TTL")?),
            checks,
            py.import("auth")?,
            &package,
        ),
    )?;
    let response = m.call_method1("_installer_file", (package,))?;
    response
        .getattr("headers")?
        .set_item("Cache-Control", "no-store")?;
    Ok(response)
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    functions!(
        m,
        installer_android_package,
        installer_android_version,
        installer_desktop_package,
        installer_device,
        installer_remove_device,
        installer_android_file,
        installer_response,
        installer_package_request,
        installer_linux_command,
        installer_linux_file
    )
}
