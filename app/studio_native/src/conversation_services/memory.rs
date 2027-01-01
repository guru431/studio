//! Записи памяти учётки и проекта. Чтение текста для системного сообщения
//! начинается только после проверки переключателя выбранной области.
use super::{db, new_id, uid};
use crate::chat_submission::rejected;
use crate::dialog_library::chat_memory_block;
use crate::knowledge_store::chat_memory_save;
use crate::library_templates::{library_memory_clear, library_memory_forget};
use crate::sqlite::Obj;
use pyo3::exceptions::PyRuntimeError;
use pyo3::prelude::*;
use pyo3::types::PyBool;

#[pyfunction]
pub(crate) fn chat_memory_add<'py>(
    user: &Obj<'py>,
    raw: &str,
    project: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    let py = user.py();
    let app = py.import("memory")?;
    let maximum = app.getattr("MAX_ITEMS")?.extract()?;
    let limits = (app.getattr("ITEM_MAX")?.extract()?, maximum);
    let hooks = (
        wrap_pyfunction!(new_id, py)?.into_any(),
        app.getattr("security")?.getattr("encrypt")?,
        app.getattr("clock")?.getattr("NOW")?,
    );
    let Some(id) = chat_memory_save(&db(py)?, user, project, raw, limits, hooks)? else {
        return Err(PyErr::from_value(
            app.call_method1("HTTPException", (422, app.getattr("INVALID")?))?,
        ));
    };
    if id.is_instance_of::<PyBool>() && !id.is_truthy()? {
        let message = format!("в памяти уже {maximum} записей — удалите ненужные");
        return Err(rejected(&app, 409, "memory_full", message)?);
    }
    app.getattr("log")?
        .call_method1("info", ("пользователь %d: память — запись добавлена", user))?;
    Ok(id)
}

#[pyfunction]
pub(crate) fn chat_memory_forget<'py>(
    user: &Obj<'py>,
    item: &Obj<'py>,
    project: &Obj<'py>,
) -> PyResult<bool> {
    let py = user.py();
    let removed = library_memory_forget(&db(py)?, user, project, item)?;
    if removed {
        py.import("memory")?
            .getattr("log")?
            .call_method1("info", ("пользователь %d: память — запись удалена", user))?;
    }
    Ok(removed)
}

#[pyfunction]
pub(crate) fn chat_memory_clear(user: &Obj<'_>) -> PyResult<i64> {
    let py = user.py();
    let count = library_memory_clear(&db(py)?, user)?;
    py.import("memory")?.getattr("log")?.call_method1(
        "info",
        ("пользователь %d: память очищена (%d)", user, count),
    )?;
    Ok(count)
}

#[pyfunction]
fn chat_memory_post<'py>(request: &Obj<'py>, text: &str) -> PyResult<Obj<'py>> {
    let py = request.py();
    let app = py.import("memory")?;
    let user = uid(request)?;
    app.getattr("operations")?.call_method1("check", (&user,))?;
    let id = chat_memory_add(&user, text, &py.None().into_bound(py))?;
    for row in app.call_method1("list_for", (user,))?.try_iter()? {
        let row = row?;
        if row.get_item("id")?.eq(&id)? {
            return Ok(row);
        }
    }
    Err(PyRuntimeError::new_err("missing memory record"))
}

#[pyfunction]
pub(crate) fn chat_memory_context<'py>(user: &Obj<'py>, project: &Obj<'py>) -> PyResult<String> {
    let py = user.py();
    let app = py.import("chat_system")?;
    let memory = app.getattr("memory")?;
    if !memory
        .call_method1("enabled", (user, project))?
        .is_truthy()?
    {
        return Ok(String::new());
    }
    let rows = memory.call_method1("list_for", (user, project))?;
    let limits = (
        memory.getattr("BLOCK_MAX")?.extract()?,
        memory.getattr("ITEM_MAX")?.extract()?,
        app.getattr("CUT")?.extract()?,
    );
    chat_memory_block(
        project,
        &rows,
        app.getattr("MEMORY_HEAD")?.extract()?,
        limits,
        memory.getattr("EMPTY")?.extract()?,
    )
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(chat_memory_add, m)?)?;
    m.add_function(wrap_pyfunction!(chat_memory_forget, m)?)?;
    m.add_function(wrap_pyfunction!(chat_memory_clear, m)?)?;
    m.add_function(wrap_pyfunction!(chat_memory_post, m)?)?;
    m.add_function(wrap_pyfunction!(chat_memory_context, m)?)?;
    Ok(())
}
