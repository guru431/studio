//! Чтение диалога и параметров модели. После запроса каталога не продолжаем
//! со старой записью диалога. При чтении страницы сначала завершаем истёкшие паузы.
use super::Reply;
use crate::async_task::{Io, Task, Value};
use crate::chat_submission::rejected;
use crate::dialog_page_files::dialog_page_files;
use crate::dialog_preferences::dialog_model_controls;
use crate::dialog_turns::dialog_page_view;
use crate::discovery::mcp_suggestions;
use crate::mcp_exchange::mcp_enabled_sources;
use crate::reasoning::{model_probe, profile_suggestions};
use pyo3::exceptions::{PyException, PyTimeoutError};
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PyTuple};

async fn source(io: &Io, uid: &Value, sid: Value) -> Reply {
    io.wait(|py| {
        py.import("mcp_sections")?
            .call_method1("chat_source", (uid, sid))
    })
    .await
}

#[pyfunction]
fn chat_model_view(uid: Value, row: Value) -> Task {
    Task::new(move |io| async move {
        let sid = Python::attach(|py| row.bind(py).get_item("mcp_model_sid").map(Bound::unbind))?;
        let selection = if Python::attach(|py| sid.is_none(py)) {
            None
        } else {
            Some(source(&io, &uid, sid).await?)
        };
        Python::attach(|py| {
            let uid = uid.bind(py);
            let app = py.import("chat_records")?;
            let mut row = row.into_bound(py);
            let none = || (py.None().into_bound(py), py.None().into_bound(py));
            let pair = if let Some(selected) = selection {
                row = app.call_method1("_chat_row", (uid, row.get_item("id")?))?;
                let item = selected.bind(py).get_item(0)?;
                if !item.is_none() && row.get_item("mcp_model_sid")?.ne(item.get_item("id")?)? {
                    none()
                } else {
                    (item, selected.bind(py).get_item(1)?)
                }
            } else {
                none()
            };
            let conn =
                app.call_method1("_chat_connection", (uid, row.get_item("connection_id")?))?;
            let providers = (
                app.getattr("sections")?,
                app.getattr("connections")?,
                app.getattr("mcp_client")?,
                app.getattr("mcp_sections")?,
                app.getattr("mcp_sources")?,
                app.getattr("profiles")?,
                app.getattr("web")?.getattr("tools_for")?,
            );
            let checks = (
                app.getattr("_consent_free")?,
                app.getattr("_mcp_chat_endpoint")?,
                app.getattr("_transcript_consent")?,
                app.getattr("_thinking_mode")?,
                py.import("mcp_files")?.getattr("consent_state")?,
                app.getattr("_role")?,
                app.getattr("_needs_web_consent")?,
                app.getattr("HTTPException")?,
            );
            let card = app.call_method1("_chat_out", (&row,))?;
            Ok(
                dialog_model_controls(uid, &row, &conn, card.cast()?, pair, providers, checks)?
                    .into_any()
                    .unbind(),
            )
        })
    })
}

#[pyfunction]
fn chat_read_page(uid: Value, chat: Value, request: Value, bounds: (Value, Value, Value)) -> Task {
    Task::new(move |io| async move {
        let (limit, before, since) = bounds;
        let (row, first) = Python::attach(|py| -> PyResult<_> {
            let app = py.import("chat_dialogs")?;
            let row = app.call_method1("_chat_row", (&uid, &chat))?;
            let before = !before.is_none(py);
            let since = !since.is_none(py);
            if before && since || limit.is_none(py) && (before || since) {
                return Err(rejected(&app, 422, "invalid", "неверная граница страницы")?);
            }
            Ok((row.unbind(), !before))
        })?;
        let view = if first {
            Some(
                io.wait(|py| {
                    py.import("chat_dialogs")?
                        .call_method1("_chat_view", (&uid, &row))
                })
                .await?,
            )
        } else {
            None
        };
        Python::attach(|py| {
            let app = py.import("chat_dialogs")?;
            let mut row = row.into_bound(py);
            let uid = uid.bind(py);
            if first && !row.get_item("mcp_model_sid")?.is_none() {
                py.import("auth")?.call_method1("recheck", (request,))?;
                row = app.call_method1("_chat_row", (uid, &chat))?;
            }
            let pending = py
                .import("chat_pending")?
                .call_method1("open_views", (&chat,))?;
            let handlers = (
                py.import("ocr")?.getattr("RUNNING")?,
                py.import("knowledge")?.getattr("big_attachments")?,
                py.import("my_files")?.getattr("stored_preview_kind")?,
            );
            let loaders = (app.getattr("_page")?, app.getattr("_prior")?);
            let bounds = (
                limit.into_bound(py),
                before.into_bound(py),
                since.into_bound(py),
            );
            let loaded = dialog_page_files(
                &py.import("state")?.getattr("DB")?,
                uid,
                &row,
                bounds,
                loaders,
                handlers,
            )?;
            let page = loaded.get_item(0)?;
            let files = py.import("mcp_files")?;
            let servers = files.call_method1("chat_result_servers", (uid, &row))?;
            let step = py.import("functools")?.call_method(
                "partial",
                (files.getattr("chat_result")?, uid, &row),
                Some(&obj!(py,"servers"=>&servers,"with_previews"=>true)),
            )?;
            let messages = app.call_method1(
                "_with_variants",
                (
                    loaded.get_item(1)?,
                    loaded.get_item(2)?,
                    loaded.get_item(3)?,
                    pending,
                    step,
                ),
            )?;
            page.set_item("messages", messages)?;
            let Some(view) = view else {
                return Ok(page.unbind());
            };
            let media = files.call_method1("media_of", (&chat,))?;
            let count = py
                .import("chat_info")?
                .call_method(
                    "file_items",
                    (uid, &row),
                    Some(&obj!(py,"servers"=>servers)),
                )?
                .len()?;
            let knowledge = py
                .import("knowledge")?
                .call_method1("chat_kbs", (uid, chat))?;
            Ok(
                dialog_page_view(page.cast()?, &row, view.bind(py), &media, count, &knowledge)?
                    .into_any()
                    .unbind(),
            )
        })
    })
}

#[pyfunction]
fn chat_model_parameters(uid: Value, body: Value, request: Value) -> Task {
    Task::new(move |io| async move {
        let pair = || {
            Python::attach(|py| {
                let args = (
                    &uid,
                    body.getattr(py, "connection_id")?,
                    body.getattr(py, "model")?,
                );
                py.import("chat_dialogs")?
                    .call_method1("_chat_pair", args)?
                    .extract::<(Value, Value)>()
            })
        };
        let (conn, model) = pair()?;
        let items = io
            .wait(|py| {
                py.import("connections")?
                    .call_method1("fetch_models", (&conn,))
            })
            .await?;
        let (wire, parameters, probe) = Python::attach(|py| -> PyResult<_> {
            let wire = py
                .import("model_options")?
                .call_method1("api_id", (&conn, "chat", model))?;
            let (params, probe) = model_probe(items.bind(py), &wire)?;
            Ok((wire.unbind(), params.unbind(), probe))
        })?;
        let check = || -> PyResult<()> {
            Python::attach(|py| {
                py.import("auth")?
                    .call_method1("recheck", (&request,))
                    .map(|_| ())
            })?;
            pair()?;
            Ok(())
        };
        check()?;
        if !probe {
            return Ok(parameters);
        }
        let result = io
            .wait(|py| {
                py.import("connections")?
                    .call_method1("gateway_model_parameters", (conn, wire))
            })
            .await?;
        check()?;
        Ok(result)
    })
}

fn chat_prompt_source(uid: Value, item: Value) -> Task {
    Task::new(move |io| async move {
        let session = Python::attach(|py| {
            py.import("mcp_client")?
                .call_method("Session", (&item,), Some(&obj!(py,"uid"=>uid)))
                .map(Bound::unbind)
        })?;
        let result = io
            .wait(|py| {
                let sources = py.import("mcp_sources")?;
                sources.call_method1("catalog", (&session, sources.getattr("DEFAULT_WAIT_SEC")?))
            })
            .await;
        let result =
            Python::attach(
                |py| match result.and_then(|catalog| catalog.getattr(py, "prompts")) {
                    Err(err) if err.is_instance_of::<PyException>(py) => {
                        if !err.is_instance_of::<PyTimeoutError>(py)
                            && !err
                                .is_instance(py, &py.import("fastapi")?.getattr("HTTPException")?)
                        {
                            py.import("chat_dialogs")?.getattr("log")?.call_method1(
                                "warning",
                                (
                                    "mcp %d: подсказки не прочитаны (%s)",
                                    item.bind(py).get_item("id")?,
                                    err.get_type(py).name()?,
                                ),
                            )?;
                        }
                        Ok(PyList::empty(py).into_any().unbind())
                    }
                    other => other,
                },
            );
        io.wait(|py| session.bind(py).call_method0("close")).await?;
        result
    })
}

#[pyfunction]
fn chat_prompt_catalog(uid: Value, ids: Value) -> Task {
    Task::new(move |io| async move {
        let items = Python::attach(|py| {
            let servers = py.import("mcp_client")?.call_method(
                "servers",
                (&uid,),
                Some(&obj!(py,"enabled_only"=>true)),
            )?;
            let none = py.None().into_bound(py);
            mcp_enabled_sources(&servers, ids.bind(py), &none, &none).map(Bound::unbind)
        })?;
        let found = io
            .wait(|py| {
                let execute = py.import("studio_native")?.getattr("execute")?;
                let calls = items
                    .bind(py)
                    .iter()
                    .map(|item| {
                        let op = chat_prompt_source(uid.clone_ref(py), item.unbind());
                        execute.call1((op,))
                    })
                    .collect::<PyResult<Vec<_>>>()?;
                py.import("asyncio")?
                    .call_method1("gather", PyTuple::new(py, calls)?)
            })
            .await?;
        Python::attach(|py| {
            Ok(mcp_suggestions(items.bind(py), found.bind(py).cast()?)?
                .into_any()
                .unbind())
        })
    })
}

#[pyfunction]
fn chat_suggestions(uid: Value, chat: Value, connection: Value, sid: Value) -> Task {
    Task::new(move |io| async move {
        let (row, conn, limit) = Python::attach(|py| -> PyResult<_> {
            let app = py.import("chat_dialogs")?;
            let (row, connection) = if chat.is_truthy(py)? {
                let row = app.call_method1("_chat_row", (&uid, chat))?;
                let id = row.get_item("connection_id")?;
                (row, id)
            } else {
                (
                    obj!(py,"mcp_ids"=>"[]","mcp_off"=>"[]","mcp_model_sid"=>sid).into_any(),
                    connection.into_bound(py),
                )
            };
            let conn = app.call_method1("_chat_connection", (&uid, connection))?;
            Ok((
                row.unbind(),
                conn.unbind(),
                app.getattr("SUGGESTIONS_MAX")?.extract::<usize>()?,
            ))
        })?;
        let out = if Python::attach(|py| conn.is_none(py)) {
            let sid =
                Python::attach(|py| row.bind(py).get_item("mcp_model_sid").map(Bound::unbind))?;
            let selected = source(&io, &uid, sid).await?;
            let enabled = Python::attach(|py| {
                let tool = selected.bind(py).get_item(1)?;
                py.import("mcp_sections")?
                    .call_method1("chat_controls", (tool,))?
                    .get_item("mcp_ok")?
                    .is_truthy()
            })?;
            let empty = Python::attach(|py| PyList::empty(py).unbind());
            if !enabled {
                return Ok(empty.into_any());
            }
            empty
        } else {
            Python::attach(|py| {
                let items = py
                    .import("profiles")?
                    .call_method1("suggestions_of", (&conn,))?;
                profile_suggestions(&items).map(Bound::unbind)
            })?
        };
        if Python::attach(|py| out.bind(py).len()) < limit {
            let prompts = io
                .wait(|py| {
                    let ids = py
                        .import("mcp_sources")?
                        .call_method1("dialog_servers", (&uid, row, conn))?;
                    py.import("chat_dialogs")?
                        .call_method1("_mcp_prompts", (uid, ids))
                })
                .await?;
            Python::attach(|py| out.bind(py).call_method1("extend", (prompts,)).map(|_| ()))?;
        }
        Ok(Python::attach(|py| {
            out.bind(py).get_slice(0, limit).into_any().unbind()
        }))
    })
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(chat_model_view, m)?)?;
    m.add_function(wrap_pyfunction!(chat_read_page, m)?)?;
    m.add_function(wrap_pyfunction!(chat_model_parameters, m)?)?;
    m.add_function(wrap_pyfunction!(chat_prompt_catalog, m)?)?;
    m.add_function(wrap_pyfunction!(chat_suggestions, m)?)?;
    Ok(())
}
