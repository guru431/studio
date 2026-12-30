//! Подписки рабочих записей. Сверяем текущую версию после ожидания слота и перед публикацией.
use super::gather;
use crate::async_task::{Io, Task, Value};
use crate::sqlite::Obj;
use crate::work_items::{WorkRecords, fail};
use crate::work_schedule::{work_publish, work_retry};
use pyo3::IntoPyObjectExt;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList};
use std::sync::Arc;

async fn limited(
    io: &Io,
    call: impl for<'py> FnOnce(Python<'py>) -> PyResult<Obj<'py>>,
) -> PyResult<Value> {
    let slots = Python::attach(|py| py.import("work_news")?.getattr("SLOTS").map(Bound::unbind))?;
    io.wait(|py| slots.bind(py).call_method0("acquire")).await?;
    let result = io.wait(call).await;
    Python::attach(|py| slots.call_method0(py, "release"))?;
    result
}

#[pyfunction]
fn work_research(query: String, request: Value) -> Task {
    Task::new(move |io| async move {
        Python::attach(|py| {
            let news = py.import("work_news")?;
            news.call_method0("allowed")?;
            if crate::text::trim(&query).is_empty() {
                return Err(fail(
                    &news.getattr("HTTPException")?,
                    422,
                    "query",
                    "укажите тему",
                )?);
            }
            Ok(())
        })?;
        let result = limited(&io, |py| {
            py.import("auth")?.call_method1("recheck", (&request,))?;
            py.import("work_news")?
                .call_method1("search_topic", (query,))
        })
        .await?;
        Python::attach(|py| {
            let news = py.import("work_news")?;
            py.import("auth")?.call_method1("recheck", (request,))?;
            news.call_method0("allowed")?;
            let result = result.bind(py);
            let links = result.call_method1("get", ("results",))?;
            if !links.is_truthy()? {
                return Err(fail(
                    &news.getattr("HTTPException")?,
                    404,
                    "empty",
                    "нет результатов поиска",
                )?);
            }
            let now = news.getattr("clock")?.call_method0("NOW")?;
            Ok(
                obj!(py,"text"=>result.get_item("text")?, "links"=>links, "created"=>now)
                    .into_any()
                    .unbind(),
            )
        })
    })
}

struct Digest {
    work: Py<WorkRecords>,
    id: String,
    request: Value,
    item: Py<PyDict>,
    title: Value,
    search: bool,
}

impl Digest {
    fn check(&self, py: Python<'_>) -> PyResult<()> {
        if !self.request.is_none(py) {
            py.import("auth")?
                .call_method1("recheck", (&self.request,))?;
        }
        let work = self.work.get();
        let news = py.import("work_news")?;
        news.getattr("operations")?
            .call_method1("check", (work.uid,))?;
        news.call_method0("allowed")?;
        let revision = self.item.bind(py).as_any().get_item("revision")?;
        work.recheck(&self.id, &revision, true)
    }

    fn source(self: Arc<Self>, url: Value) -> Task {
        Task::new(move |io| async move {
            let found = limited(&io, |py| {
                self.check(py)?;
                py.import("work_news")?
                    .call_method1("source", (&url, &self.title))
            })
            .await?;
            Python::attach(|py| (url, found).into_py_any(py))
        })
    }

    async fn publish(self: &Arc<Self>, io: &Io, sources: Vec<Value>) -> PyResult<Value> {
        let pages = io
            .wait(|py| {
                let requests = sources
                    .into_iter()
                    .map(|url| self.clone().source(url))
                    .collect();
                gather(py, requests)
            })
            .await?;
        // Передавать тему поиску можно только с отдельной отметкой подписки.
        if self.search {
            let result = limited(io, |py| {
                self.check(py)?;
                py.import("work_news")?
                    .call_method1("topic_stories", (&self.title,))
            })
            .await?;
            Python::attach(|py| {
                pages
                    .bind(py)
                    .cast::<PyList>()?
                    .append((&self.title, result))
            })?;
        }
        Python::attach(|py| {
            self.check(py)?;
            let news = py.import("work_news")?;
            let notes = news.getattr("notes")?;
            let work = self.work.get();
            let date = notes
                .call_method1("local_now", (work.uid,))?
                .call_method0("date")?;
            let digest = work_publish(
                work,
                self.item.bind(py),
                pages.bind(py),
                &date,
                &news.getattr("next_time")?,
                &news.getattr("clock")?.getattr("NOW")?,
                &notes.getattr("encode")?,
            )?;
            Ok(digest.into_any().unbind())
        })
    }
}

#[pyfunction]
fn work_digest(uid: i64, id: String, request: Value) -> Task {
    Task::new(move |io| async move {
        let (run, sources, active) = Python::attach(|py| {
            let news = py.import("work_news")?;
            let active = news.getattr("RUNNING")?;
            let error = news.getattr("HTTPException")?;
            if active.contains(&id)? {
                return Err(fail(&error, 409, "busy", "сводка уже готовится")?);
            }
            news.call_method0("allowed")?;
            let work = news
                .getattr("notes")?
                .call_method1("store", (uid,))?
                .cast_into::<WorkRecords>()?
                .unbind();
            let item = work.get().item(py, &id, false, true)?;
            let note = item.as_any().get_item("note")?;
            if !note.get_item("status")?.eq("active")? {
                return Err(fail(&error, 409, "inactive", "сначала включите подписку")?);
            }
            let title = note.get_item("title")?.unbind();
            let search = note.get_item("search_topic")?.is_truthy()?;
            let sources = note.get_item("sources")?.extract()?;
            active.call_method1("add", (&id,))?;
            Ok((
                Arc::new(Digest {
                    work,
                    id,
                    request,
                    item: item.unbind(),
                    title,
                    search,
                }),
                sources,
                active.unbind(),
            ))
        })?;
        let result = run.publish(&io, sources).await;
        Python::attach(|py| active.call_method1(py, "discard", (&run.id,)))?;
        result
    })
}

#[pyfunction]
fn work_daily(uid: i64, id: String, revision: i64) -> Task {
    Task::new(move |io| async move {
        let outcome = async {
            let current = Python::attach(|py| {
                let news = py.import("work_news")?;
                news.getattr("operations")?.call_method1("check", (uid,))?;
                let work = news.getattr("notes")?.call_method1("store", (uid,))?;
                work.cast::<WorkRecords>()?
                    .get()
                    .monitor_revision(py, &id)?
                    .eq(revision)
            })?;
            if !current {
                return Ok(());
            }
            let result = io
                .wait(|py| py.import("work_news")?.call_method1("run", (uid, &id)))
                .await?;
            Python::attach(|py| {
                let result = result.bind(py);
                if result.get_item("added")?.is_truthy()?
                    || result.get_item("failed")?.is_truthy()?
                        && result.get_item("first")?.is_truthy()?
                {
                    py.import("work_news")?
                        .getattr("notes")?
                        .call_method1("notify", (uid, &id))?;
                }
                Ok::<_, PyErr>(())
            })
        }
        .await;
        Python::attach(|py| {
            let news = py.import("work_news")?;
            if let Err(e) = outcome {
                if !e.matches(py, &news.getattr("HTTPException")?)? {
                    return Err(e);
                }
                work_retry(
                    &py.import("state")?.getattr("DB")?,
                    &id,
                    revision,
                    &news.getattr("clock")?.getattr("NOW")?,
                )?;
            }
            Ok(py.None())
        })
    })
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(work_digest, m)?)?;
    m.add_function(wrap_pyfunction!(work_research, m)?)?;
    m.add_function(wrap_pyfunction!(work_daily, m)?)
}
