//! Выдача и правка библиотек ролей и навыков, личная и проектная память.
use crate::dialog_library::{
    library_defaults_query, library_role_update, library_skill_write, library_skills_query,
};
use crate::knowledge_context::{chat_memory_items, chat_memory_query, chat_memory_write};
use crate::personas::{role_rows, skill_rows};
use crate::sqlite::{Db, Obj};
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PyTuple};
type List<'py> = Bound<'py, PyList>;

fn execute<'py>(db: &Obj<'py>, query: Obj<'py>) -> PyResult<Obj<'py>> {
    db.call_method1("execute", query.cast::<PyTuple>()?)
}

#[pyfunction]
pub(super) fn library_default_list<'py>(
    db: &Obj<'py>,
    lang: Obj<'py>,
    skills: bool,
) -> PyResult<List<'py>> {
    let (sql, args) = library_defaults_query(lang, skills);
    let rows = db.run(&sql, args)?;
    if skills {
        skill_rows(&rows, true, true)
    } else {
        role_rows(&rows, true)
    }
}

#[pyfunction]
pub(super) fn library_account_roles<'py>(db: &Obj<'py>, uid: &Obj<'py>) -> PyResult<List<'py>> {
    let rows = db.run(
        "SELECT * FROM chat_roles WHERE user_id = ? ORDER BY position, created, id",
        (uid,),
    )?;
    role_rows(&rows, false)
}

#[pyfunction]
pub(super) fn library_account_skills<'py>(
    db: &Obj<'py>,
    uid: &Obj<'py>,
    scope: &Obj<'py>,
    scopes: &Bound<'py, PyDict>,
) -> PyResult<List<'py>> {
    let (sql, args) = library_skills_query(uid, scope, scopes)?;
    skill_rows(&db.run(&sql, args)?, false, false)
}

#[pyfunction]
pub(super) fn library_account_role<'py>(
    db: &Obj<'py>,
    uid: &Obj<'py>,
    id: &Obj<'py>,
) -> PyResult<Option<Obj<'py>>> {
    let row = db.one(
        "SELECT * FROM chat_roles WHERE id = ? AND user_id = ?",
        (id, uid),
    )?;
    if row.is_none() {
        return Ok(None);
    }
    role_rows(&PyList::new(db.py(), [row])?.into_any(), false)?
        .get_item(0)
        .map(Some)
}

#[pyfunction]
pub(super) fn library_account_skill<'py>(
    db: &Obj<'py>,
    uid: &Obj<'py>,
    id: &Obj<'py>,
) -> PyResult<Option<Obj<'py>>> {
    let row = db.one(
        "SELECT * FROM skills WHERE id = ? AND user_id = ?",
        (id, uid),
    )?;
    if row.is_none() {
        return Ok(None);
    }
    skill_rows(&PyList::new(db.py(), [row])?.into_any(), false, true)?
        .get_item(0)
        .map(Some)
}

#[pyfunction]
pub(super) fn library_edit_role<'py>(
    db: &Obj<'py>,
    row: &Obj<'py>,
    name: Obj<'py>,
    text: Obj<'py>,
    now: &Obj<'py>,
    id: &Obj<'py>,
    default: bool,
) -> PyResult<()> {
    execute(db, library_role_update(row, name, text, now, id, default)?)?;
    Ok(())
}

#[pyfunction]
pub(super) fn library_edit_skill<'py>(
    db: &Obj<'py>,
    body: &Obj<'py>,
    id: &Obj<'py>,
    uid: &Obj<'py>,
    now: &Obj<'py>,
) -> PyResult<()> {
    let none = db.py().None().into_bound(db.py());
    let (sql, args) = library_skill_write(body, id, uid, &none, now)?;
    db.run(sql, args)?;
    Ok(())
}

#[pyfunction]
pub(super) fn library_memory_items<'py>(
    db: &Obj<'py>,
    uid: &Obj<'py>,
    project: &Obj<'py>,
    decrypt: &Obj<'py>,
    invalid: &Obj<'py>,
    fallback: &Obj<'py>,
) -> PyResult<List<'py>> {
    let rows = execute(db, chat_memory_query(uid, project, "list")?)?;
    chat_memory_items(&rows, decrypt, invalid, fallback)
}

#[pyfunction]
pub(super) fn library_memory_ids<'py>(
    db: &Obj<'py>,
    uid: &Obj<'py>,
    project: &Obj<'py>,
) -> PyResult<List<'py>> {
    let rows = execute(db, chat_memory_query(uid, project, "ids")?)?;
    let out = PyList::empty(db.py());
    for row in rows.try_iter()? {
        out.append(row?.get_item(0)?)?;
    }
    Ok(out)
}

#[pyfunction]
pub(super) fn library_memory_enabled<'py>(
    db: &Obj<'py>,
    uid: &Obj<'py>,
    project: &Obj<'py>,
) -> PyResult<bool> {
    let row = execute(db, chat_memory_query(uid, project, "enabled")?)?.call_method0("fetchone")?;
    Ok(!row.is_none() && row.get_item(0)?.is_truthy()?)
}

#[pyfunction]
pub(super) fn library_memory_forget<'py>(
    db: &Obj<'py>,
    uid: &Obj<'py>,
    project: &Obj<'py>,
    id: &Obj<'py>,
) -> PyResult<bool> {
    execute(db, chat_memory_write(uid, project, id, None)?)?
        .getattr("rowcount")?
        .eq(1)
}

#[pyfunction]
pub(super) fn library_default_role<'py>(db: &Obj<'py>, id: &Obj<'py>) -> PyResult<Obj<'py>> {
    db.one("SELECT * FROM role_defaults WHERE id = ?", (id,))
}

#[pyfunction]
pub(super) fn library_remove_role_default<'py>(db: &Obj<'py>, id: &Obj<'py>) -> PyResult<i64> {
    db.run("DELETE FROM role_defaults WHERE id = ?", (id,))?
        .getattr("rowcount")?
        .extract()
}

#[pyfunction]
pub(super) fn library_remove_role<'py>(
    db: &Obj<'py>,
    id: &Obj<'py>,
    uid: &Obj<'py>,
) -> PyResult<i64> {
    db.run(
        "DELETE FROM chat_roles WHERE id = ? AND user_id = ?",
        (id, uid),
    )?
    .getattr("rowcount")?
    .extract()
}

#[pyfunction]
pub(super) fn library_default_skill<'py>(db: &Obj<'py>, id: &Obj<'py>) -> PyResult<Obj<'py>> {
    db.one("SELECT * FROM skill_defaults WHERE id = ?", (id,))
}

#[pyfunction]
pub(super) fn library_remove_skill_default<'py>(db: &Obj<'py>, id: &Obj<'py>) -> PyResult<i64> {
    db.run("DELETE FROM skill_defaults WHERE id = ?", (id,))?
        .getattr("rowcount")?
        .extract()
}

#[pyfunction]
pub(super) fn library_remove_skill<'py>(
    db: &Obj<'py>,
    id: &Obj<'py>,
    uid: &Obj<'py>,
) -> PyResult<i64> {
    db.run("DELETE FROM skills WHERE id = ? AND user_id = ?", (id, uid))?
        .getattr("rowcount")?
        .extract()
}

#[pyfunction]
pub(super) fn library_memory_clear<'py>(db: &Obj<'py>, uid: &Obj<'py>) -> PyResult<i64> {
    db.run("DELETE FROM user_memory WHERE user_id = ?", (uid,))?
        .getattr("rowcount")?
        .extract()
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(library_default_list, m)?)?;
    m.add_function(wrap_pyfunction!(library_account_roles, m)?)?;
    m.add_function(wrap_pyfunction!(library_account_skills, m)?)?;
    m.add_function(wrap_pyfunction!(library_account_role, m)?)?;
    m.add_function(wrap_pyfunction!(library_account_skill, m)?)?;
    m.add_function(wrap_pyfunction!(library_edit_role, m)?)?;
    m.add_function(wrap_pyfunction!(library_edit_skill, m)?)?;
    m.add_function(wrap_pyfunction!(library_memory_items, m)?)?;
    m.add_function(wrap_pyfunction!(library_memory_ids, m)?)?;
    m.add_function(wrap_pyfunction!(library_memory_enabled, m)?)?;
    m.add_function(wrap_pyfunction!(library_memory_forget, m)?)?;
    m.add_function(wrap_pyfunction!(library_default_role, m)?)?;
    m.add_function(wrap_pyfunction!(library_remove_role_default, m)?)?;
    m.add_function(wrap_pyfunction!(library_remove_role, m)?)?;
    m.add_function(wrap_pyfunction!(library_default_skill, m)?)?;
    m.add_function(wrap_pyfunction!(library_remove_skill_default, m)?)?;
    m.add_function(wrap_pyfunction!(library_remove_skill, m)?)?;
    m.add_function(wrap_pyfunction!(library_memory_clear, m)?)?;
    Ok(())
}
