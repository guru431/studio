//! Публичные ссылки на личные папки. Права проверяются на каждом уровне.
use crate::project_assets::project_visible_items;
use crate::share_folders::{project_link_logins, walk_entries};
use crate::sqlite::Obj;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PySet};

#[pyfunction]
fn shared_tree<'py>(
    row: &Obj<'py>,
    files: &Obj<'py>,
    gone: &Obj<'py>,
) -> PyResult<Bound<'py, PyDict>> {
    let uid = row.get_item("user_id")?;
    let pid = row.get_item("project_id")?;
    let root = files.call_method1("_entry", (&pid, row.get_item("item_id")?))?;
    let protected = files.getattr("protected_media")?;
    let readable = files.getattr("_readable")?;
    let visible = |items: &Obj<'py>| {
        project_visible_items(items, &uid, &protected, &readable).map(Bound::into_any)
    };
    let roots = visible(PyList::new(row.py(), [root])?.as_any())?;
    let result = walk_entries(&roots, |id| {
        visible(&files.call_method1("_children", (&pid, id))?)
    })?;
    if row.get_item("media_id")?.is_truthy()? && result.is_empty() {
        return Err(PyErr::from_value(gone.call0()?));
    }
    Ok(result)
}

#[pyfunction]
pub(super) fn shared_audience<'py>(
    body: &Obj<'py>,
    request: &Obj<'py>,
    minimum: usize,
    limit: &Obj<'py>,
    error: &Obj<'py>,
) -> PyResult<Option<Bound<'py, PySet>>> {
    let password = body.getattr("password")?;
    if password.is_truthy()? && password.len()? < minimum {
        let detail = obj!(body.py(),"code"=>"password","message"=>"Пароль ссылки должен содержать не менее 8 символов");
        return Err(PyErr::from_value(error.call1((422, detail))?));
    }
    if !body.getattr("audience")?.eq("selected")? {
        return Ok(None);
    }
    let names = project_link_logins(&body.getattr("logins")?)?;
    limit.call1((request, names.len().max(1)))?;
    Ok(Some(names))
}

#[pyfunction]
pub(super) fn shared_file<'py>(
    request: &Obj<'py>,
    row: &Obj<'py>,
    item: &Obj<'py>,
    session: &Obj<'py>,
    cookie: &Obj<'py>,
    handlers: (Obj<'py>, Obj<'py>, Obj<'py>),
) -> PyResult<Obj<'py>> {
    let (digest, choice, gone) = handlers;
    if !row.get_item("audience")?.eq("public")? {
        let token = request
            .getattr("cookies")?
            .call_method1("get", (cookie, ""))?;
        if session.ne(digest.call1((token,))?)? {
            return Err(PyErr::from_value(gone.call0()?));
        }
    }
    choice.call1((row, item))
}

#[pyfunction]
pub(super) fn shared_password<'py>(
    row: &Obj<'py>,
    body: &Obj<'py>,
    request: &Obj<'py>,
    accounts: &Obj<'py>,
    shares: &Obj<'py>,
    address: &Obj<'py>,
    error: &Obj<'py>,
) -> PyResult<Option<Obj<'py>>> {
    if !row.get_item("password_hash")?.is_truthy()? {
        return Ok(None);
    }
    if !body.getattr("password")?.is_truthy()? {
        accounts.call_method1("refund", ("file_link", address.call1((request,))?))?;
        let detail = obj!(row.py(),"code"=>"password","message"=>"Нужен пароль ссылки");
        let headers = obj!(row.py(),"headers"=>shares.getattr("PUBLIC_HEADERS")?);
        return Err(PyErr::from_value(
            error.call((403, detail), Some(&headers))?,
        ));
    }
    let id = row.get_item("id")?;
    accounts.call_method1(
        "throttle",
        (
            "project-link-password",
            &id,
            shares.getattr("PIN_FAILS")?,
            shares.getattr("LOCK_SEC")?,
        ),
    )?;
    Ok(Some(id))
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(shared_tree, m)?)?;
    m.add_function(wrap_pyfunction!(shared_audience, m)?)?;
    m.add_function(wrap_pyfunction!(shared_file, m)?)?;
    m.add_function(wrap_pyfunction!(shared_password, m)?)?;
    Ok(())
}
