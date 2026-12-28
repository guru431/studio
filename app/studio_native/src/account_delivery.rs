//! Карточки личных ссылок, состояние службы, сроки и содержимое уведомлений.
use crate::agent_json::{default_json, json_decode};
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyTuple};
type Value<'py> = Bound<'py, PyAny>;
type Dict<'py> = Bound<'py, PyDict>;
type Query<'py> = (String, Bound<'py, PyTuple>);

#[pyfunction]
fn session_label<'py>(value: &Value<'py>) -> PyResult<Value<'py>> {
    let category = value.py().import("unicodedata")?.getattr("category")?;
    for c in value.try_iter()? {
        if category.call1((c?,))?.extract::<&str>()?.starts_with('C') {
            return Err(PyValueError::new_err(
                "имя не должно содержать управляющие символы",
            ));
        }
    }
    value.call_method0("strip")
}

#[pyfunction]
pub(super) fn share_titles<'py>(
    row: &Value<'py>,
    items: &Value<'py>,
    feeds: &Dict<'py>,
) -> PyResult<Vec<Query<'py>>> {
    let py = row.py();
    let kind = row.get_item("item_kind")?;
    let item = row.get_item("item_id")?;
    let uid = row.get_item("user_id")?;
    if kind.eq("speech_chats")? {
        return Ok(vec![("SELECT substr(text, 1, 80) AS title, NOT EXISTS (SELECT 1 FROM speeches WHERE chat_id = ? AND user_id = ? \
            AND deleted IS NULL) AS trashed FROM speeches WHERE chat_id = ? AND user_id = ? \
            ORDER BY deleted IS NOT NULL, NOT (state = 'done' AND media_id IS NOT NULL), created, rowid LIMIT 1".into(),
            (&item,&uid,&item,&uid).into_pyobject(py)?)]);
    }
    // В SQL попадают только таблицы из реестра разделов.
    if !items.contains(&kind)? {
        return Ok(vec![]);
    }
    let table = kind.extract::<&str>()?;
    let column = match table {
        "images" | "videos" => "prompt",
        "speeches" => "text",
        _ => "name",
    };
    let mut result = vec![(
        format!(
            "SELECT substr({column}, 1, 80) AS title, deleted IS NOT NULL AS trashed FROM {table} WHERE id = ?"
        ),
        (&item,).into_pyobject(py)?,
    )];
    if let Some(feed) = feeds.get_item(table)? {
        result.push((format!("SELECT substr(prompt, 1, 80) AS title, 0 AS trashed FROM ({}) WHERE user_id = ? AND media_id = ?",feed.extract::<&str>()?),
            (uid,item).into_pyobject(py)?));
    }
    Ok(result)
}

#[pyfunction]
pub(super) fn account_share<'py>(
    row: &Value<'py>,
    item: &Value<'py>,
    sections: &Dict<'py>,
    owui: &Value<'py>,
    label: &Value<'py>,
) -> PyResult<Value<'py>> {
    let out = row.py().get_type::<PyDict>().call1((row,))?;
    let blob = out.call_method1("pop", ("label",))?;
    let kind = row.get_item("item_kind")?;
    let section = sections.get_item(&kind)?;
    out.set_item("section", &section)?;
    if kind.eq(owui)? {
        out.set_item("title", label.call1((blob,))?)?;
        out.set_item("trashed", false)?;
    } else if section.is_some() {
        let found = item.is_truthy()?;
        out.set_item(
            "title",
            if found {
                Some(item.get_item("title")?)
            } else {
                None
            },
        )?;
        out.set_item("trashed", found && item.get_item("trashed")?.is_truthy()?)?;
    } else if !row.get_item("chat_id")?.is_truthy()? {
        out.set_item("title", label.call1((blob,))?)?;
    }
    Ok(out)
}

#[pyfunction]
pub(super) fn service_summary<'py>(
    storage: &Value<'py>,
    worker: &Value<'py>,
    cli: (Value<'py>, Value<'py>),
    cleaner: &Value<'py>,
    expiring: &Value<'py>,
    failures: &Value<'py>,
    rehearsal: &Value<'py>,
) -> PyResult<Dict<'py>> {
    let py = storage.py();
    let dict = py.get_type::<PyDict>();
    let check = storage.get_item("check")?;
    let report = if check.is_truthy()? {
        let out = PyDict::new(py);
        for k in ["ok", "at", "skipped"] {
            out.set_item(k, check.get_item(k)?)?;
        }
        Some(out)
    } else {
        None
    };
    Ok(
        obj!(py,"share"=>storage.get_item("share")?.get_item("state")?,"media_worker"=>worker.get_item("ready")?,
        "media_pending"=>storage.get_item("pending")?,"studio_cli"=>obj!(py,"buffered_bytes"=>cli.0,"refusals"=>cli.1),
        "cleaner_pending"=>dict.call1((cleaner,))?,"access_expiring"=>expiring,"failures_hour"=>dict.call1((failures,))?,
        "backup_check"=>report,"rehearsal"=>rehearsal),
    )
}

#[pyfunction]
pub(super) fn backup_alert<'py>(
    row: &Value<'py>,
    now: f64,
    limit: Option<f64>,
) -> PyResult<Option<(Value<'py>, Value<'py>)>> {
    if !row.is_truthy()? {
        return Ok(None);
    }
    let last = json_decode(&row.get_item("value")?)?;
    if last.is_none() {
        return Ok(None);
    }
    let flag = if let Some(limit) = limit {
        if last.call_method1("get", ("stale",))?.is_truthy()?
            || now - last.get_item("at")?.extract::<f64>()? <= limit
        {
            return Ok(None);
        }
        "stale"
    } else {
        if last.get_item("notified")?.is_truthy()? {
            return Ok(None);
        }
        "notified"
    };
    last.set_item(flag, true)?;
    Ok(Some((
        default_json(&last)?,
        last.call_method1("get", ("problems",))?,
    )))
}

#[pyfunction]
pub(super) fn push_payload<'py>(
    title: &Value<'py>,
    body: &Value<'py>,
    lang: &str,
    fallback: &str,
    href: &Value<'py>,
    tag: &Value<'py>,
) -> PyResult<Value<'py>> {
    let fields = crate::notices::push_fields(title, body, lang, fallback, href, tag)?;
    Ok(crate::agent_json::json_bytes(&fields, false, false, None, true)?.into_any())
}

#[pyfunction]
fn quiet_hours(start: &Value<'_>, end: &Value<'_>) -> PyResult<()> {
    if start.is_none() != end.is_none() || (!start.is_none() && start.eq(end)?) {
        return Err(PyValueError::new_err(
            "quiet hours need a start and a different end",
        ));
    }
    Ok(())
}

#[pyfunction]
pub(super) fn login_family(browser: Option<&str>) -> Option<&str> {
    browser
        .filter(|s| !s.is_empty())
        .map(|s| s.rsplit_once(' ').map_or(s, |(family, _)| family))
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(session_label, m)?)?;
    m.add_function(wrap_pyfunction!(share_titles, m)?)?;
    m.add_function(wrap_pyfunction!(account_share, m)?)?;
    m.add_function(wrap_pyfunction!(service_summary, m)?)?;
    m.add_function(wrap_pyfunction!(backup_alert, m)?)?;
    m.add_function(wrap_pyfunction!(push_payload, m)?)?;
    m.add_function(wrap_pyfunction!(quiet_hours, m)?)?;
    m.add_function(wrap_pyfunction!(login_family, m)?)?;
    Ok(())
}
