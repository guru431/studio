//! Подготовка контекста после записи хода. Ожидание OCR, поиска и чтения фото
//! всегда вне транзакции. Запрос модели собирается из свежего снимка истории.
use crate::async_task::{Io, Task, Value};
use crate::chat_execution::log;
use crate::context::photo_parts;
use crate::dialog_event_rules::dialog_gateway_message;
use crate::dialog_inputs::{dialog_model_window, dialog_photo_paths, dialog_turn_question};
use crate::dialog_output::{knowledge_prefix, model_windows};
use crate::dialog_streaming::dialog_scan_state;
use crate::knowledge_context::chat_window_store;
use crate::sqlite::Obj;
use crate::stream_delivery::stream_scan_status;
use crate::streaming::windows_cache;
use crate::turn::system_messages;
use crate::turn_controls::turn_scan_query;
use crate::turn_material::{photo_ids, photo_index};
use crate::turn_start::{turn_budget_check, turn_tools_for_estimate};
use pyo3::IntoPyObjectExt;
use pyo3::exceptions::PyOSError;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PySlice};

#[pyfunction]
fn chat_fill_photos(
    chat: Value,
    uid: Value,
    messages: Py<PyList>,
    refs: Option<Py<PyDict>>,
) -> Task {
    Task::new(move |io| async move {
        let paths = Python::attach(|py| -> PyResult<_> {
            let ids = photo_ids(messages.bind(py))?;
            if ids.is_empty() {
                return Ok(None);
            }
            let media = py.import("media")?;
            dialog_photo_paths(
                uid.bind(py),
                ids.as_any(),
                &media.getattr("_row")?,
                &media.getattr("_file")?,
                &py.import("fastapi")?.getattr("HTTPException")?,
            )
            .map(|paths| Some(paths.unbind()))
        })?;
        let Some(paths) = paths else {
            return Ok(messages.into_any());
        };
        let urls = io
            .wait(|py| {
                let read = py.import("chat_core")?.getattr("_read_photos")?;
                py.import("asyncio")?
                    .call_method1("to_thread", (read, paths))
            })
            .await?;
        Python::attach(|py| {
            let app = py.import("chat_core")?;
            let urls = urls.bind(py).cast::<PyDict>()?;
            for id in photo_index(urls, refs.as_ref().map(|r| r.bind(py)))? {
                app.getattr("log")?.call_method1(
                    "warning",
                    (
                        "чат %s: фото %s нет в хранилище — вместо него пометка",
                        chat.bind(py).get_item(PySlice::new(py, 0, 8, 1))?,
                        id,
                    ),
                )?;
            }
            Ok(photo_parts(
                py,
                messages.bind(py),
                urls,
                Some(app.getattr("NO_PHOTO")?.extract()?),
            )?
            .into_any()
            .unbind())
        })
    })
}

#[pyfunction]
fn chat_turn_context(
    source: (Value, Value, Value),
    target: (Value, Value, Value),
    window: (Option<i64>, f64, i64, bool),
    material: (Value, Value, Value, Value),
) -> Task {
    Task::new(move |io| async move {
        let (uid, chat, upto) = source;
        let (model, conn, system) = target;
        let (cut, cache, refs, found) = material;
        let (limit, ratio, extra, mcp) = window;
        let hits = io
            .wait(|py| {
                let db = py.import("state")?.getattr("DB")?;
                let (query, own) = dialog_turn_question(&db, chat.bind(py), upto.bind(py))?;
                let internal = py
                    .import("protected_policy")?
                    .call_method1("dialog", (&uid, &chat))?
                    .is_truthy()?
                    || conn.is_truthy(py)? && conn.getattr(py, "routed")?.is_truthy(py)?;
                let settings = obj!(py, "own"=>own, "found"=>found, "internal"=>internal);
                py.import("knowledge")?.call_method(
                    "for_turn",
                    (&uid, &chat, query, cut, cache),
                    Some(&settings),
                )
            })
            .await?;
        let photos = io
            .wait(|py| {
                let app = py.import("chat_context")?;
                let hits = hits.bind(py);
                let cap = app.call_method1("_max_images", (&conn, &model))?;
                let history =
                    app.call_method1("compose", (&chat, &upto, &model, cap, hits.get_item(0)?))?;
                let composed = knowledge_prefix(history.cast()?, hits.get_item(1)?.extract()?)?;
                let budget = (
                    limit,
                    ratio,
                    extra,
                    app.getattr("RESERVE_TOKENS")?.extract()?,
                );
                let (_, excess) = turn_budget_check(
                    system.bind(py).extract()?,
                    &composed,
                    conn.bind(py),
                    budget,
                    mcp,
                    &app.getattr("_can_summarize")?,
                )?;
                if let Some(tokens) = excess {
                    app.getattr("log")?.call_method1(
                        "info",
                        (
                            "чат %s: ход не помещается в контекст (~%d токенов)",
                            chat.bind(py).get_item(PySlice::new(py, 0, 8, 1))?,
                            tokens,
                        ),
                    )?;
                    return Err(PyErr::from_value(
                        app.call_method1("_too_big", (tokens, limit))?,
                    ));
                }
                app.call_method1("fill_photos", (&chat, &uid, composed, refs))
            })
            .await?;
        Python::attach(|py| {
            py.import("operations")?.call_method1("check", (&uid,))?;
            Ok(
                system_messages(system.bind(py).extract()?, photos.bind(py))?
                    .into_any()
                    .unbind(),
            )
        })
    })
}

#[pyfunction]
fn chat_turn_specs(
    uid: Value,
    row: Value,
    conn: Value,
    model: Value,
    text: Value,
    attachments: Value,
) -> Task {
    Task::new(move |io| async move {
        let (kinds, tools) = Python::attach(|py| -> PyResult<_> {
            let row = row.bind(py);
            let kinds = if row.get_item("web")?.is_truthy()?
                && !row.get_item("protected_used")?.is_truthy()?
            {
                py.import("web")?.call_method1("tools_for", (&conn,))?
            } else {
                PyList::empty(py).into_any()
            };
            let ids = py
                .import("mcp_sources")?
                .call_method1("dialog_servers", (&uid, row, &conn))?;
            let tools = py.import("mcp_client")?.call_method(
                "Tools",
                (&uid, row.get_item("id")?, ids),
                Some(&obj!(py,"conn"=>&conn,"model"=>&model)),
            )?;
            Ok((kinds.unbind(), tools.unbind()))
        })?;
        let discovery = io.wait(|py| tools.bind(py).call_method0("discover")).await;
        let specs = Python::attach(|py| -> PyResult<_> {
            discovery?;
            let tools = tools.bind(py);
            let kinds = tools.call_method1("adopt_search", (kinds,))?;
            let web = py.import("web")?.call_method1("specs", (kinds,))?;
            Ok(web
                .add(tools.getattr("specs")?)?
                .cast_into::<PyList>()?
                .unbind())
        });
        io.wait(|py| tools.bind(py).call_method0("close")).await?;
        Python::attach(|py| {
            let app = py.import("chat_context")?;
            let limits = (
                app.getattr("NO_TOOLS")?,
                py.import("clock")?.getattr("NOW")?,
                app.getattr("NO_TOOLS_SEC")?.extract()?,
                py.import("chat_tables")?.getattr("MAX_CHARS")?.extract()?,
            );
            let handlers = (
                py.import("types")?.getattr("SimpleNamespace")?,
                py.import("chat_tools")?.getattr("specs")?,
            );
            let source = (
                uid.into_bound(py),
                model.into_bound(py),
                text.into_bound(py),
            );
            Ok(turn_tools_for_estimate(
                specs?.into_bound(py),
                conn.bind(py),
                row.bind(py),
                attachments.bind(py),
                source,
                limits,
                handlers,
            )?
            .into_any()
            .unbind())
        })
    })
}

#[pyfunction]
pub(crate) fn chat_stream_context(task: Value) -> Task {
    Task::new(move |io| async move {
        let found = Python::attach(|py| PyList::empty(py).unbind());
        let messages = io.wait(|py| {
            let task = task.bind(py);
            let args = (task.getattr("user_id")?, task.getattr("chat_id")?, task.getattr("user_message_id")?,
                        task.getattr("model")?, task.getattr("conn")?, task.getattr("system")?, task.getattr("limit")?,
                        task.getattr("cut")?, task.getattr("knowledge_cache")?, task.getattr("photos")?);
            let options = obj!(py, "ratio"=>task.getattr("ratio")?, "extra"=>task.getattr("spec_size")?,
                               "found"=>&found, "mcp_model"=>!task.getattr("mcp_model_sid")?.is_none());
            py.import("chat_context")?.call_method("_turn_context", args, Some(&options))
        }).await;
        Python::attach(|py| {
            let task = task.bind(py);
            match messages {
                Ok(messages) => task.setattr("messages", messages)?,
                Err(err)
                    if err.is_instance(py, &py.import("fastapi")?.getattr("HTTPException")?) =>
                {
                    return dialog_gateway_message(&err.value(py).getattr("detail")?)?
                        .into_py_any(py);
                }
                Err(err) if err.is_instance_of::<PyOSError>(py) => {
                    let limits = py.import("chat_limits")?;
                    limits.getattr("log")?.call_method1(
                        "warning",
                        (
                            "чат %s: вложение не прочиталось (%s)",
                            task.getattr("chat_id")?
                                .get_item(PySlice::new(py, 0, 8, 1))?,
                            err.get_type(py).name()?,
                        ),
                    )?;
                    return Ok(limits.getattr("STORAGE")?.unbind());
                }
                Err(err) => return Err(err),
            }
            let step = py
                .import("chat_context")?
                .call_method1("_knowledge_step", (found,))?;
            if !step.is_none() {
                task.call_method1("_step", (step,))?;
            }
            Ok(py.None())
        })
    })
}

async fn wait_scans(io: &Io, task: &Value) -> PyResult<bool> {
    let (query, mut deadline) = Python::attach(|py| -> PyResult<_> {
        let task = task.bind(py);
        let limits = py.import("chat_limits")?;
        let scans = task.getattr("scans")?.cast_into::<PyList>()?;
        log(
            task,
            &limits,
            "чат %s: ответ %s — жду скан (%d док.)",
            Some(scans.len().into_bound_py_any(py)?),
        )?;
        let query = turn_scan_query(&scans).into_pyobject(py)?.unbind();
        let now = py.import("clock")?.call_method0("NOW")?;
        let deadline = now
            .add(limits.getattr("SCAN_IDLE_SEC")?)?
            .extract::<f64>()?;
        Ok((query, deadline))
    })?;
    loop {
        let status = Python::attach(|py| -> PyResult<_> {
            let task = task.bind(py);
            let limits = py.import("chat_limits")?;
            let db = py.import("state")?.getattr("DB")?;
            let (status, next) = stream_scan_status(
                &db,
                task,
                query.bind(py),
                deadline,
                py.import("ocr")?.as_any(),
                &py.import("clock")?.getattr("NOW")?,
                &limits,
            )?;
            deadline = next;
            if status == "failed" {
                log(task, &limits, "чат %s: ответ %s — скан не распознан", None)?;
            }
            Ok(status)
        })?;
        if status != "wait" {
            return Ok(status == "ready");
        }
        io.wait(|py| {
            py.import("clock")?.call_method1(
                "SLEEP",
                (py.import("chat_limits")?.getattr("SCAN_POLL_SEC")?,),
            )
        })
        .await?;
    }
}

async fn cancel_queued(io: &Io, task: &Value) -> PyResult<()> {
    let scans = Python::attach(|py| task.getattr(py, "scans")?.extract::<Vec<Value>>(py))?;
    for scan in scans {
        // Очередь могла измениться после предыдущей отмены. Текущий скан дорабатывает.
        let queued = Python::attach(|py| -> PyResult<_> {
            let row = dialog_scan_state(&py.import("state")?.getattr("DB")?, scan.bind(py))?;
            Ok(!row.is_none() && row.get_item("state")?.eq("queued")?)
        })?;
        if queued {
            io.wait(|py| {
                py.import("ocr")?
                    .call_method1("request_cancel", (task.getattr(py, "user_id")?, scan))
            })
            .await?;
        }
    }
    Ok(())
}

fn scanned_context<'py>(task: &Obj<'py>) -> PyResult<Obj<'py>> {
    let py = task.py();
    let context = py.import("chat_context")?;
    let knowledge = py.import("knowledge")?;
    let uid = task.getattr("user_id")?;
    let chat = task.getattr("chat_id")?;
    let model = task.getattr("model")?;
    let conn = task.getattr("conn")?;
    let cap = py
        .import("chat_core")?
        .call_method1("_max_images", (&conn, &model))?;
    let kbs = knowledge
        .call_method1("chat_kbs", (&uid, &chat))?
        .is_truthy()?;
    let protected = py
        .import("protected_policy")?
        .call_method1("dialog", (&uid, &chat))?;
    let vectors = knowledge.call_method(
        "vectors_for",
        (&conn,),
        Some(&obj!(py, "protected"=>protected)),
    )?;
    let args = (
        uid,
        &chat,
        task.getattr("user_message_id")?,
        model,
        cap,
        task.getattr("system")?,
        task.getattr("limit")?,
        kbs,
    );
    let options = obj!(py, "vectors"=>vectors, "ratio"=>task.getattr("ratio")?, "extra"=>task.getattr("spec_size")?);
    let plan = context.call_method("_excerpt_plan", args, Some(&options))?;
    task.setattr("cut", plan.get_item(0)?)?;
    if task.getattr("tools")?.is_truthy()? {
        task.setattr("known", context.call_method1("_known_links", (chat,))?)?;
    }
    task.call_method0("_context")
}

#[pyfunction]
pub(crate) fn chat_await_scans(task: Value) -> Task {
    Task::new(move |io| async move {
        let ready = match wait_scans(&io, &task).await {
            Err(err)
                if Python::attach(|py| -> PyResult<bool> {
                    Ok(
                        err.is_instance(py, &py.import("asyncio")?.getattr("CancelledError")?)
                            && !task.getattr(py, "shutdown")?.is_truthy(py)?,
                    )
                })? =>
            {
                cancel_queued(&io, &task).await.and(Err(err))
            }
            other => other,
        };
        Python::attach(|py| task.setattr(py, "scan_state", py.None()))?;
        if !ready? {
            return Python::attach(|py| task.getattr(py, "content"));
        }
        io.wait(|py| scanned_context(task.bind(py))).await
    })
}

/// Только подключение через сервер имеет каталог. Ошибка Cleaner даёт
/// неизвестное окно, повторного запроса по прямому маршруту не будет.
#[pyfunction]
fn chat_list_windows(conn: Value) -> Task {
    Task::new(move |io| async move {
        let routed = Python::attach(|py| conn.getattr(py, "routed")?.is_truthy(py))?;
        let source = io
            .wait(|py| {
                if routed {
                    return py.import("cleaner_route")?.call_method1("models", (&conn,));
                }
                let url = py
                    .import("connections")?
                    .call_method1("models_url", (&conn,))?;
                let timeout = py.import("chat_context")?.getattr("MODELS_TIMEOUT_SEC")?;
                py.import("upstream")?.call_method(
                    "request",
                    (&conn, "GET", url),
                    Some(&obj!(py, "timeout"=>timeout)),
                )
            })
            .await;
        let entries = Python::attach(|py| -> PyResult<_> {
            let item = match source {
                Ok(data) => data.into_bound(py),
                Err(err)
                    if err.is_instance(py, &py.import("httpx")?.getattr("HTTPError")?)
                        || err.is_instance(
                            py,
                            &py.import("upstream")?.getattr("UpstreamRefused")?,
                        )
                        || routed
                            && err.is_instance(
                                py,
                                &py.import("fastapi")?.getattr("HTTPException")?,
                            ) =>
                {
                    return Ok(None);
                }
                Err(err) => return Err(err),
            };
            if routed {
                return Ok(Some(item.unbind()));
            }
            if !item.getattr("is_success")?.is_truthy()? {
                return Ok(None);
            }
            let body = py.import("upstream")?.call_method1("json_body", (item,))?;
            let data = body.call_method1("get", ("data",))?;
            Ok(data.is_instance_of::<PyList>().then(|| data.unbind()))
        })?;
        let Some(items) = entries else {
            return Ok(Python::attach(|py| py.None()));
        };
        let items = if routed {
            items
        } else {
            io.wait(|py| {
                py.import("connections")?
                    .call_method1("catalogue_items", (&conn, items))
            })
            .await?
        };
        Python::attach(|py| Ok(model_windows(items.bind(py).cast()?)?.into_any().unbind()))
    })
}

#[pyfunction]
fn chat_window_listing(conn: Value, model: Value, retry: bool, sending: bool) -> Task {
    Task::new(move |io| async move {
        let (key, cached) = Python::attach(|py| -> PyResult<_> {
            let conn = conn.bind(py);
            if !conn.getattr("proxied")?.is_truthy()? {
                return Ok((py.None(), Some((false, py.None()).into_py_any(py)?)));
            }
            let app = py.import("chat_context")?;
            let now = py.import("clock")?.call_method0("NOW")?.extract()?;
            let endpoint = py
                .import("connections")?
                .call_method1("model_endpoint", (conn,))?;
            let key = (conn.getattr("user_id")?,)
                .into_bound_py_any(py)?
                .add(endpoint)?;
            let cached = windows_cache(
                app.getattr("LIMITS")?.cast()?,
                &key,
                model.bind(py),
                now,
                app.getattr("CONTEXT_RETRY_SEC")?.extract()?,
                app.getattr("CONTEXT_TTL_SEC")?.extract()?,
                conn.getattr("s06")?.is_truthy()?,
                sending,
            )?;
            Ok((
                key.unbind(),
                cached.map(|value| value.into_py_any(py)).transpose()?,
            ))
        })?;
        if let Some(result) = cached {
            return Ok(result);
        }
        let lengths = io
            .wait(|py| {
                py.import("chat_context")?
                    .call_method1("_list_windows", (&conn,))
            })
            .await?;
        Python::attach(|py| {
            let app = py.import("chat_context")?;
            chat_window_store(
                app.getattr("LIMITS")?.cast()?,
                key.bind(py),
                model.bind(py),
                lengths.bind(py),
                retry,
                app.getattr("CONTEXT_KEEP")?.extract()?,
                &py.import("clock")?.getattr("NOW")?,
            )?
            .into_py_any(py)
        })
    })
}

#[pyfunction]
fn chat_model_window(conn: Value, model: Value, sending: bool) -> Task {
    Task::new(move |io| async move {
        let (manual, lookup) = Python::attach(|py| -> PyResult<_> {
            let manual = py
                .import("profiles")?
                .call_method1("model_params", (&conn, &model))?
                .call_method1("get", ("context_window",))?;
            if !manual.is_none() && !conn.getattr(py, "s06")?.is_truthy(py)? {
                return Ok((manual.unbind(), None));
            }
            let options = py.import("model_options")?;
            let fallback = options
                .call_method1("get", (&conn, "chat", &model))?
                .call_method1("get", ("context_window",))?;
            let alias = options.call_method1("api_id", (&conn, "chat", &model))?;
            Ok((manual.unbind(), Some((fallback.unbind(), alias.unbind()))))
        })?;
        let Some((fallback, alias)) = lookup else {
            return Ok(manual);
        };
        let listed = io
            .wait(|py| {
                let options = obj!(py, "retry_cache"=>!fallback.is_none(py), "sending"=>sending);
                py.import("chat_context")?
                    .call_method("_listed", (&conn, alias), Some(&options))
            })
            .await?;
        Python::attach(|py| {
            let db = py.import("state")?.getattr("DB")?;
            let current = py
                .import("connections")?
                .getattr("current_model_endpoint")?;
            let time = py.import("clock")?.getattr("NOW")?;
            let settings = (manual.into_bound(py), fallback.into_bound(py));
            dialog_model_window(
                &db,
                conn.bind(py),
                model.bind(py),
                settings,
                listed.bind(py).extract()?,
                &current,
                &time,
            )
            .map(Bound::unbind)
        })
    })
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(chat_list_windows, m)?)?;
    m.add_function(wrap_pyfunction!(chat_window_listing, m)?)?;
    m.add_function(wrap_pyfunction!(chat_model_window, m)?)?;
    m.add_function(wrap_pyfunction!(chat_fill_photos, m)?)?;
    m.add_function(wrap_pyfunction!(chat_turn_context, m)?)?;
    m.add_function(wrap_pyfunction!(chat_turn_specs, m)?)?;
    m.add_function(wrap_pyfunction!(chat_stream_context, m)?)?;
    m.add_function(wrap_pyfunction!(chat_await_scans, m)?)?;
    Ok(())
}
