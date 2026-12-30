//! Очередь индексации, получение эмбеддингов и выбор между векторным и текстовым поиском.
use super::{IndexBatches, KnowledgeSearch};
use crate::async_task::{Io, Task, Value};
use crate::knowledge_index::knowledge_index_state;
use crate::knowledge_provider::{knowledge_embedding_reply, knowledge_embedding_requests};
use crate::knowledge_search::{knowledge_vector_key, knowledge_worker_next};
use crate::sqlite::Obj;
use pyo3::IntoPyObjectExt;
use pyo3::exceptions::PyException;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PyString, PyTuple};

fn with_index<T>(
    read: impl for<'py> FnOnce(&Bound<'py, PyModule>, &Obj<'py>) -> PyResult<T>,
) -> PyResult<T> {
    Python::attach(|py| {
        let app = py.import("knowledge")?;
        read(&app, &app.getattr("state")?.getattr("DB")?)
    })
}

#[pyfunction]
fn knowledge_embed(
    found: &Obj<'_>,
    texts: &Bound<'_, PyList>,
    batch: usize,
    timeout: Value,
    error: Value,
    post: Value,
) -> PyResult<Task> {
    let py = found.py();
    let (conn, requests) = knowledge_embedding_requests(found, texts, batch, error.bind(py))?;
    let conn = conn.unbind();
    let requests = requests.extract::<Vec<Value>>()?;
    let output = PyList::empty(py).unbind();
    Ok(Task::new(move |io| async move {
        for payload in requests {
            let reply = io
                .wait(|py| {
                    post.bind(py)
                        .call1((&conn, "/embeddings", &payload, &timeout))
                })
                .await?;
            Python::attach(|py| {
                knowledge_embedding_reply(
                    output.bind(py),
                    payload.bind(py),
                    reply.bind(py),
                    error.bind(py),
                )
            })?;
        }
        Ok(output.into_any())
    }))
}

#[pyfunction]
fn knowledge_drain() -> Task {
    Task::new(move |io| async move {
        while let Some(document) = with_index(|app, db| {
            let Some((id, user)) = knowledge_worker_next(db)? else {
                return Ok(None);
            };
            app.setattr("ACTIVE_USER", user)?;
            Ok(Some(id.unbind()))
        })? {
            let result = io
                .wait(|py| {
                    py.import("knowledge")?
                        .call_method1("_vectors", (&document,))
                })
                .await;
            with_index(|app, db| {
                let py = app.py();
                app.setattr("ACTIVE_USER", py.None())?;
                match result {
                    Ok(_) => Ok(()),
                    Err(err) if err.is_instance_of::<PyException>(py) => {
                        knowledge_index_state(db, &PyString::new(py, "error"), document.bind(py))?;
                        app.getattr("log")?.call_method1(
                            "warning",
                            (
                                "знания: ошибка индексирования (%s)",
                                err.get_type(py).name()?,
                            ),
                        )?;
                        Ok(())
                    }
                    Err(err) => Err(err),
                }
            })?;
        }
        Ok(Python::attach(|py| py.None()))
    })
}

#[pyfunction]
fn knowledge_index_batches(document: Value, size: usize, overlap: usize) -> PyResult<Task> {
    let mut job = with_index(|_, db| IndexBatches::new(db, document.bind(db.py()), size, overlap))?;
    Ok(Task::new(move |io| async move {
        let mut vectors: Option<Py<PyList>> = None;
        let result: PyResult<()> = async {
            while let Some((texts, internal)) = with_index(|app, db| {
                let active = app.getattr("INDEX_QUERIES")?.get_item("active")?;
                let count = app.getattr("EMBED_BATCH")?.extract()?;
                let batch = job.advance(
                    db,
                    vectors.as_ref().map(|v| v.bind(app.py())),
                    active.extract()?,
                    count,
                    &app.getattr("_source_conn")?,
                    &app.getattr("_private_attachment")?,
                )?;
                Ok(batch.map(|(texts, internal)| (texts.unbind(), internal)))
            })? {
                let response = io
                    .wait(|py| {
                        py.import("knowledge")?.call_method(
                            "embed",
                            (texts,),
                            Some(&obj!(py, "internal"=>internal)),
                        )
                    })
                    .await?;
                vectors = Some(Python::attach(|py| -> PyResult<_> {
                    Ok(response.into_bound(py).cast_into::<PyList>()?.unbind())
                })?);
            }
            Ok(())
        }
        .await;
        with_index(|app, db| {
            let py = db.py();
            if let Err(err) = result {
                if !err.matches(py, &app.getattr("SourceError")?)? {
                    return Err(err);
                }
                let code = err.value(py).getattr("code")?;
                if job.failed(db, &code)? {
                    let prefix: String = document
                        .bind(py)
                        .extract::<&str>()?
                        .chars()
                        .take(8)
                        .collect();
                    app.getattr("log")?.call_method1(
                        "warning",
                        (
                            "знания: документ %s — векторы не получены (%s)",
                            prefix,
                            code,
                        ),
                    )?;
                }
            }
            Ok(py.None())
        })
    }))
}

fn failed(cache: &Py<PyDict>, err: PyErr, words: &str) -> PyResult<()> {
    Python::attach(|py| {
        let app = py.import("knowledge")?;
        if !err.matches(py, &app.getattr("SourceError")?)? {
            return Err(err);
        }
        cache.bind(py).set_item("down", true)?;
        app.getattr("log")?
            .call_method1("warning", (words, err.value(py).getattr("code")?))?;
        Ok(())
    })
}

async fn similar(
    io: &Io,
    query: &Value,
    queries: &Py<PyTuple>,
    cache: &Py<PyDict>,
    internal: bool,
) -> PyResult<Vec<i64>> {
    let key = with_index(|app, db| {
        let py = db.py();
        let key = knowledge_vector_key(
            db,
            query.bind(py),
            queries.extract(py)?,
            cache.bind(py),
            internal,
            &app.getattr("_source_conn")?,
        )?;
        key.map(|value| value.into_py_any(py)).transpose()
    })?;
    let Some(key) = key else { return Ok(vec![]) };
    if !Python::attach(|py| cache.bind(py).contains(&key))? {
        let response = io
            .wait(|py| {
                let app = py.import("knowledge")?;
                app.call_method(
                    "embed",
                    (PyList::new(py, [query])?, app.getattr("TURN_TIMEOUT_SEC")?),
                    Some(&obj!(py, "internal"=>internal)),
                )
            })
            .await;
        match response {
            Ok(values) => {
                Python::attach(|py| cache.bind(py).set_item(&key, values.bind(py).get_item(0)?))?
            }
            Err(err) => {
                failed(cache, err, "знания: вектор запроса не получен (%s)")?;
                return Ok(vec![]);
            }
        }
    }
    let ids = io
        .wait(|py| {
            py.import("knowledge")?.call_method1(
                "_nearest",
                (cache.bind(py).as_any().get_item(key)?, queries),
            )
        })
        .await?;
    Python::attach(|py| ids.extract(py))
}

#[pyfunction]
fn knowledge_search(
    query: Value,
    docs: Value,
    limit: Value,
    cache: Py<PyDict>,
    vectors: bool,
    internal: bool,
) -> PyResult<Task> {
    let mut lookup = with_index(|app, db| {
        KnowledgeSearch::new(
            db,
            query.bind(db.py()),
            docs.bind(db.py()),
            &app.getattr("_match")?,
            app.getattr("CANDIDATES")?.extract()?,
            vectors,
            internal,
        )
    })?;
    Ok(Task::new(move |io| async move {
        let ids = match &lookup.queries {
            Some(queries) => similar(&io, &query, queries, &cache, internal).await?,
            None => Vec::new(),
        };
        let texts = with_index(|app, db| {
            let texts = lookup.rank(
                db,
                ids,
                app.getattr("RRF_K")?.extract()?,
                cache.bind(db.py()),
                &app.getattr("_source_conn")?,
            )?;
            Ok(texts.map(Bound::unbind))
        })?;
        let mut scores = Python::attach(|py| py.None());
        if let Some(texts) = texts {
            let response = io
                .wait(|py| {
                    py.import("knowledge")?.call_method(
                        "rerank",
                        (query, texts),
                        Some(&obj!(py, "internal"=>internal)),
                    )
                })
                .await;
            match response {
                Ok(value) => scores = value,
                Err(err) => failed(&cache, err, "знания: переранжирование не прошло (%s)")?,
            }
        }
        Python::attach(|py| {
            lookup
                .hits(
                    scores.bind(py),
                    limit.bind(py),
                    &py.import("knowledge")?.getattr("Hit")?,
                )?
                .into_py_any(py)
        })
    }))
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(knowledge_embed, m)?)?;
    m.add_function(wrap_pyfunction!(knowledge_drain, m)?)?;
    m.add_function(wrap_pyfunction!(knowledge_index_batches, m)?)?;
    m.add_function(wrap_pyfunction!(knowledge_search, m)?)
}
