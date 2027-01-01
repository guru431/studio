//! Периоды и ответы справочных служб. Права и повторная проверка сессии остаются в обработчике.
use crate::calendar::{calendar_days, day_codes, relative_dates};
use crate::catalogue_routes::catalogue_headers;
use crate::directory_data::{mts_code, rate_snapshot};
use crate::directory_requests::rates_requests;
use crate::lookup_requests::mts_directory;
use crate::server_fields::{lookup_route, service_proxy};
use crate::text::trim;
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PyString};

type Value<'py> = Bound<'py, PyAny>;
type Dict<'py> = Bound<'py, PyDict>;
type Rates<'py> = (Option<&'static str>, Dict<'py>, Option<Bound<'py, PyList>>);

#[pyfunction]
pub(super) fn reference_timespan(action: &str, q: &Value<'_>, today: &Value<'_>) -> PyResult<()> {
    let when = q.getattr("when")?;
    if !when.is_truthy()? {
        return Ok(());
    }
    if q.getattr("start")?.is_truthy()? || q.getattr("end")?.is_truthy()? {
        return Err(PyValueError::new_err(
            "Выберите либо даты, либо период словами",
        ));
    }
    let (start, end) = relative_dates(action, when.cast::<PyString>()?, &today.call0()?)?;
    q.setattr("start", start)?;
    q.setattr("end", end)
}

#[pyfunction]
pub(super) fn reference_calendar<'py>(
    year: u32,
    calendars: &Bound<'py, PyList>,
    error: &Value<'py>,
) -> PyResult<Dict<'py>> {
    match calendar_days(year, calendars) {
        Err(err) if err.is_instance_of::<PyValueError>(calendars.py()) => {
            let args = err.value(calendars.py()).getattr("args")?;
            if args.eq(("calendar_year",))? {
                error.call1(("Календарь на этот год недоступен",))?;
            } else if args.eq(("calendar_day",))? {
                error.call1(("Неизвестный формат дня в календаре", 502))?;
            }
            Err(err)
        }
        other => other,
    }
}

#[pyfunction]
pub(super) fn reference_day_codes<'py>(
    raw: &Value<'py>,
    fallback: &Value<'py>,
    error: &Value<'py>,
) -> PyResult<Dict<'py>> {
    let codes = raw
        .call_method1("decode", ("ascii",))?
        .call_method0("strip")?;
    let year = fallback.get_item("year")?.extract()?;
    let month = fallback.get_item("month")?.extract()?;
    match day_codes(raw.py(), year, month, codes.extract()?) {
        Err(err) if err.is_instance_of::<PyValueError>(raw.py()) => {
            error.call1(("Неизвестный формат календаря", 502))?;
            Err(err)
        }
        other => other,
    }
}

#[pyfunction]
pub(super) fn reference_rates<'py>(root: &Value<'py>, q: &Value<'py>) -> PyResult<Rates<'py>> {
    let end = q.getattr("end")?;
    let period = end.is_truthy()?;
    let (problem, snapshot) = rate_snapshot(root, q.getattr("query")?.cast::<PyString>()?, period)?;
    if problem.is_some() || !period {
        return Ok((problem, snapshot, None));
    }
    let pending = PyList::new(
        root.py(),
        rates_requests(&q.getattr("start")?, &end, &snapshot)?,
    )?;
    let series = PyDict::new(root.py());
    Ok((None, obj!(root.py(),"series"=>series), Some(pending)))
}

#[pyfunction]
pub(super) fn mts_local<'py>(
    action: &str,
    query: &Bound<'py, PyString>,
    codes: &Value<'py>,
) -> PyResult<Option<Dict<'py>>> {
    if action == "codes" && !trim(query.to_str()?).is_empty() {
        return mts_code(
            query.to_str()?,
            codes.getattr("ERROR_CODES")?.cast()?,
            codes.getattr("HTTP_STATUS")?.cast()?,
        )
        .map(Some);
    }
    if let Some(result) = mts_directory(action, query, codes)? {
        return Ok(Some(obj!(query.py(),"result"=>result)));
    }
    Ok(None)
}

#[pyfunction]
pub(super) fn gutenberg_file(data: &[u8], format: &str) -> Option<(String, Option<String>)> {
    if !data.starts_with(b"PK") {
        return None;
    }
    Some((
        format!("book.{format}"),
        (format != "epub").then(|| format!(".{format}")),
    ))
}

#[pyfunction]
pub(super) fn reference_proxy<'py>(
    value: &Value<'py>,
    allowed: &Value<'py>,
) -> PyResult<Value<'py>> {
    let parts = value
        .py()
        .import("urllib.parse")?
        .call_method1("urlsplit", (value,))?;
    if !service_proxy(&parts)? || !allowed.call1((value,))?.is_truthy()? {
        return Err(PyValueError::new_err("unavailable service proxy"));
    }
    Ok(value.clone())
}

#[pyfunction]
pub(super) fn reference_route(
    service: &str,
    env: &Value<'_>,
    options: &Dict<'_>,
    prepared: bool,
) -> PyResult<(bool, bool)> {
    let key = format!("STUDIO_ROUTE_{}", service.to_uppercase());
    let mode = env.call_method1("get", (key, "direct"))?;
    let result = lookup_route(mode.extract()?)?;
    if !prepared {
        options.set_item("follow_redirects", false)?;
    }
    Ok(result)
}

#[pyfunction]
pub(super) fn catalogue_channel<'py>(
    source: &str,
    route: &str,
    cookie: &Value<'py>,
    download: bool,
    api_key: &Value<'py>,
    form: &Value<'py>,
    params: &Value<'py>,
) -> PyResult<(&'static str, Dict<'py>)> {
    let headers = catalogue_headers(source, route, cookie, download, api_key)?;
    let method = if form.is_truthy()? { "POST" } else { "GET" };
    Ok((
        method,
        obj!(form.py(),"headers"=>headers,"data"=>form,"params"=>params,"timeout"=>20),
    ))
}

#[pyfunction]
pub(super) fn catalogue_redirect<'py>(
    url: &Value<'py>,
    response: &Value<'py>,
    download: bool,
    redirects: i64,
) -> PyResult<Option<Value<'py>>> {
    if !download || !response.getattr("is_redirect")?.is_truthy()? || redirects <= 0 {
        return Ok(None);
    }
    let location = response
        .getattr("headers")?
        .call_method1("get", ("location",))?;
    if !location.is_truthy()? {
        return Ok(None);
    }
    url.py()
        .import("urllib.parse")?
        .call_method1("urljoin", (url, location))
        .map(Some)
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(reference_timespan, m)?)?;
    m.add_function(wrap_pyfunction!(reference_calendar, m)?)?;
    m.add_function(wrap_pyfunction!(reference_day_codes, m)?)?;
    m.add_function(wrap_pyfunction!(reference_rates, m)?)?;
    m.add_function(wrap_pyfunction!(mts_local, m)?)?;
    m.add_function(wrap_pyfunction!(gutenberg_file, m)?)?;
    m.add_function(wrap_pyfunction!(reference_proxy, m)?)?;
    m.add_function(wrap_pyfunction!(reference_route, m)?)?;
    m.add_function(wrap_pyfunction!(catalogue_channel, m)?)?;
    m.add_function(wrap_pyfunction!(catalogue_redirect, m)?)?;
    Ok(())
}
