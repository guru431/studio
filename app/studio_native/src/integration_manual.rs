//! Ручная очистка. После ответа Cleaner проверяем прежнюю запись и владельца подключения.
use crate::async_task::{Task, Value};
use crate::cleaner_data::cleaner_manual_chats;
use crate::cleaner_gateway::{cleaner_manual_draft, cleaner_manual_settings};
use crate::cleaner_records::{
    cleaner_cancel_manual, cleaner_manual_delete,
    manual::{CleanerManualRequest, cleaner_confirm_manual},
};
use crate::cleaner_store::cleaner_manual_list;
use crate::sqlite::Obj;
use pyo3::IntoPyObjectExt;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList};

fn db(py: Python<'_>) -> PyResult<Obj<'_>> {
    py.import("state")?.getattr("DB")
}

#[pyfunction]
fn cleaner_manual_request(
    request: Value,
    chat: Option<String>,
    method: String,
    suffix: String,
    options: Py<PyDict>,
) -> Task {
    Task::new(move |io| async move {
        let plan = Python::attach(|py| {
            let app = py.import("cleaner_manual")?;
            let hooks = (
                app.getattr("_credentials")?,
                app.getattr("_studio_token")?,
                app.getattr("_secret")?,
            );
            let checks = (
                app.getattr("operations")?.getattr("check")?,
                app.getattr("HTTPException")?,
            );
            CleanerManualRequest::new(
                &db(py)?,
                request.bind(py),
                chat,
                &suffix,
                &app.getattr("_STUDIO_CONNECTION")?,
                hooks,
                checks,
            )
        })?;
        let result = io
            .wait(|py| {
                let args = (&plan.uid, &plan.address, &plan.token, &method, &plan.path);
                py.import("cleaner_manual")?
                    .call_method("_call", args, Some(options.bind(py)))
            })
            .await?;
        Python::attach(|py| {
            let app = py.import("cleaner_manual")?;
            let hooks = (
                app.getattr("operations")?.getattr("check")?,
                app.getattr("cleaner_client")?.getattr("refused")?,
                app.getattr("HTTPException")?,
            );
            let data = plan.finish(&db(py)?, &method, result.bind(py).cast()?, hooks)?;
            (plan.address, data).into_py_any(py)
        })
    })
}

#[pyfunction]
fn cleaner_save_access(request: Value, uid: Value, body: Value) -> Task {
    Task::new(move |io| async move {
        let (address, key, current) = Python::attach(|py| {
            let app = py.import("cleaner_manual")?;
            app.getattr("operations")?.call_method1("check", (&uid,))?;
            let (address, key, current) = cleaner_manual_settings(
                uid.bind(py),
                body.bind(py),
                &app.getattr("connections")?,
                &app.getattr("httpx")?.getattr("URL")?,
                &app.getattr("_active")?,
                &app.getattr("_secret")?,
            )?;
            Ok::<_, PyErr>((address.unbind(), key.unbind(), current.unbind()))
        })?;
        let reply = io
            .wait(|py| {
                py.import("cleaner_manual")?
                    .call_method1("_call", (&uid, &address, &key, "GET", "/access"))
            })
            .await?;
        Python::attach(|py| {
            let app = py.import("cleaner_manual")?;
            app.getattr("auth")?.call_method1("recheck", (request,))?;
            let hooks = (
                app.getattr("operations")?.getattr("check")?,
                app.getattr("cleaner_client")?.getattr("refused")?,
                app.getattr("security")?.getattr("encrypt")?,
            );
            let settings = (
                address.into_bound(py),
                key.into_bound(py),
                current.into_bound(py),
            );
            cleaner_confirm_manual(
                &db(py)?,
                uid.bind(py),
                reply.bind(py).cast()?,
                settings,
                hooks,
            )?;
            app.call_method1("_access_status", (uid,))
                .map(Bound::unbind)
        })
    })
}

#[pyfunction]
fn cleaner_list_manual(request: Value, uid: Value, unified: bool) -> Task {
    Task::new(move |io| async move {
        let access = Python::attach(|py| {
            py.import("cleaner_manual")?
                .call_method1("_access_status", (&uid,))
                .map(Bound::unbind)
        })?;
        if !unified {
            return Python::attach(|py| {
                Ok(
                    cleaner_manual_list(&db(py)?, uid.bind(py), access.bind(py).cast()?)?
                        .into_any()
                        .unbind(),
                )
            });
        }
        let items = if Python::attach(|py| access.bind(py).get_item("configured")?.is_truthy())? {
            let reply = io
                .wait(|py| {
                    let app = py.import("cleaner_manual")?;
                    let timeout = app.getattr("httpx")?.call_method(
                        "Timeout",
                        (10,),
                        Some(&obj!(py,"connect"=>3)),
                    )?;
                    app.call_method(
                        "_current_call",
                        (request, "GET", "/chats"),
                        Some(&obj!(py,"timeout"=>timeout)),
                    )
                })
                .await?;
            Python::attach(|py| {
                reply
                    .bind(py)
                    .get_item(1)?
                    .call_method1("get", ("items", PyList::empty(py)))
                    .map(Bound::unbind)
            })?
        } else {
            Python::attach(|py| PyList::empty(py).into_any().unbind())
        };
        Python::attach(|py| {
            let origin = py
                .import("cleaner_manual")?
                .call_method0("workspace_origin")?;
            Ok(cleaner_manual_chats(
                access.bind(py).cast()?,
                items.bind(py),
                Some(origin.extract()?),
            )?
            .into_any()
            .unbind())
        })
    })
}

#[pyfunction]
fn cleaner_create_manual(request: Value, uid: Value, dialog: Option<Value>, uuid: Value) -> Task {
    Task::new(move |io| async move {
        let id = Python::attach(|py| {
            let app = py.import("cleaner_manual")?;
            app.getattr("operations")?.call_method1("check", (&uid,))?;
            uuid.bind(py).call0()?.getattr("hex").map(Bound::unbind)
        })?;
        if let Some(dialog) = dialog {
            io.wait(|py| {
                let body = obj!(py, "id"=>&id, "title"=>dialog.getattr(py,"title")?);
                let options = obj!(py, "json"=>body);
                py.import("cleaner_manual")?.call_method(
                    "_current_call",
                    (request, "PUT", "/chats"),
                    Some(&options),
                )
            })
            .await?;
        } else {
            let (created, base, token, body, encrypted) = Python::attach(|py| {
                let app = py.import("cleaner_manual")?;
                let created = app.getattr("clock")?.call_method0("NOW")?;
                let credentials = app.call_method1("_credentials", (&request, &uid))?;
                let address = credentials.get_item(0)?;
                let token = credentials.get_item(1)?;
                let (body, encrypted) = cleaner_manual_draft(
                    &db(py)?,
                    id.bind(py),
                    uid.bind(py),
                    &created,
                    credentials.extract()?,
                    &app.getattr("_STUDIO_CONNECTION")?,
                    &app.getattr("security")?,
                )?;
                Ok::<_, PyErr>((
                    created.unbind(),
                    address.unbind(),
                    token.unbind(),
                    body.unbind(),
                    encrypted.unbind(),
                ))
            })?;
            let sent = io
                .wait(|py| {
                    let options = obj!(py,"json"=>body);
                    py.import("cleaner_manual")?.call_method(
                        "_call",
                        (&uid, &base, token, "PUT", "/chats"),
                        Some(&options),
                    )
                })
                .await;
            Python::attach(|py| {
                let app = py.import("cleaner_manual")?;
                let result = sent.and_then(|_| {
                    app.getattr("operations")?.call_method1("check", (&uid,))?;
                    app.call_method1("_context", (&uid, &id)).map(drop)
                });
                if let Err(e) = result {
                    // Запрос мог достичь Cleaner до обрыва. Отзываем и локальную запись, и удалённый контекст.
                    cleaner_cancel_manual(
                        &db(py)?,
                        id.bind(py),
                        uid.bind(py),
                        base.bind(py),
                        encrypted.bind(py),
                        created.bind(py),
                    )?;
                    return Err(e);
                }
                Ok(())
            })?;
        }
        Python::attach(|py| Ok(obj!(py,"id"=>id).into_any().unbind()))
    })
}

#[pyfunction]
fn cleaner_delete_manual(request: Value, uid: Value, id: Value, unified: bool) -> Task {
    Task::new(move |io| async move {
        if unified {
            io.wait(|py| {
                py.import("cleaner_manual")?
                    .call_method1("_chat", (request, &id, "DELETE"))
            })
            .await?;
        } else {
            Python::attach(|py| {
                py.import("cleaner_manual")?
                    .call_method1("_context", (&uid, &id))
                    .map(drop)
            })?;
        }
        Python::attach(|py| {
            cleaner_manual_delete(&db(py)?, id.bind(py), uid.bind(py))?;
            Ok(py.None())
        })
    })
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(cleaner_manual_request, m)?)?;
    m.add_function(wrap_pyfunction!(cleaner_save_access, m)?)?;
    m.add_function(wrap_pyfunction!(cleaner_list_manual, m)?)?;
    m.add_function(wrap_pyfunction!(cleaner_create_manual, m)?)?;
    m.add_function(wrap_pyfunction!(cleaner_delete_manual, m)?)?;
    Ok(())
}
