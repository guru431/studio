//! Личные роли и навыки. Лимиты и первый перенос быстрых действий входят
//! в транзакцию создания навыка. Для сортировки заполнение остаётся отдельным.
use super::{db, new_id};
use crate::async_task::{Io, Task, Value};
use crate::dialog_preferences::{dialog_update_role, dialog_update_skill};
use crate::library_store::{
    library_apply_order, library_insert_role, library_insert_skill, library_install_roles,
    library_install_skills, library_seed_roles, library_seed_skills,
};
use crate::library_templates::{
    library_account_role, library_account_roles, library_account_skill, library_account_skills,
    library_default_role, library_default_skill, library_edit_role, library_edit_skill,
    library_remove_role, library_remove_role_default, library_remove_skill,
    library_remove_skill_default,
};
use crate::personas::{role_rows, skill_rows};
use crate::sqlite::{Obj, write_in, write_nested};
use pyo3::prelude::*;
use pyo3::types::{PyList, PySlice};

type List<'py> = Bound<'py, PyList>;
type Pair<'py> = (Obj<'py>, Obj<'py>);

fn error(app: &Obj<'_>, status: u16, key: &str) -> PyResult<PyErr> {
    Ok(PyErr::from_value(app.call_method1(
        "HTTPException",
        (status, app.getattr(key)?),
    )?))
}

fn dates(py: Python<'_>) -> PyResult<Pair<'_>> {
    Ok((
        wrap_pyfunction!(new_id, py)?.into_any(),
        py.import("clock")?.getattr("NOW")?,
    ))
}

fn prefix<'py>(id: &Obj<'py>) -> PyResult<Obj<'py>> {
    id.get_item(PySlice::new(id.py(), 0, 8, 1))
}

#[pyfunction]
fn chat_library_input(request: Value, model: Value, skill: bool) -> Task {
    Task::new(move |io| async move {
        let module = if skill { "skills" } else { "roles" };
        read_form(&io, module, &request, model).await
    })
}

pub(crate) async fn read_form(
    io: &Io,
    module: &str,
    request: &Value,
    model: Value,
) -> PyResult<Value> {
    let body = io
        .wait(|py| {
            let app = py.import(module)?;
            app.getattr("forms")?
                .call_method1("read_body", (request, app.getattr("BODY_MAX")?))
        })
        .await?;
    Python::attach(|py| {
        let app = py.import(module)?;
        match model.call_method1(py, "model_validate_json", (body,)) {
            Err(e) if e.is_instance(py, &app.getattr("ValidationError")?) => {
                Err(error(&app, 422, "INPUT")?)
            }
            other => other,
        }
    })
}

#[pyfunction]
fn chat_library_seed(py: Python<'_>, skill: bool) -> PyResult<()> {
    let conn = db(py)?;
    let app = py.import(if skill { "skills" } else { "roles" })?;
    let key = app.getattr("SEEDED")?;
    let added = write_nested(&conn, || {
        let (id, now) = dates(py)?;
        if skill {
            let catalog = (
                app.getattr("LANGS")?,
                app.getattr("BUILTIN")?,
                app.getattr("Builtin")?,
            );
            library_seed_skills(
                &conn,
                key.extract()?,
                catalog,
                &app.getattr("_BUTTON_BATCHES")?,
                app.getattr("MAX_SKILLS")?.extract()?,
                &id,
                &now,
            )
        } else {
            library_seed_roles(&conn, key.extract()?, app.getattr("BUILTIN")?.cast()?, &now)
        }
    })?;
    if let Some(count) = added {
        let text = if skill {
            "навыки: добавлено умолчаний %d"
        } else {
            "роли: умолчания засеяны, %d"
        };
        app.getattr("log")?.call_method1("info", (text, count))?;
    }
    Ok(())
}

fn chat_library_default<'py>(id: &Obj<'py>, skill: bool) -> PyResult<Obj<'py>> {
    let py = id.py();
    let row = if skill {
        library_default_skill(&db(py)?, id)?
    } else {
        library_default_role(&db(py)?, id)?
    };
    if row.is_none() {
        let app = py.import(if skill { "skills" } else { "roles" })?;
        return Err(error(&app, 404, "GONE")?);
    }
    Ok(row)
}

#[pyfunction]
fn chat_default_role<'py>(
    id: &Obj<'py>,
    lang: &Obj<'py>,
    name: Obj<'py>,
    text: Obj<'py>,
) -> PyResult<Obj<'py>> {
    let py = id.py();
    let app = py.import("roles")?;
    let conn = db(py)?;
    let now = py.import("clock")?.getattr("NOW")?;
    let (current, log) = if id.is_none() {
        let created = write_nested(&conn, || {
            let max = app.getattr("MAX_ROLES")?.extract()?;
            match library_insert_role(&conn, id, lang, (name, text), max, id, &now)? {
                Some(key) => Ok(key),
                None => Err(error(&app, 422, "FULL")?),
            }
        })?;
        (created, "умолчание роли %d создано")
    } else {
        let row = chat_library_default(id, false)?;
        library_edit_role(&conn, &row, name, text, &now.call0()?, id, true)?;
        (id.clone(), "умолчание роли %d изменено")
    };
    app.getattr("log")?.call_method1("info", (log, &current))?;
    let rows = PyList::new(py, [chat_library_default(&current, false)?])?;
    role_rows(&rows, true)?.get_item(0)
}

#[pyfunction]
fn chat_default_skill<'py>(id: &Obj<'py>, body: &Obj<'py>) -> PyResult<Obj<'py>> {
    let py = id.py();
    let app = py.import("skills")?;
    let conn = db(py)?;
    let (current, log) = if id.is_none() {
        let created = write_nested(&conn, || {
            let max = app.getattr("MAX_SKILLS")?.extract()?;
            match library_insert_skill(&conn, id, body, max, id, id)? {
                Some(key) => Ok(key),
                None => Err(error(&app, 422, "FULL")?),
            }
        })?;
        (created, "умолчание навыка %d создано")
    } else {
        chat_library_default(id, true)?;
        let none = py.None().into_bound(py);
        library_edit_skill(&conn, body, id, &none, &none)?;
        (id.clone(), "умолчание навыка %d изменено")
    };
    app.getattr("log")?.call_method1("info", (log, &current))?;
    let rows = PyList::new(py, [chat_library_default(&current, true)?])?;
    skill_rows(&rows, true, true)?.get_item(0)
}

#[pyfunction]
fn chat_default_delete(id: &Obj<'_>, skill: bool) -> PyResult<()> {
    let py = id.py();
    let (app, count, text) = if skill {
        (
            py.import("skills")?,
            library_remove_skill_default(&db(py)?, id)?,
            "умолчание навыка %d удалено",
        )
    } else {
        (
            py.import("roles")?,
            library_remove_role_default(&db(py)?, id)?,
            "умолчание роли %d удалено",
        )
    };
    if count == 0 {
        return Err(error(&app, 404, "GONE")?);
    }
    app.getattr("log")?.call_method1("info", (text, id))?;
    Ok(())
}

#[pyfunction]
pub(crate) fn chat_role_list<'py>(
    user: &Obj<'py>,
    lang: &str,
    refill: bool,
) -> PyResult<List<'py>> {
    let py = user.py();
    let conn = db(py)?;
    let app = py.import("roles")?;
    let added = write_nested(&conn, || {
        let (new, now) = dates(py)?;
        let max = app.getattr("MAX_ROLES")?.extract()?;
        library_install_roles(&conn, user, lang, refill, max, &new, &now)
    })?;
    if let Some(count) = added {
        let text = if refill {
            "роли учётки %d: добавлено умолчаний %d"
        } else {
            "роли учётки %d: засеяно %d"
        };
        app.getattr("log")?
            .call_method1("info", (text, user, count))?;
    }
    library_account_roles(&conn, user)
}

#[pyfunction]
pub(crate) fn chat_role_save<'py>(
    user: &Obj<'py>,
    id: &Obj<'py>,
    name: Obj<'py>,
    text: Obj<'py>,
) -> PyResult<Obj<'py>> {
    let py = user.py();
    let conn = db(py)?;
    let app = py.import("roles")?;
    let (new, now) = dates(py)?;
    if id.is_none() {
        let max = app.getattr("MAX_ROLES")?.extract()?;
        let Some(key) = library_insert_role(&conn, user, id, (name, text), max, &new, &now)? else {
            return Err(error(&app, 422, "FULL")?);
        };
        app.getattr("log")?
            .call_method1("info", ("роль %s создана", prefix(&key)?))?;
        return Ok(
            library_account_role(&conn, user, &key)?.unwrap_or_else(|| py.None().into_bound(py))
        );
    }
    let Some(role) = dialog_update_role(&conn, user, id, name, text, &now)? else {
        return Err(error(&app, 404, "GONE")?);
    };
    app.getattr("log")?
        .call_method1("info", ("роль %s изменена", prefix(id)?))?;
    Ok(role)
}

#[pyfunction]
pub(crate) fn chat_install_skills<'py>(
    user: &Obj<'py>,
    lang: &Obj<'py>,
    refill: bool,
) -> PyResult<()> {
    let py = user.py();
    let app = py.import("skills")?;
    let conn = db(py)?;
    let actions = app.getattr("code_actions")?;
    let legacy = (
        actions.getattr("for_account")?,
        actions.getattr("DEFAULTS")?,
        app.getattr("_BUTTON_BATCHES")?,
    );
    let max = app.getattr("MAX_SKILLS")?.extract()?;
    let result = write_nested(&conn, || {
        library_install_skills(&conn, user, lang, refill, legacy, max, dates(py)?)
    })?;
    if let Some((count, moved)) = result {
        let log = app.getattr("log")?;
        if let Some(moved) = moved {
            log.call_method1(
                "info",
                (
                    "навыки учётки %d: засеяно %d, из них быстрых действий %d",
                    user,
                    count,
                    moved,
                ),
            )?;
        } else {
            log.call_method1(
                "info",
                ("навыки учётки %d: добавлено умолчаний %d", user, count),
            )?;
        }
    }
    Ok(())
}

#[pyfunction]
fn chat_skill_get<'py>(user: &Obj<'py>, id: &Obj<'py>) -> PyResult<Obj<'py>> {
    let py = user.py();
    match library_account_skill(&db(py)?, user, id)? {
        Some(skill) => Ok(skill),
        None => Err(error(py.import("skills")?.as_any(), 404, "GONE")?),
    }
}

#[pyfunction]
pub(crate) fn chat_skill_save<'py>(
    user: &Obj<'py>,
    id: &Obj<'py>,
    body: &Obj<'py>,
    lang: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    let py = user.py();
    let app = py.import("skills")?;
    let conn = db(py)?;
    let (new, now) = dates(py)?;
    if id.is_none() {
        let key = write_in(&conn, true, || {
            chat_install_skills(user, lang, false)?;
            let max = app.getattr("MAX_SKILLS")?.extract()?;
            match library_insert_skill(&conn, user, body, max, &new, &now)? {
                Some(key) => Ok(key),
                None => Err(error(&app, 422, "FULL")?),
            }
        })?;
        app.getattr("log")?
            .call_method1("info", ("навык %s создан", prefix(&key)?))?;
        return chat_skill_get(user, &key);
    }
    let Some(skill) = dialog_update_skill(&conn, user, id, body, &now)? else {
        return Err(error(&app, 404, "GONE")?);
    };
    app.getattr("log")?
        .call_method1("info", ("навык %s изменён", prefix(id)?))?;
    Ok(skill)
}

#[pyfunction]
pub(crate) fn chat_skill_order<'py>(
    user: &Obj<'py>,
    ids: &List<'py>,
    lang: &Obj<'py>,
) -> PyResult<List<'py>> {
    let py = user.py();
    let conn = db(py)?;
    let app = py.import("skills")?;
    chat_install_skills(user, lang, false)?;
    write_nested(&conn, || {
        if !library_apply_order(&conn, user, ids)? {
            return Err(error(&app, 409, "ORDER")?);
        }
        Ok(())
    })?;
    app.getattr("log")?.call_method1(
        "info",
        ("навыки учётки %d: порядок изменён, %d", user, ids.len()),
    )?;
    library_account_skills(
        &conn,
        user,
        &py.None().into_bound(py),
        app.getattr("SCOPES")?.cast()?,
    )
}

#[pyfunction]
pub(crate) fn chat_library_delete<'py>(
    user: &Obj<'py>,
    id: &Obj<'py>,
    skill: bool,
) -> PyResult<()> {
    let py = user.py();
    let (app, count, text) = if skill {
        (
            py.import("skills")?,
            library_remove_skill(&db(py)?, id, user)?,
            "навык %s удалён",
        )
    } else {
        (
            py.import("roles")?,
            library_remove_role(&db(py)?, id, user)?,
            "роль %s удалена",
        )
    };
    if count == 0 {
        return Err(error(&app, 404, "GONE")?);
    }
    app.getattr("log")?
        .call_method1("info", (text, prefix(id)?))?;
    Ok(())
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(chat_library_input, m)?)?;
    m.add_function(wrap_pyfunction!(chat_library_seed, m)?)?;
    m.add_function(wrap_pyfunction!(chat_default_role, m)?)?;
    m.add_function(wrap_pyfunction!(chat_default_skill, m)?)?;
    m.add_function(wrap_pyfunction!(chat_default_delete, m)?)?;
    m.add_function(wrap_pyfunction!(chat_role_list, m)?)?;
    m.add_function(wrap_pyfunction!(chat_role_save, m)?)?;
    m.add_function(wrap_pyfunction!(chat_install_skills, m)?)?;
    m.add_function(wrap_pyfunction!(chat_skill_get, m)?)?;
    m.add_function(wrap_pyfunction!(chat_skill_save, m)?)?;
    m.add_function(wrap_pyfunction!(chat_skill_order, m)?)?;
    m.add_function(wrap_pyfunction!(chat_library_delete, m)?)?;
    Ok(())
}
