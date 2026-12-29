//! Подготовка справочных запросов, проверка роли для МТС и выдача выбранного файла каталога.
use crate::catalogue_routes::{catalogue_response, catalogue_unpacked};
use crate::catalogues::book_content;
use crate::directory_replies::catalogue_redirect;
use crate::directory_requests::reference_action;
use crate::directory_search::reference_phone_requests;
use crate::services::statement_rows;
use crate::sqlite::Obj;
use crate::web_responses::catalogue_targets;
use pyo3::IntoPyObjectExt;
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyBytes, PyDict, PyList};

type Checks<'py> = (Obj<'py>, Obj<'py>, Obj<'py>);

#[pyfunction]
fn reference_dispatch<'py>(
    action: &str,
    q: &Obj<'py>,
    request: &Obj<'py>,
    top: &str,
    checks: Checks<'py>,
) -> PyResult<(&'static str, Obj<'py>)> {
    let (categories, period, error) = checks;
    let enabled = if action == "torrents" {
        categories.call0()?
    } else {
        q.py().None().into_bound(q.py())
    };
    let (route, arg) = reference_action(action, q, &enabled, top)?;
    match route {
        "denied" => {
            error.call1(("Категория не разрешена для поиска", 403))?;
        }
        "rates" | "calendar" => {
            let uid = request.getattr("state")?.getattr("user")?.getattr("id")?;
            period.call1((route, q, uid))?;
        }
        _ => {}
    }
    Ok((route, arg))
}

#[pyfunction]
fn reference_mobile<'py>(
    action: &str,
    q: &Obj<'py>,
    request: &Obj<'py>,
    base: &str,
    tools: &Obj<'py>,
    admin: &Obj<'py>,
    checks: Checks<'py>,
) -> PyResult<Obj<'py>> {
    let py = q.py();
    let admin_only = tools.getattr("ADMIN")?.contains(action)?;
    if admin_only {
        admin.call1((request,))?;
    }
    let local = tools.call_method1("directory", (action, q.getattr("query")?))?;
    if !local.is_none() {
        return (local, py.None()).into_bound_py_any(py);
    }
    let (numbers, requests, credential) = reference_phone_requests(action, q, base, checks)?;
    (py.None(), (numbers, requests, credential, admin_only)).into_bound_py_any(py)
}

#[pyfunction]
fn reference_statement<'py>(
    data: &Obj<'py>,
    spreadsheet: &Obj<'py>,
    error: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    let rows = statement_rows(data)?;
    if rows.is_empty() {
        error.call1(("В ответе нет операций",))?;
    }
    spreadsheet.call1((rows,))
}

#[pyfunction]
fn catalogue_search_plan<'py>(
    uid: &Obj<'py>,
    q: &Obj<'py>,
    torrent: bool,
    books: &Obj<'py>,
    enabled: &str,
    recall: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    let py = q.py();
    let code = q.getattr("search_id")?;
    let tasks = PyList::empty(py);
    if code.is_truthy()? {
        let rows = recall.call1((uid, &code, torrent))?;
        let known = catalogue_response(
            rows.cast()?,
            &code,
            &PyList::empty(py),
            &py.None().into_bound(py),
        )?;
        return (known, py.None(), tasks).into_bound_py_any(py);
    }
    let (query, sources) = catalogue_targets(q, torrent, books, enabled)?;
    let choice = q.getattr(if torrent { "category" } else { "book_format" })?;
    for source in sources.try_iter()? {
        if torrent {
            tasks.append((source?, &query, &choice))?;
        } else {
            tasks.append((source?, &query, &choice, uid))?;
        }
    }
    (py.None(), sources, tasks).into_bound_py_any(py)
}

#[pyfunction]
fn catalogue_checked_file<'py>(
    fmt: &str,
    raw: &Bound<'py, PyBytes>,
    unpack: &Obj<'py>,
) -> PyResult<(String, Obj<'py>)> {
    let value = if raw.as_bytes().starts_with(b"PK") && !matches!(fmt, "epub" | "docx") {
        let entries = unpack.call1(("book.zip", raw))?;
        catalogue_unpacked(&entries, fmt)?
    } else {
        raw.clone().into_any()
    };
    if !book_content(fmt, value.cast()?) {
        return Err(PyValueError::new_err(()));
    }
    Ok((fmt.to_string(), value))
}

#[pyfunction]
fn catalogue_response_route<'py>(
    url: &Obj<'py>,
    response: &Obj<'py>,
    download: bool,
    redirects: i64,
    limit: usize,
) -> PyResult<Option<(Obj<'py>, Bound<'py, PyDict>)>> {
    if let Some(target) = catalogue_redirect(url, response, download, redirects)? {
        // Другой адрес не наследует cookie и тело первого запроса.
        let options = obj!(url.py(),"download"=>true,"limit"=>limit,"redirects"=>redirects-1);
        return Ok(Some((target, options)));
    }
    response.call_method0("raise_for_status")?;
    Ok(None)
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(reference_dispatch, m)?)?;
    m.add_function(wrap_pyfunction!(reference_mobile, m)?)?;
    m.add_function(wrap_pyfunction!(reference_statement, m)?)?;
    m.add_function(wrap_pyfunction!(catalogue_search_plan, m)?)?;
    m.add_function(wrap_pyfunction!(catalogue_checked_file, m)?)?;
    m.add_function(wrap_pyfunction!(catalogue_response_route, m)?)?;

    Ok(())
}
