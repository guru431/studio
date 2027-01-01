//! Запись параметров, возврат из проекта, продолжение с итогом и удаление.
//! Сетевые проверки модели и ожидание потоков идут вне транзакций.
use super::Reply;
use crate::async_task::{Io, Task, Value};
use crate::chat_delivery::{chat_cancel_finish, chat_cancel_tasks};
use crate::chat_settings::{
    chat_apply_changes, chat_change_input, chat_change_target, chat_create_record,
    chat_return_inbox,
};
use crate::chat_submission::rejected;
use crate::dialog_copies::dialog_finish_summary;
use crate::dialog_state::{dialog_mark_deleted, dialog_owned, dialog_remove_empty};
use crate::dialog_store::dialog_purge_media;
use crate::dialog_summary_flow::dialog_continue_target;
use crate::sqlite::{Obj, write_nested};
use pyo3::prelude::*;
use pyo3::types::{PyBool, PyDict, PySet, PySlice, PyTuple};

async fn validate(io: &Io, uid: &Value, body: &Value) -> PyResult<()> {
    let sid = Python::attach(|py| body.getattr(py, "mcp_model_sid"))?;
    if !Python::attach(|py| sid.is_none(py)) {
        io.wait(|py| {
            py.import("mcp_sections")?
                .call_method1("check_chat_model", (uid, sid, body.getattr(py, "model")?))
        })
        .await?;
    }
    Ok(())
}

async fn view(io: &Io, uid: Value, chat: Value, row: Option<Value>) -> Reply {
    io.wait(|py| {
        let app = py.import("chat_dialogs")?;
        let row = match row {
            Some(row) => row.into_bound(py),
            None => app.call_method1("_chat_row", (&uid, chat))?,
        };
        app.call_method1("_chat_view", (uid, row))
    })
    .await
}

fn note(chat: &Obj<'_>, text: &str) -> PyResult<()> {
    let py = chat.py();
    let prefix = chat.get_item(PySlice::new(py, 0, 8, 1))?;
    py.import("chat_dialogs")?
        .getattr("log")?
        .call_method1("info", (text, prefix))?;
    Ok(())
}

#[pyfunction]
fn chat_new_dialog(uid: Value, body: Value) -> Task {
    Task::new(move |io| async move {
        Python::attach(|py| {
            py.import("operations")?
                .call_method1("check", (&uid,))
                .map(|_| ())
        })?;
        validate(&io, &uid, &body).await?;
        let chat = Python::attach(|py| -> PyResult<_> {
            let id = chat_create_record(
                &py.import("state")?.getattr("DB")?,
                uid.bind(py),
                body.bind(py),
                &py.import("uuid")?.getattr("uuid4")?,
                &py.import("clock")?.getattr("NOW")?,
            )?;
            note(&id, "чат %s: создан")?;
            Ok(id.unbind())
        })?;
        view(&io, uid, chat, None).await
    })
}

#[pyfunction]
fn chat_edit_dialog(uid: Value, chat: Value, body: Value, request: Value, cancel: bool) -> Task {
    Task::new(move |io| async move {
        let change = Python::attach(|py| -> PyResult<_> {
            let uid = uid.bind(py);
            let chat = chat.bind(py);
            let (returning, prior, changes) = chat_change_input(uid, chat, body.bind(py))?;
            if returning {
                // Возврат во «Входящие» доступен и без права редактировать проект.
                if let Some(inbox) = prior {
                    let db = py.import("state")?.getattr("DB")?;
                    let pending = py.import("chat_pending")?;
                    write_nested(&db, || {
                        chat_return_inbox(&db, uid, chat, &inbox, cancel, &pending)
                    })?;
                }
                return Ok(None);
            }
            Ok(changes.map(|fields| {
                (
                    prior.map_or_else(|| py.None(), Bound::unbind),
                    fields.unbind(),
                )
            }))
        })?;
        let Some((prior, changes)) = change else {
            return view(&io, uid, chat, None).await;
        };
        validate(&io, &uid, &body).await?;
        let (row, destination, conn, probe) = Python::attach(|py| -> PyResult<_> {
            let (row, destination, conn, sid) = chat_change_target(
                uid.bind(py),
                chat.bind(py),
                body.bind(py),
                prior.bind(py),
                changes.bind(py),
            )?;
            Ok((
                row.unbind(),
                destination.unbind(),
                conn.unbind(),
                sid.map(Bound::unbind),
            ))
        })?;
        let choice = if let Some(sid) = &probe {
            Some(
                io.wait(|py| {
                    py.import("mcp_sections")?
                        .call_method1("chat_source", (&uid, sid))
                })
                .await?,
            )
        } else {
            None
        };
        let updated = Python::attach(|py| {
            let selection = if let Some(choice) = choice {
                py.import("auth")?.call_method1("recheck", (request,))?;
                choice.bind(py).extract()?
            } else {
                (py.None().into_bound(py), py.None().into_bound(py))
            };
            let target = (
                row.into_bound(py),
                destination.into_bound(py),
                conn.into_bound(py),
                probe.map(|v| v.into_bound(py)),
            );
            chat_apply_changes(
                &py.import("state")?.getattr("DB")?,
                uid.bind(py),
                body.bind(py),
                changes.bind(py),
                target,
                selection,
                py.import("chat_pending")?.as_any(),
            )
            .map(Bound::unbind)
        })?;
        view(&io, uid, chat, Some(updated)).await
    })
}

#[pyfunction]
pub(crate) fn chat_cancel_streams(streams: Value, shutdown: bool) -> Task {
    Task::new(move |io| async move {
        io.wait(|py| {
            let tasks = chat_cancel_tasks(streams.bind(py), shutdown)?;
            py.import("asyncio")?.call_method(
                "gather",
                PyTuple::new(py, tasks)?,
                Some(&obj!(py,"return_exceptions"=>true)),
            )
        })
        .await?;
        Python::attach(|py| {
            let app = py.import("chat_context")?;
            chat_cancel_finish(
                streams.bind(py),
                app.getattr("STREAMS")?.cast()?,
                &app.getattr("INTERRUPTED")?,
                &py.import("chat_records")?.getattr("_finish")?,
                &app.getattr("_ended_with")?,
                &app.getattr("log")?,
            )?;
            Ok(py.None())
        })
    })
}

async fn stop(io: &Io, uid: &Value, chat: &Value) -> PyResult<()> {
    io.wait(|py| {
        let app = py.import("chat_dialogs")?;
        app.getattr("cleaner")?
            .call_method1("forget", (uid, chat))?;
        app.call_method1("_stop_unstarted", (PySet::new(py, [chat])?,))?;
        let streams = app.call_method1("_chat_streams", (chat,))?;
        app.call_method1("_cancel", (streams,))
    })
    .await?;
    Ok(())
}

#[pyfunction]
fn chat_delete_dialog(uid: Value, chat: Value, empty: bool) -> Task {
    Task::new(move |io| async move {
        Python::attach(|py| {
            let app = py.import("chat_dialogs")?;
            app.call_method1("_chat_row", (&uid, &chat))?;
            let db = py.import("state")?.getattr("DB")?;
            let chat = chat.bind(py);
            if empty {
                if dialog_remove_empty(&db, chat)? != 1 {
                    return Err(rejected(
                        &app,
                        409,
                        "not_empty",
                        "в диалоге уже есть сообщения",
                    )?);
                }
                app.getattr("cleaner")?
                    .call_method1("forget", (&uid, chat))?;
                note(chat, "чат %s: удалён пустым")
            } else {
                // Метка закрывает новые ходы ещё до ожидания текущего.
                dialog_mark_deleted(
                    &db,
                    &py.import("clock")?.call_method0("NOW")?,
                    chat,
                    uid.bind(py),
                )
            }
        })?;
        if !empty {
            stop(&io, &uid, &chat).await?;
            Python::attach(|py| note(chat.bind(py), "чат %s: в корзине"))?;
        }
        Ok(Python::attach(|py| py.None()))
    })
}

#[pyfunction]
fn chat_purge_dialog(uid: Value, chat: Value) -> Task {
    Task::new(move |io| async move {
        let gone = Python::attach(|py| {
            dialog_owned(
                &py.import("state")?.getattr("DB")?,
                chat.bind(py),
                uid.bind(py),
            )
            .map(|row| row.is_none())
        })?;
        if gone {
            return Ok(Python::attach(|py| py.None()));
        }
        stop(&io, &uid, &chat).await?;
        let files = Python::attach(|py| {
            let media = dialog_purge_media(
                &py.import("state")?.getattr("DB")?,
                uid.bind(py),
                chat.bind(py),
            )?;
            Ok::<_, PyErr>(media.iter().map(Bound::unbind).collect::<Vec<_>>())
        })?;
        for file in files {
            if !Python::attach(|py| {
                py.import("media")?
                    .call_method1("referenced", (&uid, &file))?
                    .is_truthy()
            })? {
                io.wait(|py| {
                    py.import("media")?
                        .call_method1("delete_async", (&uid, file))
                })
                .await?;
            }
        }
        Python::attach(|py| {
            note(chat.bind(py), "чат %s: удалён")?;
            Ok(py.None())
        })
    })
}

fn reword(py: Python<'_>, error: PyErr) -> PyResult<PyErr> {
    let app = py.import("chat_continue")?;
    if error.is_instance(py, &app.getattr("HTTPException")?) {
        return Ok(PyErr::from_value(
            app.call_method1("_reworded", (error.value(py),))?,
        ));
    }
    Ok(error)
}

#[pyfunction]
fn chat_continue_dialog(uid: Value, chat: Value, request: Value) -> Task {
    Task::new(move |io| async move {
        let (row, last) = Python::attach(|py| -> PyResult<_> {
            let app = py.import("chat_continue")?;
            let api = app.getattr("chat")?;
            let row = api.call_method1("_chat_row", (&uid, &chat))?;
            if let Err(err) = api.call_method1("_busy", (&chat,)) {
                return Err(reword(py, err)?);
            }
            let last = dialog_continue_target(
                &py.import("state")?.getattr("DB")?,
                uid.bind(py),
                &row,
                &app.getattr("chat_fork")?.getattr("_through_cleaner")?,
            )?;
            if last.is_none() {
                return Err(rejected(&app, 409, "nothing", app.getattr("NOTHING")?)?);
            }
            if last.is(PyBool::new(py, false)) {
                return Err(PyErr::from_value(
                    app.getattr("cleaner_client")?
                        .call_method1("refused", (app.getattr("CLEANER")?,))?,
                ));
            }
            Ok((row.unbind(), last.get_item("id")?.unbind()))
        })?;
        let result = io
            .wait(|py| {
                let options = obj!(py,"keep_skill"=>true,"request"=>request);
                py.import("chat")?.call_method(
                    "summarize_dialog",
                    (&uid, row, last),
                    Some(&options),
                )
            })
            .await;
        Python::attach(|py| {
            let text = match result {
                Ok(text) => text,
                Err(err) => return Err(reword(py, err)?),
            };
            Ok(dialog_finish_summary(
                &py.import("state")?.getattr("DB")?,
                uid.bind(py),
                chat.bind(py),
                text.bind(py),
            )?
            .into_any()
            .unbind())
        })
    })
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(chat_new_dialog, m)?)?;
    m.add_function(wrap_pyfunction!(chat_edit_dialog, m)?)?;
    m.add_function(wrap_pyfunction!(chat_cancel_streams, m)?)?;
    m.add_function(wrap_pyfunction!(chat_delete_dialog, m)?)?;
    m.add_function(wrap_pyfunction!(chat_purge_dialog, m)?)?;
    m.add_function(wrap_pyfunction!(chat_continue_dialog, m)?)?;
    Ok(())
}
