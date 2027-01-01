//! Ввод настроек, личные разрешения и работа с очередью медиатеки.
use crate::{
    async_task::{Task, Value},
    inputs::library_path,
    library::library_selected,
    media_workbench::media_confirm,
    sqlite::Obj,
    transfer_settings::media_save_cookies,
    translation_intake::fail,
    workbench_jobs::media_stop_job,
    workbench_upload::media_start_job,
    worker_files::worker_stage,
    worker_operations::workbench_results,
};
use pyo3::IntoPyObjectExt;
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PySet};

fn uid<'py>(request: &Obj<'py>) -> PyResult<Obj<'py>> {
    request.getattr("state")?.getattr("user")?.getattr("id")
}

#[pyfunction]
fn workbench_relative<'py>(name: &Obj<'py>) -> PyResult<Obj<'py>> {
    let app = name.py().import("media_workbench")?;
    if !library_path(name) {
        return fail(
            &app.getattr("HTTPException")?,
            422,
            "name",
            "Недопустимое имя файла или папки",
        );
    }
    app.call_method1("PurePosixPath", (name,))
}

#[pyfunction]
fn workbench_library_root(py: Python<'_>) -> PyResult<Obj<'_>> {
    let app = py.import("media_workbench")?;
    let path = app.getattr("spool")?.call_method0("root")?;
    if path.is_none() {
        return fail(
            &app.getattr("HTTPException")?,
            503,
            "media_worker",
            "Обработчик медиа на сервере недоступен",
        );
    }
    Ok(path)
}

#[pyfunction]
fn library_checked_selection<'py>(
    entries: &Bound<'py, PyDict>,
    ids: Vec<String>,
) -> PyResult<Bound<'py, PyDict>> {
    let py = entries.py();
    match library_selected(py, entries, ids) {
        Err(e) if e.is_instance_of::<PyValueError>(py) => Err(PyErr::from_value(
            py.import("media_library")?.call_method0("Conflict")?,
        )),
        other => other,
    }
}

#[pyfunction]
fn workbench_decode_secret<'py>(blob: &Obj<'py>) -> PyResult<Obj<'py>> {
    let py = blob.py();
    let app = py.import("media_proxy")?;
    if blob.is_truthy()? {
        match app.getattr("security")?.call_method1("decrypt", (blob,)) {
            Err(e) if e.is_instance(py, &app.getattr("InvalidToken")?) => (),
            result => return result,
        }
    }
    "".into_bound_py_any(py)
}

#[pyfunction]
fn workbench_settings_form(request: Value, preset: bool) -> Task {
    Task::new(move |io| async move {
        let module = if preset {
            "media_workbench"
        } else {
            "media_proxy"
        };
        let input = io
            .wait(|py| {
                py.import(module)?
                    .getattr("forms")?
                    .call_method1("read_body", (&request, 8192))
            })
            .await;
        Python::attach(|py| {
            let app = py.import(module)?;
            let model = app.getattr(if preset {
                "EditPreset"
            } else {
                "ProxySettings"
            })?;
            let body =
                match input.and_then(|data| model.call_method1("model_validate_json", (data,))) {
                    Err(e) if e.is_instance(py, &app.getattr("ValidationError")?) => {
                        let (code, message) = if preset {
                            ("input", "Проверьте имя и параметры пресета")
                        } else {
                            ("media_proxy_url", "Проверьте адрес прокси")
                        };
                        return fail(&app.getattr("HTTPException")?, 422, code, message);
                    }
                    other => other?,
                };
            if !preset {
                return body.getattr("proxy_url").map(Bound::unbind);
            }
            let options = obj!(py, "mode"=>"json", "exclude"=>PySet::new(py, ["name"])?);
            let settings = body.call_method("model_dump", (), Some(&options))?;
            app.getattr("presets")?
                .call_method1(
                    "save",
                    (
                        uid(request.bind(py))?,
                        app.getattr("PRESET_SECTION")?,
                        body.getattr("name")?,
                        settings,
                    ),
                )
                .map(Bound::unbind)
        })
    })
}

#[pyfunction]
fn workbench_set_cookies(uid: &Obj<'_>, data: &[u8]) -> PyResult<()> {
    let app = uid.py().import("media_proxy")?;
    if !media_save_cookies(
        &app.getattr("state")?.getattr("DB")?,
        uid,
        data,
        &app.getattr("security")?.getattr("encrypt")?,
    )? {
        return fail(
            &app.getattr("HTTPException")?,
            422,
            "cookies",
            "Нужны cookies YouTube в формате Netscape",
        );
    }
    Ok(())
}

#[pyfunction]
fn workbench_store_settings(request: Value, cookies: bool) -> Task {
    Task::new(move |io| async move {
        let data = io
            .wait(|py| {
                let app = py.import("media_workbench")?;
                if cookies {
                    let maximum = app.getattr("spool")?.getattr("COOKIE_MAX")?;
                    app.getattr("forms")?
                        .call_method1("read_body", (&request, maximum))
                } else {
                    app.getattr("media_proxy")?
                        .call_method1("read_url", (&request,))
                }
            })
            .await?;
        Python::attach(|py| {
            let app = py.import("media_workbench")?;
            let proxy = app.getattr("media_proxy")?;
            if cookies {
                app.getattr("auth")?.call_method1("recheck", (&request,))?;
                let user = uid(request.bind(py))?;
                app.getattr("operations")?.call_method1("check", (&user,))?;
                proxy.call_method1("save_youtube_cookies", (user, data))?;
                return Ok(py.None());
            }
            let personal = proxy.call_method1("save_personal", (uid(request.bind(py))?, data))?;
            Ok(obj!(py, "personal_proxy"=>personal).into_any().unbind())
        })
    })
}

#[pyfunction]
fn workbench_owner_settings(user: i64) -> Task {
    Task::new(move |io| async move {
        let personal = Python::attach(|py| {
            let proxy = py.import("media_proxy")?;
            proxy
                .call_method1("unseal", (proxy.call_method1("personal_sealed", (user,))?,))
                .map(Bound::unbind)
        })?;
        let current = io
            .wait(|py| py.import("media_workbench")?.call_method0("capabilities"))
            .await?;
        Python::attach(|py| {
            let fields = current.bind(py).cast::<PyDict>()?.copy()?;
            fields.set_item(
                "personal_proxy",
                py.import("media_proxy")?
                    .call_method1("address", (personal,))?,
            )?;
            Ok(fields.into_any().unbind())
        })
    })
}

#[pyfunction]
#[pyo3(signature=(folder, job, *, phase="uploading"))]
fn workbench_stage_request<'py>(
    folder: &Obj<'py>,
    job: &Obj<'py>,
    phase: &str,
) -> PyResult<Obj<'py>> {
    let app = folder.py().import("media_workbench")?;
    worker_stage(
        folder,
        job,
        phase,
        &app.getattr("spool")?,
        &app.getattr("media_proxy")?.getattr("youtube_cookies")?,
        &app.getattr("fail")?,
        &app.getattr("_job_metadata")?,
    )?;
    app.call_method1("describe", (folder, job))
}

#[pyfunction]
fn workbench_check_limits(download: &Obj<'_>, confirmed: bool) -> PyResult<()> {
    let app = download.py().import("media_workbench")?;
    if let Some(error) =
        media_confirm(download, confirmed, &app.getattr("os")?.getattr("environ")?)?
    {
        app.call_method1("fail", error)?;
    }
    Ok(())
}

#[pyfunction]
fn has_inputs(path: &Obj<'_>) -> PyResult<bool> {
    let py = path.py();
    let spool = py.import("media_spool")?;
    let folder = spool
        .call_method1("work", (path,))?
        .call_method1("joinpath", ("inputs",))?;
    let files = spool.call_method1("files", (folder,))?;
    py.import("builtins")?
        .call_method1("any", (files,))?
        .is_truthy()
}

#[pyfunction]
fn workbench_start_job<'py>(request: &Obj<'py>, ident: &Obj<'py>) -> PyResult<Obj<'py>> {
    let py = request.py();
    let app = py.import("media_workbench")?;
    app.getattr("operations")?
        .call_method1("check", (uid(request)?,))?;
    let (path, job): (Obj, Obj) = app.call_method1("owned", (request, ident))?.extract()?;
    let files = py
        .import("functools")?
        .call_method1("partial", (wrap_pyfunction!(has_inputs, py)?, &path))?;
    media_start_job(
        &path,
        &job,
        &app.getattr("spool")?,
        &app.getattr("uploading")?,
        &files,
        &app.getattr("HTTPException")?,
    )?;
    app.call_method1("describe", (path, job))
}

#[pyfunction]
fn workbench_status_request(request: Value, ident: Value, offset: Value) -> Task {
    Task::new(move |io| async move {
        io.wait(|py| {
            let app = py.import("media_workbench")?;
            let (path, job): (Obj, Obj) = app.call_method1("owned", (request, ident))?.extract()?;
            let offset = if offset.bind(py).lt(0)? {
                0.into_py_any(py)?
            } else {
                offset
            };
            let options = obj!(py, "details"=>true, "offset"=>offset);
            app.getattr("asyncio")?.call_method(
                "to_thread",
                (app.getattr("describe")?, path, job),
                Some(&options),
            )
        })
        .await
    })
}

#[pyfunction]
fn workbench_stop_job(request: &Obj<'_>, ident: &Obj<'_>, uploading_only: bool) -> PyResult<()> {
    let app = request.py().import("media_workbench")?;
    let job = app.call_method1("owned", (request, ident))?;
    media_stop_job(
        &job.get_item(0)?,
        uploading_only,
        &app.getattr("STAGED")?,
        &app.getattr("spool")?,
        &app.getattr("BROKER")?,
    )
}

#[pyfunction]
fn workbench_finished_file<'py>(
    request: &Obj<'py>,
    ident: &Obj<'py>,
    file: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    let app = request.py().import("media_workbench")?;
    let path = app.call_method1("owned", (request, ident))?.get_item(0)?;
    let names = workbench_results(&path, &app.getattr("spool")?, true, &app.getattr("fail")?)?;
    app.call_method1("result_asset", (path, names, file))
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(workbench_relative, m)?)?;
    m.add_function(wrap_pyfunction!(workbench_library_root, m)?)?;
    m.add_function(wrap_pyfunction!(library_checked_selection, m)?)?;
    m.add_function(wrap_pyfunction!(workbench_decode_secret, m)?)?;
    m.add_function(wrap_pyfunction!(workbench_settings_form, m)?)?;
    m.add_function(wrap_pyfunction!(workbench_set_cookies, m)?)?;
    m.add_function(wrap_pyfunction!(workbench_store_settings, m)?)?;
    m.add_function(wrap_pyfunction!(workbench_owner_settings, m)?)?;
    m.add_function(wrap_pyfunction!(workbench_stage_request, m)?)?;
    m.add_function(wrap_pyfunction!(workbench_check_limits, m)?)?;
    m.add_function(wrap_pyfunction!(workbench_start_job, m)?)?;
    m.add_function(wrap_pyfunction!(workbench_status_request, m)?)?;
    m.add_function(wrap_pyfunction!(workbench_stop_job, m)?)?;
    m.add_function(wrap_pyfunction!(workbench_finished_file, m)?)
}
