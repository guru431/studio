//! Права на поиск, границы местных дней и выборка страницы FTS.
use crate::device_updates::account_timezone;
use crate::history_listing::history_find;
use crate::knowledge::fts_query;
use crate::sqlite::Obj;
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList};

type Dict<'py> = Bound<'py, PyDict>;
type Display<'py> = (Dict<'py>, Dict<'py>, Obj<'py>, Obj<'py>, Obj<'py>, usize);
type Rules<'py> = (usize, (i32, i32), Obj<'py>, Obj<'py>);
type Access<'py> = (Obj<'py>, Obj<'py>, Obj<'py>);

fn invalid<'py>(error: &Obj<'py>, message: impl IntoPyObject<'py>) -> PyResult<PyErr> {
    let detail = obj!(error.py(),"code"=>"invalid","message"=>message);
    Ok(PyErr::from_value(error.call1((422, detail))?))
}

#[pyfunction]
fn search_interval<'py>(
    since: &Obj<'py>,
    until: &Obj<'py>,
    zone: &Obj<'py>,
    years: (i32, i32),
    words: &Obj<'py>,
    error: &Obj<'py>,
) -> PyResult<(Option<f64>, Option<f64>)> {
    let py = zone.py();
    let module = py.import("datetime")?;
    let datetime = module.getattr("datetime")?;
    let timestamp = |value: &Obj<'py>, next: bool| -> PyResult<Option<f64>> {
        if !value.is_truthy()? {
            return Ok(None);
        }
        let date = match datetime.call_method1("strptime", (value, "%Y-%m-%d")) {
            Err(e) if e.is_instance_of::<PyValueError>(py) => {
                return Err(invalid(error, "неверные данные запроса")?);
            }
            other => other?,
        };
        if !(years.0..=years.1).contains(&date.getattr("year")?.extract::<i32>()?) {
            return Err(invalid(error, words)?);
        }
        let mut day = date.call_method("replace", (), Some(&obj!(py,"tzinfo"=>zone)))?;
        // Следующая полночь в поясе учётки может отстоять на 23 или 25 часов.
        if next {
            day = day.add(module.call_method1("timedelta", (1,))?)?;
        }
        day.call_method0("timestamp")?.extract().map(Some)
    };
    Ok((timestamp(since, false)?, timestamp(until, true)?))
}

#[pyfunction]
pub(super) fn search_request<'py>(
    db: &Obj<'py>,
    request: &Obj<'py>,
    body: &Obj<'py>,
    rules: Rules<'py>,
    access: Access<'py>,
    clauses: (String, String, String),
    display: Display<'py>,
) -> PyResult<Option<Dict<'py>>> {
    let py = db.py();
    let (limit, years, words, empty) = rules;
    let (project, hidden, error) = access;
    let state = request.getattr("state")?;
    let uid = state.getattr("user")?.getattr("id")?;
    let text = py
        .import("unicodedata")?
        .call_method1("normalize", ("NFC", body.getattr("q")?))?;
    let query = fts_query(text.extract()?, limit, false);
    let pid = body.getattr("project_id")?;
    let since = body.getattr("since")?;
    let until = body.getattr("until")?;
    let dates = since.is_truthy()? || until.is_truthy()?;
    let can_edit = if !pid.is_none() {
        let record = project.call1((&uid, pid))?;
        if query.is_empty() {
            return Ok(None);
        }
        record.get_item("role")?.ne("viewer")?
    } else {
        if query.is_empty()
            && !body.getattr("section")?.is_truthy()?
            && !body.getattr("model")?.is_truthy()?
            && !dates
        {
            return Err(PyErr::from_value(error.call1((400, empty))?));
        }
        false
    };
    let blocked = hidden
        .call1((state.getattr("digest")?,))?
        .try_iter()?
        .collect::<PyResult<Vec<_>>>()?;
    let blocked = PyList::new(py, blocked)?;
    blocked.sort()?;
    if since.is_truthy()? && until.is_truthy()? && since.gt(&until)? {
        return Err(invalid(
            &error,
            "Конечная дата должна быть не раньше начальной.",
        )?);
    }
    let interval = if dates {
        let zone = py
            .import("zoneinfo")?
            .call_method1("ZoneInfo", (account_timezone(db, &uid)?,))?;
        search_interval(&since, &until, &zone, years, &words, &error)?
    } else {
        (None, None)
    };
    history_find(
        db,
        uid.extract()?,
        body,
        &query.into_pyobject(py)?.into_any(),
        (can_edit, blocked.into_any(), interval),
        clauses,
        display,
    )
    .map(Some)
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(search_interval, m)?)?;
    m.add_function(wrap_pyfunction!(search_request, m)?)?;
    Ok(())
}
