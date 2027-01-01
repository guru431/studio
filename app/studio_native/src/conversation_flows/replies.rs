//! Документы и фрагменты кода ответа. Байты публикуются до транзакции,
//! строки вложений и итог хода фиксируются одной записью. Если запись сорвалась,
//! удаляем только уже сохранённые этим вызовом файлы, в том числе при отмене.
use super::Reply;
use crate::assistant_tools::reply_documents_step;
use crate::async_task::{Io, Task, Value};
use crate::dialog_page_files::{
    dialog_artifact_limit, dialog_artifact_source, dialog_document_plan,
};
use crate::project_documents::project_publish_checked;
use crate::reply_export::reply_document_failure;
use pyo3::IntoPyObjectExt;
use pyo3::exceptions::{PyOSError, PyRecursionError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PyString};

type Target = (Value, Value, Value);

#[pyfunction]
fn chat_store_attachments(target: Target, rendered: Value, limit: usize, finalize: Value) -> Task {
    Task::new(move |io| async move {
        let (uid, chat, message) = target;
        let mut saved = Vec::new();
        let result = async {
            let files =
                Python::attach(|py| rendered.bind(py).extract::<Vec<(Value, Value, Value)>>())?;
            for (name, mime, data) in files {
                let media = io
                    .wait(|py| {
                        py.import("media")?
                            .call_method1("save_async", (&uid, data, mime, &name))
                    })
                    .await?;
                saved.push((name, media));
            }
            Python::attach(|py| {
                let list = PyList::new(py, saved.iter().map(|(name, media)| (name, media)))?;
                let db = py.import("state")?.getattr("DB")?;
                let names = project_publish_checked(
                    &db,
                    uid.bind(py),
                    chat.bind(py),
                    message.bind(py),
                    &list,
                    finalize.bind(py),
                    limit,
                )?;
                Ok(names.into_any().unbind())
            })
        }
        .await;
        if result.is_err() {
            for (_, media) in saved {
                io.wait(|py| {
                    py.import("media")?
                        .call_method1("delete_async", (&uid, media))
                })
                .await?;
            }
        }
        result
    })
}

fn storage_error(py: Python<'_>, err: &PyErr) -> PyResult<bool> {
    Ok(err.is_instance_of::<PyOSError>(py)
        || err.is_instance(py, &py.import("sqlite3")?.getattr("Error")?)
        || err.is_instance(py, &py.import("media")?.getattr("StorageError")?))
}

#[pyfunction]
fn publish_artifacts(
    _timeout: Value,
    target: Target,
    selected: Value,
    limit: usize,
    finish: Value,
) -> Task {
    Task::new(move |io| async move {
        io.wait(|py| {
            let options = obj!(py, "limit"=>limit, "finalize"=>finish);
            py.import("chat_project_files")?.call_method(
                "store_attachments",
                (target.0, target.1, target.2, selected),
                Some(&options),
            )
        })
        .await
    })
}

async fn artifacts(io: &Io, target: &Target, rendered: Value, finish: &Value) -> PyResult<bool> {
    let (uid, chat, message) = target;
    let (selected, limit) = Python::attach(|py| -> PyResult<_> {
        let limit = py
            .import("chat_artifacts")?
            .getattr("MAX_FILES")?
            .extract()?;
        let ready = py
            .import("chat_project_files")?
            .getattr("ready_attachment_count")?;
        let files = dialog_artifact_limit(
            uid.bind(py),
            chat.bind(py),
            message.bind(py),
            rendered.bind(py),
            limit,
            &ready,
        )?;
        Ok((files.unbind(), limit))
    })?;
    if !Python::attach(|py| selected.is_truthy(py))? {
        return Ok(false);
    }
    io.wait(|py| {
        let seconds = py.import("media")?.getattr("SAVE_TIMEOUT_SEC")?;
        let timeout = py.import("asyncio")?.call_method1("timeout", (seconds,))?;
        py.import("studio_native")?.call_method1(
            "within",
            (
                timeout,
                wrap_pyfunction!(publish_artifacts, py)?,
                (uid, chat, message),
                selected,
                limit,
                finish,
            ),
        )
    })
    .await?;
    Ok(true)
}

#[pyfunction]
pub(crate) fn chat_finish_answer(target: Target, answer: (Value, Value), finish: Value) -> Task {
    Task::new(move |io| async move {
        let (status, content) = answer;
        let request = Python::attach(|py| {
            let (uid, chat, message) = &target;
            let source = dialog_artifact_source(
                &py.import("state")?.getattr("DB")?,
                uid.bind(py),
                chat.bind(py),
                message.bind(py),
                (status.into_bound(py), content.bind(py).clone()),
                &py.import("chat_records")?.getattr("_chat_row")?,
                &py.import("fastapi")?.getattr("HTTPException")?,
            )?;
            Ok::<_, PyErr>(source.map(Bound::unbind))
        })?;
        let Some(request) = request else {
            return Python::attach(|py| finish.call0(py));
        };
        let rendered = io
            .wait(|py| {
                let collect = py.import("chat_artifacts")?.getattr("collect")?;
                py.import("asyncio")?
                    .call_method1("to_thread", (collect, content, request))
            })
            .await?;
        if !Python::attach(|py| rendered.is_truthy(py))? {
            return Python::attach(|py| finish.call0(py));
        }
        let result = artifacts(&io, &target, rendered, &finish).await;
        Python::attach(|py| {
            let http = py.import("fastapi")?.getattr("HTTPException")?;
            match result {
                Ok(true) => true.into_py_any(py),
                Ok(false) => finish.call0(py),
                Err(err) if err.is_instance(py, &http) => {
                    let detail = err.value(py).getattr("detail")?;
                    if let Ok(data) = detail.cast::<PyDict>() {
                        if matches!(
                            data.call_method1("get", ("code",))?.extract::<&str>(),
                            Ok("state" | "gone" | "protected")
                        ) {
                            return finish.call0(py);
                        }
                    }
                    Err(err)
                }
                Err(err) if storage_error(py, &err)? => {
                    let detail =
                        obj!(py,"code"=>"storage","message"=>"Не удалось сохранить файлы ответа.");
                    Err(PyErr::from_value(http.call1((503, detail))?))
                }
                Err(err) => Err(err),
            }
        })
    })
}

#[pyfunction]
fn render_pdf(_slot: Value, markdown: Value, title: Value) -> Task {
    Task::new(move |io| async move {
        let html = io
            .wait(|py| {
                let safe = py.import("chat_exports")?.getattr("_safe_html")?;
                py.import("asyncio")?
                    .call_method1("to_thread", (safe, markdown))
            })
            .await?;
        let pdf = io
            .wait(|py| {
                py.import("chat_exports")?
                    .call_method1("render_pdf_async", (html,))
            })
            .await?;
        if Python::attach(|py| title.is_none(py)) {
            return Ok(pdf);
        }
        io.wait(|py| {
            let name = py.import("chat_documents")?.getattr("_pdf_title")?;
            py.import("asyncio")?
                .call_method1("to_thread", (name, pdf, title))
        })
        .await
    })
}

pub(super) async fn pdf(io: &Io, uid: &Value, markdown: &Value, title: Option<&str>) -> Reply {
    io.wait(|py| {
        let slot = py
            .import("chat_exports")?
            .call_method1("pdf_slot", (uid,))?;
        py.import("studio_native")?.call_method1(
            "within",
            (slot, wrap_pyfunction!(render_pdf, py)?, markdown, title),
        )
    })
    .await
}

async fn create(io: &Io, task: &Value, arguments: Value) -> Reply {
    let (plan, limit) = Python::attach(|py| -> PyResult<_> {
        let app = py.import("chat_documents")?;
        let input = app
            .getattr("DocumentIn")?
            .call_method1("model_validate_json", (arguments,))?;
        let limit = app.getattr("MAX_FILES")?.extract()?;
        let checks = (
            app.getattr("_request_text")?,
            py.import("chat_artifacts")?.getattr("WEB_FILENAME")?,
            py.import("chat_project_files")?
                .getattr("ready_attachment_count")?,
        );
        let labels = (app.getattr("PROTECTED")?, app.getattr("FORMAT_REQUIRED")?);
        let plan = dialog_document_plan(
            &py.import("state")?.getattr("DB")?,
            task.bind(py),
            &input,
            limit,
            checks,
            labels,
        )?;
        Ok((plan.unbind(), limit))
    })?;
    if Python::attach(|py| plan.bind(py).is_instance_of::<PyString>()) {
        return Python::attach(|py| {
            Ok(obj!(py,"kind"=>"document","error"=>plan)
                .into_any()
                .unbind())
        });
    }
    let (markdown, formats, missing) = Python::attach(|py| {
        plan.bind(py)
            .extract::<(Value, Vec<(String, String)>, Value)>()
    })?;
    let uid = Python::attach(|py| task.getattr(py, "user_id"))?;
    let rendered = Python::attach(|py| PyList::empty(py).unbind());
    for (suffix, stem) in formats {
        let data = if suffix == "pdf" {
            pdf(io, &uid, &markdown, Some(&stem)).await?
        } else {
            io.wait(|py| {
                let word = py.import("chat_documents")?.getattr("docx_bytes")?;
                py.import("asyncio")?
                    .call_method1("to_thread", (word, &markdown, &stem))
            })
            .await?
        };
        Python::attach(|py| {
            let mime = py
                .import("chat_documents")?
                .getattr("MIMES")?
                .get_item(&suffix)?;
            rendered
                .bind(py)
                .append((format!("{stem}.{suffix}"), mime, data))
        })?;
    }
    let names = io
        .wait(|py| {
            let args = (
                uid,
                task.getattr(py, "chat_id")?,
                task.getattr(py, "message_id")?,
                rendered,
            );
            py.import("chat_project_files")?.call_method(
                "store_attachments",
                args,
                Some(&obj!(py,"limit"=>limit)),
            )
        })
        .await?;
    Python::attach(|py| {
        Ok(
            reply_documents_step(py, names.bind(py).extract()?, missing.bind(py).extract()?)?
                .into_any()
                .unbind(),
        )
    })
}

#[pyfunction]
fn chat_create_document(task: Value, arguments: Value) -> Task {
    Task::new(move |io| async move {
        let result = create(&io, &task, arguments).await;
        Python::attach(|py| {
            let http = py.import("fastapi")?.getattr("HTTPException")?;
            match result {
                Err(err)
                    if err.is_instance(py, &http)
                        || err.is_instance_of::<PyValueError>(py)
                        || err.is_instance_of::<PyRecursionError>(py)
                        || storage_error(py, &err)? =>
                {
                    Ok(reply_document_failure(err.value(py), &http)?
                        .into_any()
                        .unbind())
                }
                other => other,
            }
        })
    })
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(chat_store_attachments, m)?)?;
    m.add_function(wrap_pyfunction!(chat_finish_answer, m)?)?;
    m.add_function(wrap_pyfunction!(chat_create_document, m)?)?;
    Ok(())
}
