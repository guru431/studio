//! Выбор справочника, формы GET и POST, календарь и сборка операций МТС.
//! Разрешённые адреса, проверка роли, авторизация и сеть остаются у сервера.
use crate::catalogues::catalogue_query;
use crate::directory_data::archive_torrents;
use crate::lookup_requests::{gutenberg_download, rates_params, reference_limit};
use crate::services::{archive_results, book_results, masked_fields};
use pyo3::exceptions::{PyIndexError, PyKeyError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyString};
type Value<'py> = Bound<'py, PyAny>;
type Dict<'py> = Bound<'py, PyDict>;
type Series<'py> = Vec<(Value<'py>, Option<Dict<'py>>)>;

#[pyfunction]
pub(super) fn reference_http<'py>(
    host: &str,
    mts: bool,
    params: &Value<'py>,
    body: &Value<'py>,
    headers: &Value<'py>,
) -> PyResult<(&'static str, &'static str, Dict<'py>)> {
    let py = params.py();
    let options = obj!(py,"params"=>params,"json"=>body,"timeout"=>25);
    let service = if mts {
        let fields = obj!(py,"Accept"=>"application/json","Content-Type"=>"application/json");
        if headers.is_truthy()? {
            fields.call_method1("update", (headers,))?;
        }
        options.set_item("headers", fields)?;
        "mts"
    } else {
        match host {
            "xmlcalendar.ru" | "isdayoff.ru" => "calendar",
            "www.cbr.ru" => "rates",
            "archive.org" => "archive",
            "gutendex.com" | "www.gutenberg.org" => "gutenberg",
            _ => return Err(PyKeyError::new_err(host.to_owned())),
        }
    };
    Ok((
        service,
        if body.is_none() { "GET" } else { "POST" },
        options,
    ))
}

#[pyfunction]
pub(super) fn reference_refusal(status: i32, missing: Option<&str>) -> Option<(String, u16)> {
    if status == 404 {
        if let Some(reason) = missing.filter(|s| !s.is_empty()) {
            return Some((reason.to_owned(), 422));
        }
    }
    (!(200..300).contains(&status)).then(|| (format!("Сервис вернул HTTP {status}"), 502))
}

#[pyfunction]
pub(super) fn reference_period(start: &Value<'_>, end: &Value<'_>) -> PyResult<bool> {
    Ok(start.is_truthy()?
        && end.is_truthy()?
        && (0..=365).contains(&end.sub(start)?.getattr("days")?.extract::<i64>()?))
}

#[pyfunction]
pub(super) fn calendar_requests<'py>(
    start: &Value<'py>,
    end: &Value<'py>,
) -> PyResult<(Vec<String>, Option<Dict<'py>>)> {
    if !reference_period(start, end)? {
        return Err(PyValueError::new_err("period"));
    }
    let year = start.getattr("year")?.extract::<u16>()?;
    let last = end.getattr("year")?.extract::<u16>()?;
    let month = start.getattr("month")?;
    let params = if year == last && month.eq(end.getattr("month")?)? {
        Some(obj!(start.py(),"year"=>year,"month"=>month,"pre"=>1))
    } else {
        None
    };
    let urls = (year..=last)
        .map(|y| format!("https://xmlcalendar.ru/data/ru/{y}/calendar.json"))
        .collect();
    Ok((urls, params))
}

#[pyfunction]
pub(crate) fn rates_requests<'py>(
    start: &Value<'py>,
    end: &Value<'py>,
    snapshot: &Dict<'py>,
) -> PyResult<Series<'py>> {
    snapshot
        .iter()
        .map(|(code, identifier)| Ok((code, rates_params(start, end, &identifier)?)))
        .collect()
}

#[pyfunction]
pub(super) fn reference_library<'py>(
    q: &Value<'py>,
    torrents: bool,
    categories: &Value<'py>,
) -> PyResult<Option<(&'static str, Value<'py>)>> {
    let words = catalogue_query(q.getattr("query")?.extract()?);
    if words.is_empty() {
        return Ok(None);
    }
    Ok(Some(if torrents {
        let params = archive_torrents(
            &words,
            q.getattr("category")?.extract()?,
            categories.extract()?,
            q.getattr("limit")?.extract()?,
        )?;
        (
            "https://archive.org/advancedsearch.php",
            params.into_pyobject(q.py())?.into_any(),
        )
    } else {
        (
            "https://gutendex.com/books/",
            obj!(q.py(),"search"=>words,"copyright"=>"false").into_any(),
        )
    }))
}

#[pyfunction]
pub(super) fn reference_books<'py>(
    found: &Value<'py>,
    torrents: bool,
    limit: usize,
) -> PyResult<Dict<'py>> {
    let rows = if torrents {
        archive_results(&found.get_item("response")?.get_item("docs")?)?
    } else {
        book_results(&found.get_item("results")?, limit)?
    };
    Ok(obj!(found.py(),"results"=>rows))
}

#[pyfunction]
pub(super) fn reference_action<'py>(
    action: &str,
    q: &Value<'py>,
    categories: &Value<'py>,
    top: &str,
) -> PyResult<(&'static str, Value<'py>)> {
    let py = q.py();
    let none = py.None().into_bound(py);
    if let Some(s) = action.strip_prefix("mts-") {
        return Ok(("mts", PyString::new(py, s).into_any()));
    }
    Ok(match action {
        "rates" => ("rates", none),
        "calendar" => ("calendar", none),
        "catalogue-book" => ("catalogue-book", none),
        "video-info" if q.getattr("playlist")?.is_truthy()? => ("playlist", none),
        "youtube" | "video-info" => (
            "youtube",
            obj!(py,"timed"=>action=="youtube","info_only"=>action=="video-info",
            "language"=>q.getattr("language")?,"fallback"=>q.getattr("fallback")?)
            .into_any(),
        ),
        "books" | "torrents" => {
            let torrents = action == "torrents";
            if torrents {
                let Some(limit) = reference_limit(
                    q.getattr("category")?.extract()?,
                    categories,
                    q.getattr("limit")?.extract()?,
                    top,
                )?
                else {
                    return Ok(("denied", none));
                };
                q.setattr("limit", limit)?;
            }
            let catalogue =
                q.getattr("catalogues")?.is_truthy()? || q.getattr("search_id")?.is_truthy()?;
            (
                if catalogue { "catalogue" } else { "library" },
                torrents.into_pyobject(py)?.to_owned().into_any(),
            )
        }
        "book" => match gutenberg_download(q.getattr("number")?.extract()?) {
            Some(url) => ("book", PyString::new(py, &url).into_any()),
            None => ("invalid", none),
        },
        _ => ("invalid", none),
    })
}

#[pyclass(module = "studio_native._core")]
pub(super) struct MtsBatch {
    numbers: Option<Vec<String>>,
    admin_only: bool,
    #[pyo3(get)]
    pub(super) excel: bool,
    values: Vec<Py<PyAny>>,
}

#[pymethods]
impl MtsBatch {
    #[new]
    pub(super) fn new(action: &str, numbers: Vec<String>, admin_only: bool, excel: bool) -> Self {
        Self {
            numbers: (action == "bulk").then_some(numbers),
            admin_only,
            excel: excel
                && matches!(
                    action,
                    "statement" | "statement-account" | "extended" | "extended-account"
                ),
            values: Vec::new(),
        }
    }
    pub(super) fn append(&mut self, value: &Value<'_>) -> PyResult<()> {
        let item = if self.admin_only {
            value.clone()
        } else {
            masked_fields(value)?
        };
        self.values.push(item.unbind());
        Ok(())
    }
    pub(super) fn result<'py>(&self, py: Python<'py>) -> PyResult<Value<'py>> {
        if let Some(numbers) = &self.numbers {
            let out = PyDict::new(py);
            for (key, value) in numbers.iter().zip(&self.values) {
                out.set_item(key, value.bind(py))?;
            }
            return Ok(out.into_any());
        }
        self.values
            .first()
            .map(|v| v.bind(py).clone())
            .ok_or_else(|| PyIndexError::new_err("list index out of range"))
    }
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(reference_http, m)?)?;
    m.add_function(wrap_pyfunction!(reference_refusal, m)?)?;
    m.add_function(wrap_pyfunction!(reference_period, m)?)?;
    m.add_function(wrap_pyfunction!(calendar_requests, m)?)?;
    m.add_function(wrap_pyfunction!(rates_requests, m)?)?;
    m.add_function(wrap_pyfunction!(reference_library, m)?)?;
    m.add_function(wrap_pyfunction!(reference_books, m)?)?;
    m.add_function(wrap_pyfunction!(reference_action, m)?)?;
    m.add_class::<MtsBatch>()?;
    Ok(())
}
