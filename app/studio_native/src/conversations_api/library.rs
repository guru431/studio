//! Запросы к библиотеке учётки и личной памяти.
use super::{Dict, List, db, or_none, uid};
use crate::async_task::{Task, Value};
use crate::chat_library::library_text;
use crate::conversation_services::library::{
    chat_install_skills, chat_library_delete, chat_role_list, chat_role_save, chat_skill_order,
    chat_skill_save, read_form,
};
use crate::conversation_services::memory::{
    chat_memory_add, chat_memory_clear, chat_memory_forget,
};
use crate::library_templates::{
    library_account_role, library_account_skills, library_default_list, library_memory_enabled,
    library_memory_ids, library_memory_items,
};
use crate::sqlite::Obj;
use pyo3::exceptions::{PyTypeError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::PyDict;

#[pyfunction]
#[pyo3(signature=(uid,project_id=None))]
fn chat_memory_list<'py>(uid: &Obj<'py>, project_id: Option<Obj<'py>>) -> PyResult<List<'py>> {
    let py = uid.py();
    let app = py.import("memory")?;
    let invalid = (
        app.getattr("InvalidToken")?,
        py.get_type::<PyTypeError>(),
        py.get_type::<PyValueError>(),
    )
        .into_pyobject(py)?;
    library_memory_items(
        &db(py)?,
        uid,
        &or_none(py, project_id),
        &app.getattr("security")?.getattr("decrypt")?,
        &invalid,
        &app.getattr("UNREADABLE")?,
    )
}

#[pyfunction]
#[pyo3(signature=(uid,project_id=None))]
fn chat_memory_ids<'py>(uid: &Obj<'py>, project_id: Option<Obj<'py>>) -> PyResult<List<'py>> {
    let py = uid.py();
    library_memory_ids(&db(py)?, uid, &or_none(py, project_id))
}

#[pyfunction]
#[pyo3(signature=(uid,project_id=None))]
fn chat_memory_enabled<'py>(uid: &Obj<'py>, project_id: Option<Obj<'py>>) -> PyResult<bool> {
    let py = uid.py();
    library_memory_enabled(&db(py)?, uid, &or_none(py, project_id))
}

#[pyfunction]
#[pyo3(signature=(uid,text,project_id=None))]
fn chat_memory_save_item<'py>(
    uid: &Obj<'py>,
    text: &str,
    project_id: Option<Obj<'py>>,
) -> PyResult<Obj<'py>> {
    chat_memory_add(uid, text, &or_none(uid.py(), project_id))
}

#[pyfunction]
#[pyo3(signature=(uid,item_id,project_id=None))]
fn chat_memory_delete_item<'py>(
    uid: &Obj<'py>,
    item_id: &Obj<'py>,
    project_id: Option<Obj<'py>>,
) -> PyResult<bool> {
    chat_memory_forget(uid, item_id, &or_none(uid.py(), project_id))
}

#[pyfunction]
fn chat_memory_view<'py>(request: &Obj<'py>) -> PyResult<Dict<'py>> {
    let user = uid(request)?;
    Ok(
        obj!(request.py(),"on"=>chat_memory_enabled(&user,None)?,"items"=>chat_memory_list(&user,None)?),
    )
}

fn empty<'py>(app: &Obj<'py>) -> PyResult<Obj<'py>> {
    app.call_method("Response", (), Some(&obj!(app.py(),"status_code"=>204)))
}

#[pyfunction]
fn chat_memory_remove<'py>(request: &Obj<'py>, item: &Obj<'py>) -> PyResult<Obj<'py>> {
    let py = request.py();
    let user = uid(request)?;
    let app = py.import("memory")?;
    if item.is_none() {
        chat_memory_clear(&user)?;
    } else if !chat_memory_delete_item(&user, item, None)? {
        let error = obj!(py,"code"=>"not_found","message"=>"такой записи памяти нет");
        return Err(PyErr::from_value(
            app.call_method1("HTTPException", (404, error))?,
        ));
    }
    empty(&app)
}

#[pyfunction]
fn chat_library_clean<'py>(text: &Obj<'py>) -> PyResult<Obj<'py>> {
    library_text(text, false)
}

#[pyfunction]
fn chat_skill_text<'py>(text: &Obj<'py>) -> PyResult<Obj<'py>> {
    library_text(text, true)
}

#[pyfunction]
#[pyo3(signature=(lang=None))]
fn chat_skill_defaults<'py>(py: Python<'py>, lang: Option<Obj<'py>>) -> PyResult<List<'py>> {
    library_default_list(&db(py)?, or_none(py, lang), true)
}

#[pyfunction]
#[pyo3(signature=(lang=None))]
fn chat_role_defaults<'py>(py: Python<'py>, lang: Option<Obj<'py>>) -> PyResult<List<'py>> {
    library_default_list(&db(py)?, or_none(py, lang), false)
}

#[pyfunction]
fn chat_role_get<'py>(uid: &Obj<'py>, role_id: &Obj<'py>) -> PyResult<Option<Obj<'py>>> {
    library_account_role(&db(uid.py())?, uid, role_id)
}

fn skills<'py>(
    user: &Obj<'py>,
    lang: &Obj<'py>,
    scope: &Obj<'py>,
    refill: bool,
) -> PyResult<List<'py>> {
    let py = user.py();
    chat_install_skills(user, lang, refill)?;
    library_account_skills(
        &db(py)?,
        user,
        scope,
        py.import("skills")?.getattr("SCOPES")?.cast()?,
    )
}

#[pyfunction]
#[pyo3(signature=(uid,lang,scope=None))]
fn chat_skill_list<'py>(
    uid: &Obj<'py>,
    lang: &Obj<'py>,
    scope: Option<Obj<'py>>,
) -> PyResult<List<'py>> {
    skills(uid, lang, &or_none(uid.py(), scope), false)
}

#[pyfunction]
fn chat_skills_add_defaults<'py>(uid: &Obj<'py>, lang: &Obj<'py>) -> PyResult<List<'py>> {
    skills(uid, lang, &uid.py().None().into_bound(uid.py()), true)
}

#[pyfunction]
fn chat_library_list<'py>(
    request: &Obj<'py>,
    lang: &Obj<'py>,
    scope: &Obj<'py>,
    skill: bool,
    refill: bool,
) -> PyResult<Dict<'py>> {
    let user = uid(request)?;
    let items = if skill {
        skills(&user, lang, scope, refill)?
    } else {
        chat_role_list(&user, lang.extract()?, refill)?
    };
    Ok(obj!(request.py(),"items"=>items))
}

#[pyfunction]
fn chat_role_request(request: Value, role: Value) -> Task {
    Task::new(move |io| async move {
        let model = Python::attach(|py| {
            let name = if role.is_none(py) {
                "RoleIn"
            } else {
                "RolePatch"
            };
            py.import("roles")?.getattr(name).map(Bound::unbind)
        })?;
        let body = read_form(&io, "roles", &request, model).await?;
        Python::attach(|py| {
            let user = uid(request.bind(py))?;
            let body = body.bind(py);
            chat_role_save(
                &user,
                role.bind(py),
                body.getattr("name")?,
                body.getattr("text")?,
            )
            .map(Bound::unbind)
        })
    })
}

#[pyfunction]
fn chat_skill_request(request: Value, skill: Value, lang: Value, reorder: bool) -> Task {
    Task::new(move |io| async move {
        let model = Python::attach(|py| {
            let name = if reorder { "OrderIn" } else { "SkillIn" };
            py.import("skills")?.getattr(name).map(Bound::unbind)
        })?;
        let body = read_form(&io, "skills", &request, model).await?;
        Python::attach(|py| {
            let user = uid(request.bind(py))?;
            let body = body.bind(py);
            if reorder {
                let items = chat_skill_order(&user, body.getattr("ids")?.cast()?, lang.bind(py))?;
                return Ok(obj!(py,"items"=>items).into_any().unbind());
            }
            chat_skill_save(&user, skill.bind(py), body, lang.bind(py)).map(Bound::unbind)
        })
    })
}

#[pyfunction]
fn chat_library_remove<'py>(request: &Obj<'py>, id: &Obj<'py>, skill: bool) -> PyResult<Obj<'py>> {
    chat_library_delete(&uid(request)?, id, skill)?;
    empty(
        request
            .py()
            .import(if skill { "skills" } else { "roles" })?
            .as_any(),
    )
}
pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(chat_memory_list, m)?)?;
    m.add_function(wrap_pyfunction!(chat_memory_ids, m)?)?;
    m.add_function(wrap_pyfunction!(chat_memory_enabled, m)?)?;
    m.add_function(wrap_pyfunction!(chat_memory_save_item, m)?)?;
    m.add_function(wrap_pyfunction!(chat_memory_delete_item, m)?)?;
    m.add_function(wrap_pyfunction!(chat_memory_view, m)?)?;
    m.add_function(wrap_pyfunction!(chat_memory_remove, m)?)?;
    m.add_function(wrap_pyfunction!(chat_library_clean, m)?)?;
    m.add_function(wrap_pyfunction!(chat_skill_text, m)?)?;
    m.add_function(wrap_pyfunction!(chat_skill_defaults, m)?)?;
    m.add_function(wrap_pyfunction!(chat_role_defaults, m)?)?;
    m.add_function(wrap_pyfunction!(chat_role_get, m)?)?;
    m.add_function(wrap_pyfunction!(chat_skill_list, m)?)?;
    m.add_function(wrap_pyfunction!(chat_skills_add_defaults, m)?)?;
    m.add_function(wrap_pyfunction!(chat_library_list, m)?)?;
    m.add_function(wrap_pyfunction!(chat_role_request, m)?)?;
    m.add_function(wrap_pyfunction!(chat_skill_request, m)?)?;
    m.add_function(wrap_pyfunction!(chat_library_remove, m)?)?;
    Ok(())
}
