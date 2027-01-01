//! От чтения документа до фиксации индекса и подбора фрагментов для хода.
use crate::async_task::{Task, Value};
use crate::document_jobs::KnowledgeTurn;
use crate::knowledge_ingest::KnowledgeUpload;
use crate::knowledge_material::{
    KnowledgeFilter, knowledge_masked_fields, knowledge_original, knowledge_secret,
};
use crate::knowledge_provider::knowledge_add_checked;
use crate::sqlite::{Obj, write_in};
use pyo3::IntoPyObjectExt;
use pyo3::exceptions::{PyKeyError, PyRecursionError, PyTypeError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{PyDict, PySlice};

fn db(py: Python<'_>) -> PyResult<Obj<'_>> {
    py.import("state")?.getattr("DB")
}

#[pyfunction]
fn knowledge_receive(
    owner: Value,
    base: Value,
    request: Value,
    unquote: Value,
    recheck: Value,
) -> Task {
    Task::new(move |io| async move {
        let (mut upload, stream) = Python::attach(|py| {
            let app = py.import("knowledge")?;
            app.call_method1("_base", (&owner, &base))?;
            let limit = app.getattr("documents")?.getattr("DOC_MAX")?.extract()?;
            let upload = KnowledgeUpload::new(
                &request.bind(py).getattr("headers")?,
                limit,
                &app.getattr("HTTPException")?,
            )?;
            let stream = request
                .bind(py)
                .call_method0("stream")?
                .call_method0("__aiter__")?;
            Ok::<_, PyErr>((upload, stream.unbind()))
        })?;
        while let Some(piece) = io.next(&stream).await? {
            Python::attach(|py| upload.append(piece.bind(py)))?;
        }
        let (name, data, size) = Python::attach(|py| {
            let clean = py.import("documents")?.getattr("clean_name")?;
            let (name, body) =
                upload.finish(request.bind(py), recheck.bind(py), unquote.bind(py), &clean)?;
            let size = body.as_bytes().len();
            Ok::<_, PyErr>((name.unbind(), body.unbind(), size))
        })?;
        let prepared = io
            .wait(|py| {
                let worker = py.import("knowledge_records")?.getattr("prepare")?;
                py.import("asyncio")?
                    .call_method1("to_thread", (worker, &name, data))
            })
            .await;
        Python::attach(|py| {
            let app = py.import("knowledge")?;
            let content = match prepared {
                Err(e)
                    if e.matches(py, &app.getattr("documents")?.getattr("DocumentError")?)? =>
                {
                    let err = e.value(py);
                    let details = obj!(py, "code"=>"document","message"=>err.str()?);
                    return Err(PyErr::from_value(app.call_method1(
                        "HTTPException",
                        (err.getattr("status")?, details),
                    )?));
                }
                other => other?,
            };
            recheck.bind(py).call1((request,))?;
            let db = db(py)?;
            let (id, queued) = write_in(&db, false, || {
                let limits = (
                    app.getattr("PERSONAL_DOCS_MAX")?.extract()?,
                    app.getattr("PERSONAL_CHARS_MAX")?.extract()?,
                    app.getattr("PERSONAL_ORIGINALS_MAX")?.extract()?,
                );
                let handlers = (
                    app.getattr("uuid")?.getattr("uuid4")?,
                    app.getattr("clock")?.getattr("NOW")?,
                    app.getattr("index")?,
                );
                let file = (name.into_bound(py), size.into_bound_py_any(py)?);
                knowledge_add_checked(
                    &db,
                    owner.bind(py),
                    base.bind(py),
                    file,
                    content.bind(py).extract()?,
                    limits,
                    handlers,
                )
            })?;
            if queued.is_truthy()? {
                app.call_method0("kick")?;
            }
            app.call_method1("_documents", (id,))?
                .get_item(0)
                .map(Bound::unbind)
        })
    })
}

fn gone(py: Python<'_>) -> PyResult<PyErr> {
    let details = py.import("knowledge")?.getattr("DOC_GONE")?;
    Ok(PyErr::from_value(
        py.import("knowledge_records")?
            .call_method1("HTTPException", (404, details))?,
    ))
}

#[pyfunction]
fn knowledge_read_original(uid: i64, id: Value, decrypt: Value, invalid: Value) -> Task {
    Task::new(move |io| async move {
        let (doc, original) = Python::attach(|py| {
            let doc = py
                .import("knowledge_records")?
                .call_method1("document", (uid, &id))?;
            let row = knowledge_original(&db(py)?, id.bind(py))?;
            if !row.is_truthy()? {
                return Err(gone(py)?);
            }
            Ok((doc.unbind(), row.unbind()))
        })?;
        let raw = io
            .wait(|py| {
                let decode = py
                    .import("knowledge_records")?
                    .getattr("core")?
                    .getattr("knowledge_decode_file")?;
                py.import("asyncio")?
                    .call_method1("to_thread", (decode, original, decrypt))
            })
            .await;
        Python::attach(|py| {
            let body = match raw {
                Err(e)
                    if e.is_instance_of::<PyValueError>(py)
                        || e.matches(py, invalid.bind(py))? =>
                {
                    return Err(gone(py)?);
                }
                other => other?,
            };
            py.import("knowledge_records")?
                .call_method1("document", (uid, id))?;
            (doc, body).into_py_any(py)
        })
    })
}

#[pyfunction]
fn knowledge_reveal_field<'py>(
    uid: i64,
    id: &Obj<'py>,
    number: &Obj<'py>,
    decrypt: &Obj<'py>,
    invalid: &Obj<'py>,
) -> PyResult<Bound<'py, PyDict>> {
    let py = id.py();
    py.import("knowledge_records")?
        .call_method1("document", (uid, id))?;
    let row = knowledge_masked_fields(&db(py)?, id)?;
    match knowledge_secret(&row, number, decrypt) {
        Ok(Some(hidden)) => Ok(hidden),
        Err(e)
            if !e.is_instance_of::<PyValueError>(py)
                && !e.is_instance_of::<PyRecursionError>(py)
                && !e.matches(py, invalid)? =>
        {
            Err(e)
        }
        _ => Err(gone(py)?),
    }
}

#[pyfunction]
pub(crate) fn knowledge_sheet(
    uid: i64,
    id: Value,
    body: Value,
    request: Value,
    table: Value,
) -> Task {
    Task::new(move |io| async move {
        let check = |py: Python<'_>| {
            py.import("auth")?.call_method1("recheck", (&request,))?;
            py.import("knowledge_records")?
                .call_method1("document", (uid, &id))?;
            Ok::<_, PyErr>(())
        };
        Python::attach(check)?;
        let result = io
            .wait(|py| {
                let source = py
                    .import("knowledge_records")?
                    .call_method1("contents", (&id,))?;
                py.import("asyncio")?
                    .call_method1("to_thread", (table.getattr(py, "indexed")?, source, body))
            })
            .await;
        Python::attach(|py| {
            let result = match result {
                Ok(data) => data,
                Err(e) => {
                    let info = if e.matches(py, &table.bind(py).getattr("Error")?)? {
                        obj!(py,"code"=>"document","message"=>e.value(py).str()?)
                    } else if e.is_instance_of::<PyValueError>(py)
                        || e.is_instance_of::<PyKeyError>(py)
                        || e.is_instance_of::<PyTypeError>(py)
                    {
                        obj!(py,"code"=>"format","message"=>"проверьте условия отбора")
                    } else {
                        return Err(e);
                    };
                    return Err(PyErr::from_value(
                        py.import("knowledge_records")?
                            .call_method1("HTTPException", (422, info))?,
                    ));
                }
            };
            check(py)?;
            Ok(result)
        })
    })
}

#[pyfunction]
fn knowledge_filtered(
    task: Value,
    query: Value,
    scope: Py<PyDict>,
    options: Value,
    uploaded: Value,
    internal: bool,
) -> Task {
    Task::new(move |io| async move {
        let (uid, mut plan) = Python::attach(|py| {
            let app = py.import("knowledge")?;
            let uid = task.bind(py).getattr("user_id")?.extract()?;
            let plan = KnowledgeFilter::new(
                &db(py)?,
                uid,
                scope.bind(py),
                query.bind(py),
                options.bind(py),
                uploaded.bind(py),
                app.as_any(),
            )?;
            Ok::<_, PyErr>((uid, plan))
        })?;
        let hits = match plan.exact.take() {
            Some(exact) => exact.into_any(),
            None => {
                io.wait(|py| {
                    let cache = task.getattr(py, "knowledge_cache")?;
                    let args = (uid, &plan.query, &plan.subset, plan.limit, cache);
                    py.import("knowledge")?.call_method(
                        "_search",
                        args,
                        Some(&obj!(py,"internal"=>internal)),
                    )
                })
                .await?
            }
        };
        Python::attach(|py| {
            let app = py.import("knowledge")?;
            Ok(plan
                .finish(&db(py)?, hits.bind(py), app.as_any())?
                .into_any()
                .unbind())
        })
    })
}

#[pyfunction]
fn knowledge_turn(
    inputs: (Value, Value, Value, Value),
    query: Value,
    cache: Option<Value>,
    found: Value,
    vectors: bool,
    internal: bool,
    limit: usize,
) -> Task {
    Task::new(move |io| async move {
        let (uid, chat, attachments, own) = inputs;
        let mut turn = Python::attach(|py| KnowledgeTurn::new(py, limit));
        let cache =
            cache.unwrap_or_else(|| Python::attach(|py| PyDict::new(py).into_any().unbind()));
        let mut hits = Python::attach(|py| py.None());
        while let Some(docs) = Python::attach(|py| {
            let app = py.import("knowledge")?;
            let inputs = (
                uid.bind(py).clone(),
                chat.bind(py).clone(),
                attachments.bind(py).clone(),
                own.bind(py).clone(),
            );
            let next = turn.advance(
                &db(py)?,
                inputs,
                hits.bind(py),
                found.bind(py),
                &app.getattr("_head")?,
                &app.getattr("visible_ids")?,
            )?;
            Ok::<_, PyErr>(next.map(Bound::unbind))
        })? {
            hits = io
                .wait(|py| {
                    let args = (&uid, &query, docs, limit, &cache, vectors);
                    py.import("knowledge")?.call_method(
                        "_search",
                        args,
                        Some(&obj!(py,"internal"=>internal)),
                    )
                })
                .await?;
        }
        Python::attach(|py| {
            let blocked = turn.blocked.bind(py);
            let result = turn.finish(blocked, found.bind(py))?;
            if !result.0.is_empty() || !blocked.is_empty() {
                let id = chat.bind(py).get_item(PySlice::new(py, 0, 8, 1))?;
                py.import("knowledge")?.getattr("log")?.call_method1(
                    "info",
                    (
                        "знания: чат %s — выдержек вложений %d, кусков баз и истории %d",
                        id,
                        result.0.len(),
                        blocked.len(),
                    ),
                )?;
            }
            result.into_py_any(py)
        })
    })
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(knowledge_receive, m)?)?;
    m.add_function(wrap_pyfunction!(knowledge_read_original, m)?)?;
    m.add_function(wrap_pyfunction!(knowledge_reveal_field, m)?)?;
    m.add_function(wrap_pyfunction!(knowledge_sheet, m)?)?;
    m.add_function(wrap_pyfunction!(knowledge_filtered, m)?)?;
    m.add_function(wrap_pyfunction!(knowledge_turn, m)?)
}
