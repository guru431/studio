//! Изменение источника, права на базу знаний и проверка срока перед записью.
use super::{Task, Value};
use crate::knowledge_index::{
    knowledge_live_doc, knowledge_owned_base, knowledge_purge_base, knowledge_purge_doc,
    knowledge_recycle_base, knowledge_recycle_doc,
};
use crate::knowledge_provider::{knowledge_configure, knowledge_deadline_commit};
use crate::knowledge_store::{knowledge_catalog, knowledge_change_source, knowledge_create_base};
use crate::project_content::content_groups;
use crate::sqlite::{Obj, write_nested};
use pyo3::IntoPyObjectExt;
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList};

fn short(id: &Obj<'_>) -> PyResult<String> {
    Ok(id.extract::<&str>()?.chars().take(8).collect())
}

#[pyfunction]
fn knowledge_set_source<'py>(body: &Obj<'py>) -> PyResult<Obj<'py>> {
    let py = body.py();
    let app = py.import("knowledge")?;
    let (value, rebuild) = knowledge_configure(
        &app.call_method0("source")?,
        body,
        &app.getattr("_shared")?,
        &app.getattr("HTTPException")?,
    )?;
    let db = py.import("state")?.getattr("DB")?;
    let value = value.into_bound_py_any(py)?;
    let count = write_nested(&db, || {
        let key = app.getattr("SOURCE_KEY")?;
        let update = app.getattr("INDEX_QUERIES")?.get_item("rebuild")?;
        knowledge_change_source(&db, key.extract()?, &value, rebuild, update.extract()?)
    })?;
    if let Some(count) = count {
        app.getattr("log")?.call_method1(
            "info",
            ("знания: источник сменён, документов на векторы — %d", count),
        )?;
        app.call_method0("kick")?;
    }
    Ok(value)
}

#[pyfunction]
fn knowledge_new_base<'py>(
    owner: &Obj<'py>,
    name: &Obj<'py>,
    new_id: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    let py = owner.py();
    let app = py.import("knowledge")?;
    let db = py.import("state")?.getattr("DB")?;
    let row = knowledge_create_base(
        &db,
        owner,
        name,
        app.getattr("PERSONAL_BASES_MAX")?.extract()?,
        new_id,
        &app.getattr("_name")?,
        &py.import("clock")?.getattr("NOW")?,
    )?;
    let Some(row) = row else {
        return Err(PyErr::from_value(
            app.call_method1("HTTPException", (409, app.getattr("QUOTA")?))?,
        ));
    };
    let kind = if owner.is_none() {
        "общая".to_string()
    } else {
        format!("учётка {owner}")
    };
    app.getattr("log")?.call_method1(
        "info",
        (
            "знания: база %s создана (%s)",
            short(&row.get_item("id")?)?,
            kind,
        ),
    )?;
    knowledge_catalog(&db, PyList::new(py, [row])?.as_any(), false)?.get_item(0)
}

#[pyfunction]
fn knowledge_require_base<'py>(
    owner: &Obj<'py>,
    base: &Obj<'py>,
    doc: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    let py = owner.py();
    let app = py.import("knowledge")?;
    let db = py.import("state")?.getattr("DB")?;
    let row = knowledge_owned_base(&db, base, owner)?;
    if row.is_none() {
        return Err(PyErr::from_value(
            app.call_method1("HTTPException", (404, app.getattr("GONE")?))?,
        ));
    }
    if doc.is_none() {
        return Ok(row);
    }
    let item = knowledge_live_doc(&db, doc, base)?;
    if item.is_none() {
        return Err(PyErr::from_value(
            app.call_method1("HTTPException", (404, app.getattr("DOC_GONE")?))?,
        ));
    }
    Ok(item)
}

#[pyfunction]
fn knowledge_set_groups<'py>(base: &Obj<'py>, groups: &Obj<'py>) -> PyResult<Bound<'py, PyList>> {
    let py = base.py();
    let app = py.import("knowledge")?;
    let none = py.None().into_bound(py);
    knowledge_require_base(&none, base, &none)?;
    let db = py.import("state")?.getattr("DB")?;
    let clean = match write_nested(&db, || content_groups(&db, base, groups)) {
        Err(e) if e.is_instance_of::<PyValueError>(py) => {
            let issue = obj!(py, "code"=>"group", "message"=>e.value(py).str()?);
            return Err(PyErr::from_value(
                app.call_method1("HTTPException", (422, issue))?,
            ));
        }
        other => other?,
    };
    let kind = if groups.is_none() {
        "все".to_string()
    } else {
        format!("групп {}", groups.len()?)
    };
    app.getattr("log")?.call_method1(
        "info",
        ("знания: доступ к базе %s — %s", short(base)?, kind),
    )?;
    Ok(clean)
}

#[pyfunction]
fn knowledge_delete_shared<'py>(base: &Obj<'py>, doc: &Obj<'py>) -> PyResult<()> {
    let py = base.py();
    let db = py.import("state")?.getattr("DB")?;
    let none = py.None().into_bound(py);
    knowledge_require_base(&none, base, doc)?;
    let record = if doc.is_none() {
        knowledge_purge_base(&db, base, &none)?;
        ("знания: общая база %s удалена", short(base)?)
    } else {
        knowledge_purge_doc(&db, doc, &none)?;
        ("знания: документ %s общей базы удалён", short(doc)?)
    };
    py.import("knowledge")?
        .getattr("log")?
        .call_method1("info", record)?;
    Ok(())
}

#[pyfunction]
fn knowledge_trash<'py>(uid: i64, base: &Obj<'py>, doc: &Obj<'py>) -> PyResult<()> {
    let py = base.py();
    let db = py.import("state")?.getattr("DB")?;
    knowledge_require_base(uid.into_pyobject(py)?.as_any(), base, doc)?;
    let now = py.import("clock")?.call_method0("NOW")?;
    let record = if doc.is_none() {
        knowledge_recycle_base(&db, &now, base)?;
        ("знания: база %s в корзине", short(base)?)
    } else {
        knowledge_recycle_doc(&db, &now, doc)?;
        ("знания: документ %s в корзине", short(doc)?)
    };
    py.import("knowledge")?
        .getattr("log")?
        .call_method1("info", record)?;
    Ok(())
}

#[pyfunction]
fn verify_deadline(_slot: Value, reader: Value, doc: Value, key: Value) -> Task {
    Task::new(move |io| async move {
        io.wait(|py| {
            let check = py
                .import("knowledge_records")?
                .getattr("_verify_deadline")?;
            py.import("async_file")?
                .call_method1("file_io", (check, reader, doc, key))
        })
        .await
    })
}

#[pyfunction]
fn knowledge_save_deadline(uid: Value, id: Value, body: Value, request: Value) -> Task {
    Task::new(move |io| async move {
        let (doc, key, verify) = Python::attach(|py| -> PyResult<_> {
            let records = py.import("knowledge_records")?;
            py.import("operations")?.call_method1("check", (&uid,))?;
            let doc = records.call_method1("document", (&uid, &id))?;
            let key = body.getattr(py, "key")?;
            let cached = records.getattr("_DEADLINES")?.contains((&id, &key))?;
            Ok((doc.unbind(), key, !cached))
        })?;
        let found = if verify {
            let found = io
                .wait(|py| {
                    let reader = py
                        .import("db")?
                        .call_method1("reader", (py.import("state")?.getattr("DB")?,))?;
                    let slots = py.import("knowledge_records")?.getattr("SEARCH_SLOTS")?;
                    py.import("studio_native")?.call_method1(
                        "within",
                        (
                            slots,
                            wrap_pyfunction!(verify_deadline, py)?,
                            reader,
                            &doc,
                            key,
                        ),
                    )
                })
                .await?;
            Some(Python::attach(|py| found.extract(py))?)
        } else {
            None
        };
        Python::attach(|py| {
            let result = knowledge_deadline_commit(
                &py.import("state")?.getattr("DB")?,
                uid.bind(py),
                id.bind(py),
                doc.bind(py),
                body.bind(py),
                request.bind(py),
                found,
            )?;
            Ok(result.into_any().unbind())
        })
    })
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(knowledge_set_source, m)?)?;
    m.add_function(wrap_pyfunction!(knowledge_new_base, m)?)?;
    m.add_function(wrap_pyfunction!(knowledge_require_base, m)?)?;
    m.add_function(wrap_pyfunction!(knowledge_set_groups, m)?)?;
    m.add_function(wrap_pyfunction!(knowledge_delete_shared, m)?)?;
    m.add_function(wrap_pyfunction!(knowledge_trash, m)?)?;
    m.add_function(wrap_pyfunction!(knowledge_save_deadline, m)?)
}
