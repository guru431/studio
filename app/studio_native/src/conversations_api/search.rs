//! Запросы истории и обслуживание индекса FTS.
use super::{Dict, db, uid};
use crate::owner_lists::search_model_list;
use crate::search_request::search_request;
use crate::search_store::{search_compose, search_rebuild, search_restore};
use crate::sqlite::Obj;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList};

#[pyfunction]
fn history_reindex(conn: &Obj<'_>) -> PyResult<()> {
    let app = conn.py().import("search")?;
    let body = app
        .getattr("db")?
        .getattr("YO")?
        .call_method1("format", ("body",))?;
    search_rebuild(conn, app.getattr("TITLES")?.cast()?, body.extract()?)
}

#[pyfunction]
fn history_reindex_item(section: &str, item_id: &Obj<'_>) -> PyResult<()> {
    let py = item_id.py();
    let app = py.import("search")?;
    search_restore(
        &db(py)?,
        section,
        item_id,
        app.getattr("TITLES")?.cast()?,
        app.getattr("ITEM_DOCS")?.cast()?,
    )
}

#[pyfunction]
fn history_compose_once(conn: &Obj<'_>) -> PyResult<usize> {
    let app = conn.py().import("search")?;
    let count = search_compose(conn, app.getattr("NFC_FLAG")?.extract()?)?;
    if count > 0 {
        app.getattr("log")?
            .call_method1("info", ("search: %d строк индекса — в NFC", count))?;
    }
    Ok(count)
}

#[pyfunction]
fn history_search<'py>(request: &Obj<'py>, body: &Obj<'py>) -> PyResult<Dict<'py>> {
    let py = request.py();
    let app = py.import("search")?;
    let lock = app.getattr("lock_policy")?;
    let rules = (
        app.getattr("WORDS_MAX")?.extract()?,
        app.getattr("YEARS")?.extract()?,
        app.getattr("DAYS_WORDS")?,
        app.getattr("EMPTY")?,
    );
    let access = (
        app.getattr("chat_projects")?.getattr("access")?,
        lock.getattr("hidden")?,
        app.getattr("HTTPException")?,
    );
    let display = (
        app.getattr("TITLES")?.cast_into()?,
        app.getattr("THUMBNAILS")?.cast_into()?,
        lock.getattr("media_sections")?,
        app.getattr("MARK")?,
        app.getattr("SNIPPET_TOKENS")?,
        app.getattr("TITLE_MAX")?.extract()?,
    );
    let clauses = (
        app.getattr("KNOWN")?.extract()?,
        app.getattr("TRASHED")?.extract()?,
        app.getattr("UNCHOSEN")?.extract()?,
    );
    let Some(result) = search_request(&db(py)?, request, body, rules, access, clauses, display)?
    else {
        return Ok(obj!(py,"items"=>PyList::empty(py),"more"=>false));
    };
    let count = result.as_any().get_item("items")?.len()?;
    app.getattr("log")?
        .call_method1("info", ("search: %d", count))?;
    Ok(result)
}

#[pyfunction]
fn history_search_models<'py>(request: &Obj<'py>) -> PyResult<Dict<'py>> {
    let py = request.py();
    let app = py.import("search")?;
    let digest = request.getattr("state")?.getattr("digest")?;
    let hidden = app
        .getattr("lock_policy")?
        .call_method1("hidden", (digest,))?;
    let models = search_model_list(
        &db(py)?,
        &uid(request)?,
        app.getattr("TRASHED")?.extract()?,
        app.getattr("UNCHOSEN")?.extract()?,
        &app.getattr("TITLES")?,
        &hidden,
    )?;
    Ok(obj!(py,"models"=>models))
}
pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(history_reindex, m)?)?;
    m.add_function(wrap_pyfunction!(history_reindex_item, m)?)?;
    m.add_function(wrap_pyfunction!(history_compose_once, m)?)?;
    m.add_function(wrap_pyfunction!(history_search, m)?)?;
    m.add_function(wrap_pyfunction!(history_search_models, m)?)?;
    Ok(())
}
