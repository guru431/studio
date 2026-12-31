//! Подготовка справочных запросов, проверка роли для МТС и выдача выбранного файла каталога.
use crate::catalogue_routes::{catalogue_response, catalogue_unpacked};
use crate::catalogues::book_content;
use crate::directory_replies::{catalogue_redirect, gutenberg_file};
use crate::directory_requests::{reference_action, reference_books, reference_library};
use crate::directory_search::{catalogue_book_selection, reference_phone_requests};
use crate::services::statement_rows;
use crate::sqlite::Obj;
use crate::web_responses::{catalogue_download_link, catalogue_targets};
use pyo3::IntoPyObjectExt;
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyBytes, PyDict, PyList};

type Checks<'py> = (Obj<'py>, Obj<'py>, Obj<'py>);
type Download<'py> = (Obj<'py>, Option<(String, Option<String>)>);

#[path = "directory_run.rs"]
mod run;

// Учётные данные каталога необходимы только для запроса метаданных.
// При переходе к файлу отправляем новый запрос без cookie и тела.
enum BookStep {
    Metadata(String, Py<PyDict>),
    Lookup,
    Direct,
    Done,
}

#[pyclass(module = "studio_native._core")]
struct CatalogueDownload {
    #[pyo3(get)]
    source: String,
    key: String,
    format: String,
    next: BookStep,
}

#[pymethods]
impl CatalogueDownload {
    #[new]
    fn new<'py>(
        uid: &Obj<'py>,
        code: &Obj<'py>,
        number: i64,
        recall: &Obj<'py>,
        formats: &Obj<'py>,
        origin: &Obj<'py>,
        account: &Obj<'py>,
    ) -> PyResult<Self> {
        let rows = recall.call1((uid, code))?;
        let (source, key, format, lookup) =
            catalogue_book_selection(uid, rows.cast()?, number, formats, origin, account)?;
        let next = match lookup {
            Some((path, options)) => BookStep::Metadata(path, options.unbind()),
            None => BookStep::Direct,
        };
        Ok(Self {
            source,
            key,
            format,
            next,
        })
    }

    fn step<'py>(
        &mut self,
        response: &Obj<'py>,
        route: &Obj<'py>,
        limit: usize,
    ) -> PyResult<Option<(Obj<'py>, Bound<'py, PyDict>)>> {
        let py = response.py();
        let target = match std::mem::replace(&mut self.next, BookStep::Done) {
            BookStep::Metadata(path, options) => {
                self.next = BookStep::Lookup;
                return Ok(Some((path.into_bound_py_any(py)?, options.into_bound(py))));
            }
            BookStep::Lookup => {
                catalogue_download_link(&self.source, &self.key, &self.format, response, route)?
            }
            BookStep::Direct => self.key.as_str().into_bound_py_any(py)?,
            BookStep::Done => return Ok(None),
        };
        Ok(Some((target, obj!(py, "limit"=>limit, "download"=>true))))
    }

    fn checked<'py>(
        &self,
        raw: &Bound<'py, PyBytes>,
        unpack: &Obj<'py>,
    ) -> PyResult<(String, Obj<'py>)> {
        catalogue_checked_file(&self.format, raw, unpack)
    }
}

// Подготовка вызова без сетевого ввода-вывода. Удалённые запросы остаются у
// штатных клиентов сервера с проверкой адресов, сессии и ограничениями времени.
#[pyfunction]
fn reference_request<'py>(
    action: &str,
    query: &Obj<'py>,
    request: &Obj<'py>,
    top: &str,
) -> PyResult<(&'static str, Obj<'py>, Obj<'py>)> {
    let py = query.py();
    let app = py.import("reference_tools")?;
    let library = app.getattr("library_search")?;
    let categories = library.getattr("allowed_categories")?;
    let checks = (
        categories.clone(),
        app.getattr("relative_period")?,
        app.getattr("error")?,
    );
    let (route, arg) = reference_dispatch(action, query, request, top, checks)?;
    let uid = || request.getattr("state")?.getattr("user")?.getattr("id");
    let pending = match route {
        "mts" => app.call_method1("mts", (&arg, query, request))?,
        "rates" | "calendar" => app.call_method1(route, (query,))?,
        "playlist" => app
            .getattr("web")?
            .call_method1("playlist", (query.getattr("query")?,))?,
        "youtube" => app.getattr("web")?.call_method(
            "youtube",
            (query.getattr("query")?,),
            Some(arg.cast()?),
        )?,
        "catalogue-book" => library.call_method1(
            "download",
            (uid()?, query.getattr("search_id")?, query.getattr("row")?),
        )?,
        "catalogue" => library.call_method1("lookup", (uid()?, query, &arg))?,
        "library" => {
            let torrents = arg.is_truthy()?;
            let kinds = if torrents {
                categories.call0()?
            } else {
                py.None().into_bound(py)
            };
            match reference_library(query, torrents, &kinds)? {
                Some(params) => app.call_method1("fetch", params)?,
                None => app.call_method1("error", ("Укажите название или автора",))?,
            }
        }
        "book" => {
            let limit = app.getattr("documents")?.getattr("DOC_MAX")?;
            app.call_method(
                "fetch",
                (&arg,),
                Some(&obj!(py, "raw"=>true, "limit"=>limit, "missing"=>"Проверьте номер книги")),
            )?
        }
        _ => app.call_method1("error", ("Проверьте запрос",))?,
    };
    Ok((route, arg, pending))
}

#[pyfunction]
fn reference_result<'py>(
    route: &str,
    arg: &Obj<'py>,
    query: &Obj<'py>,
    uid: &Obj<'py>,
    data: &Obj<'py>,
    remember: &Obj<'py>,
    error: &Obj<'py>,
) -> PyResult<Download<'py>> {
    match route {
        "catalogue-book" => {
            let (format, raw): (String, Obj<'_>) = data.extract()?;
            Ok((raw, Some((format!("book.{format}"), None))))
        }
        "library" => {
            let torrents = arg.is_truthy()?;
            let result = reference_books(data, torrents, query.getattr("limit")?.extract()?)?;
            if torrents {
                let id = remember.call1((uid, result.as_any().get_item("results")?))?;
                result.set_item("search_id", id)?;
            }
            Ok((result.into_any(), None))
        }
        "book" => {
            let output = gutenberg_file(data.extract()?, query.getattr("book_format")?.extract()?);
            if output.is_none() {
                error.call1(("Проверьте запрос",))?;
            }
            Ok((data.clone(), output))
        }
        _ => Ok((data.clone(), None)),
    }
}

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
pub(super) fn catalogue_response_route<'py>(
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
    run::register(m)?;
    m.add_class::<CatalogueDownload>()?;
    m.add_function(wrap_pyfunction!(reference_request, m)?)?;
    m.add_function(wrap_pyfunction!(reference_result, m)?)?;
    m.add_function(wrap_pyfunction!(reference_dispatch, m)?)?;
    m.add_function(wrap_pyfunction!(reference_mobile, m)?)?;
    m.add_function(wrap_pyfunction!(reference_statement, m)?)?;
    m.add_function(wrap_pyfunction!(catalogue_search_plan, m)?)?;
    m.add_function(wrap_pyfunction!(catalogue_checked_file, m)?)?;
    m.add_function(wrap_pyfunction!(catalogue_response_route, m)?)?;

    Ok(())
}
