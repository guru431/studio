//! Панель заданий, групповые сведения озвучки и активные карточки участников.
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PyTuple};
type Value<'py> = Bound<'py, PyAny>;
type Dict<'py> = Bound<'py, PyDict>;
type List<'py> = Bound<'py, PyList>;
type Tuple<'py> = Bound<'py, PyTuple>;
use crate::agent_json::default_json;
use crate::history_queries::job_queries;
use crate::job_activity::{activity_speech, activity_title};
use crate::photo::photo_text_jobs;

type Query<'py> = (String, Tuple<'py>);

#[pyfunction]
pub(super) fn job_selection<'py>(
    table: &str,
    columns: &str,
    uid: &Value<'py>,
    running: &Value<'py>,
    terminal: &Value<'py>,
    hidden: (String, Tuple<'py>),
    page: (Value<'py>, Value<'py>),
) -> PyResult<(Query<'py>, Query<'py>)> {
    let (active, done) = job_queries(table, columns, running.len()?, terminal.len()?, &hidden.0);
    let mut first = vec![uid.clone()];
    first.extend(running.try_iter()?.collect::<PyResult<Vec<_>>>()?);
    first.extend(hidden.1.iter());
    let mut last = vec![uid.clone()];
    last.extend(terminal.try_iter()?.collect::<PyResult<Vec<_>>>()?);
    last.push(page.0);
    last.extend(hidden.1.iter());
    last.push(page.1);
    Ok((
        (active, PyTuple::new(uid.py(), first)?),
        (done, PyTuple::new(uid.py(), last)?),
    ))
}

#[pyfunction]
pub(super) fn job_scans<'py>(
    hidden: (String, Tuple<'py>),
    uid: &Value<'py>,
    served: &str,
) -> PyResult<Query<'py>> {
    let (mut sql, args) = hidden;
    if !sql.is_empty() {
        sql.push_str(" UNION ");
    }
    sql.push_str(&format!(
        "SELECT id FROM scans WHERE user_id = ? AND {served}"
    ));
    let mut values = args.iter().collect::<Vec<_>>();
    values.push(uid.clone());
    Ok((sql, PyTuple::new(uid.py(), values)?))
}

#[pyfunction]
#[allow(clippy::too_many_arguments)]
pub(super) fn job_descriptions<'py>(
    uid: i64,
    jobs: &Value<'py>,
    kinds: &Value<'py>,
    after: f64,
    titles: &Value<'py>,
    states: &Value<'py>,
    cancel: &Value<'py>,
    card: &Value<'py>,
) -> PyResult<Vec<Dict<'py>>> {
    let mine = PyList::empty(jobs.py());
    for j in jobs.try_iter()? {
        let j = j?;
        if j.getattr("user_id")?.eq(uid)? && kinds.contains(j.getattr("kind")?)? {
            mine.append(j)?;
        }
    }
    let items = photo_text_jobs(&mine, after, titles, states, cancel)?;
    for item in &items {
        if item.as_any().get_item("finished")?.is_none() {
            card.call1((item, "photo", item.as_any().get_item("id")?))?;
        }
    }
    Ok(items)
}

#[pyfunction]
pub(super) fn job_cards<'py>(
    uid: i64,
    hidden: &Value<'py>,
    cards: &Dict<'py>,
    links: &Dict<'py>,
    role: &Value<'py>,
) -> PyResult<List<'py>> {
    let result = PyList::empty(cards.py());
    if !hidden.contains("code")? {
        for (key, card) in cards {
            let aid = key.get_item(0)?;
            let pid = key.get_item(1)?;
            if let Some(link) = links.get_item(&aid)? {
                if link.is_truthy()?
                    && (link.getattr("user_id")?.eq(uid)?
                        || role.call1((uid, &aid, &pid))?.eq("editor")?)
                {
                    result.append((
                        aid,
                        pid,
                        key.get_item(2)?,
                        link.getattr("name")?,
                        card.get_item("at")?,
                    ))?;
                }
            }
        }
    }
    Ok(result)
}

#[pyfunction]
pub(super) fn speech_headers<'py>(
    uid: i64,
    groups: &Tuple<'py>,
    length: usize,
    since: f64,
) -> PyResult<Option<(&'static str, Tuple<'py>)>> {
    let rooms = PyList::empty(groups.py());
    for group in groups.iter() {
        for entry in group.try_iter()? {
            let id = entry?.get_item(1)?.get_item("chat_id")?;
            if !id.is_none() {
                rooms.append(id)?;
            }
        }
    }
    if rooms.is_empty() {
        return Ok(None);
    }
    Ok(Some((
        "WITH rooms(id) AS (SELECT value FROM json_each(?1)) SELECT id, \
        (SELECT substr(text, 1, ?2) FROM speeches WHERE user_id = ?3 AND chat_id = rooms.id \
        AND deleted IS NULL ORDER BY created, rowid LIMIT 1), \
        (SELECT detail FROM speeches WHERE user_id = ?3 AND chat_id = rooms.id AND state = 'error' \
        AND finished >= ?4 AND deleted IS NULL ORDER BY finished DESC LIMIT 1) FROM rooms",
        (default_json(&rooms)?, length.saturating_add(1), uid, since).into_pyobject(groups.py())?,
    )))
}

#[pyfunction]
pub(super) fn speech_panels<'py>(
    groups: &Tuple<'py>,
    headers: &Value<'py>,
    jobs: &Dict<'py>,
    waiting: &Value<'py>,
    item: &Value<'py>,
    length: usize,
) -> PyResult<List<'py>> {
    let py = groups.py();
    let titles = PyDict::new(py);
    for header in headers.try_iter()? {
        let h = header?;
        titles.set_item(h.get_item(0)?, h)?;
    }
    let out = PyList::empty(py);
    let none = py.None().into_bound(py);
    for (index, group) in groups.iter().enumerate() {
        for entry in group.try_iter()? {
            let entry = entry?;
            let row = entry.get_item(1)?;
            let head = titles.get_item(row.get_item("chat_id")?)?;
            let title = match head
                .as_ref()
                .map(|h| h.get_item(1))
                .transpose()?
                .filter(|v| !v.is_none())
            {
                Some(t) => t,
                None => row.get_item("text")?,
            };
            let title = activity_title(title.extract()?, length);
            let detail = if index == 0 {
                match jobs.get_item(row.get_item("id")?)? {
                    Some(j) if !j.is_none() => j.getattr("stage")?,
                    _ if row.get_item("state")?.eq("queued")? => waiting.call1((&row,))?,
                    _ => row.get_item("detail")?,
                }
            } else {
                row.get_item("detail")?
            };
            let panel = item
                .call1(("speech", &row, detail, title))?
                .cast_into::<PyDict>()?;
            let mut failed = none.clone();
            if index != 0 && row.get_item("state")?.eq("done")? {
                if let Some(error) = head
                    .map(|h| h.get_item(2))
                    .transpose()?
                    .filter(|v| !v.is_none())
                {
                    failed = obj!(py,"detail"=>error).into_any();
                }
            }
            activity_speech(&panel, &entry.get_item(0)?, &entry.get_item(2)?, &failed)?;
            out.append(panel)?;
        }
    }
    Ok(out)
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(job_selection, m)?)?;
    m.add_function(wrap_pyfunction!(job_scans, m)?)?;
    m.add_function(wrap_pyfunction!(job_descriptions, m)?)?;
    m.add_function(wrap_pyfunction!(job_cards, m)?)?;
    m.add_function(wrap_pyfunction!(speech_headers, m)?)?;
    m.add_function(wrap_pyfunction!(speech_panels, m)?)?;
    Ok(())
}
