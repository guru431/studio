//! Пакетное чтение сообщений, видимость инструментов и снимки выбранного диалога.
use crate::dialog_rows::message_parts;
use crate::dialogs::{message_view, with_variants};
use crate::snapshots::shared_message;
use crate::streaming::chat_done;
use base64::{Engine, engine::general_purpose::STANDARD};
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList};
type Value<'py> = Bound<'py, PyAny>;
type Dict<'py> = Bound<'py, PyDict>;
type List<'py> = Bound<'py, PyList>;

#[pyfunction]
pub(super) fn chat_browser_alive(row: &Value<'_>, now: &Value<'_>, timeout: f64) -> PyResult<bool> {
    if !row.get_item("via")?.eq("browser")? || !row.get_item("status")?.eq("streaming")? {
        return Ok(false);
    }
    let time = row.get_item("alive_at")?;
    Ok(!time.is_none() && now.call0()?.extract::<f64>()? - time.extract::<f64>()? < timeout)
}

#[pyfunction]
pub(crate) fn chat_answer_busy(
    rows: &Value<'_>,
    now: &Value<'_>,
    timeout: f64,
) -> PyResult<Option<&'static str>> {
    let mut browser = false;
    for row in rows.try_iter()? {
        let row = row?;
        if row.get_item("via")?.eq("server")? {
            return Ok(Some("server"));
        }
        browser = browser || chat_browser_alive(&row, now, timeout)?;
    }
    Ok(browser.then_some("browser"))
}

type State<'py> = (Value<'py>, f64, String, Value<'py>);
#[pyfunction]
pub(super) fn dialog_message_batch<'py>(
    rows: &List<'py>,
    atts: &Dict<'py>,
    views: &Dict<'py>,
    pending: &Value<'py>,
    file_step: &Value<'py>,
    streams: &Dict<'py>,
    settings: State<'py>,
) -> PyResult<List<'py>> {
    let py = rows.py();
    let (now, timeout, failed, card) = settings;
    let empty = PyList::empty(py).into_any();
    let none = py.None().into_bound(py);
    let out = PyList::empty(py);
    for row in rows {
        let id = row.get_item("id")?;
        let task = streams.get_item(&id)?;
        let files = atts.get_item(id)?;
        let (attachments, steps, live) = message_parts(
            &row,
            files.as_ref().unwrap_or(&empty),
            views,
            task.as_ref().unwrap_or(&none),
            file_step,
            &none,
            &card,
        )?;
        let alive = chat_browser_alive(&row, &now, timeout)?;
        let current = live.as_ref().map_or(&none, |d| d.as_any());
        out.append(message_view(
            &row,
            &attachments,
            &steps,
            pending,
            alive,
            current,
            &failed,
        )?)?;
    }
    with_variants(rows, &out)
}

#[pyfunction]
fn dialog_snapshot<'py>(
    title: &Value<'py>,
    rows: &Value<'py>,
    atts: &Dict<'py>,
    reasoning: bool,
    show: &Value<'py>,
    permitted: &Value<'py>,
) -> PyResult<(Dict<'py>, List<'py>)> {
    build_snapshot(title, rows, atts, reasoning, show, |media| {
        permitted.call1((media,))?.is_truthy()
    })
}

pub(super) fn build_snapshot<'py>(
    title: &Value<'py>,
    rows: &Value<'py>,
    atts: &Dict<'py>,
    reasoning: bool,
    show: &Value<'py>,
    permitted: impl Fn(&Value<'py>) -> PyResult<bool>,
) -> PyResult<(Dict<'py>, List<'py>)> {
    let py = rows.py();
    let messages = PyList::empty(py);
    let files = PyList::empty(py);
    for row in rows.try_iter()? {
        let row = row?;
        let shown = show.call1((&row, PyList::empty(py)))?;
        let attachments = PyList::empty(py);
        if let Some(items) = atts.get_item(row.get_item("id")?)? {
            for item in items.try_iter()? {
                let item = item?;
                let media = item.get_item("media_id")?;
                if permitted(&media)? {
                    files.append(media)?;
                    attachments.append(item)?;
                }
            }
        }
        messages.append(shared_message(&row, &shown, &attachments, reasoning)?)?;
    }
    let snapshot = PyDict::new(py);
    if title.is_truthy()? {
        snapshot.set_item("title", title)?;
    } else {
        snapshot.set_item("title", "")?;
    }
    snapshot.set_item("messages", messages)?;
    Ok((snapshot, files))
}

#[pyfunction]
pub(crate) fn dialog_prior_queries<'py>(
    chat: &Value<'py>,
    start: &Value<'py>,
) -> PyResult<Value<'py>> {
    let args = (chat, start.get_item("created")?, start.get_item("rowid")?);
    let messages = (
        "SELECT unchosen, role, usage, tools, status FROM messages WHERE chat_id = ? \
                   AND (created, rowid) < (?, ?) ORDER BY created, rowid",
        &args,
    );
    let attachments = (
        "SELECT a.name, s.id, s.state FROM attachments a JOIN messages m ON m.id = a.message_id \
        LEFT JOIN scans s ON s.attachment_id = a.id AND s.user_id = a.user_id AND s.deleted IS NULL \
        AND a.kind = 'document' AND a.text IS NULL \
        WHERE m.chat_id = ? AND (m.created, m.rowid) < (?, ?) AND m.unchosen = 0 \
        ORDER BY m.created, m.rowid, a.created, a.rowid",
        &args,
    );
    Ok((messages, attachments).into_pyobject(chat.py())?.into_any())
}

#[pyfunction]
pub(crate) fn dialog_variant_choice<'py>(
    chat: &Value<'py>,
    message: &Value<'py>,
    user: &Value<'py>,
) -> PyResult<Option<Value<'py>>> {
    if user.is_none() {
        return Ok(None);
    }
    let args = (
        message,
        chat,
        user.get_item("created")?,
        user.get_item("rowid")?,
    );
    let exists = (
        "SELECT 1 FROM messages WHERE id = ? AND chat_id = ? AND role = 'assistant' AND (created, rowid) > (?, ?)",
        &args,
    );
    let update = (
        "UPDATE messages SET unchosen = (id != ?) WHERE chat_id = ? AND role = 'assistant' AND (created, rowid) > (?, ?)",
        &args,
    );
    Ok(Some((exists, update).into_pyobject(chat.py())?.into_any()))
}

#[pyfunction]
pub(super) fn dialog_web_controls(
    out: &Dict<'_>,
    controls: &Value<'_>,
    item: &Value<'_>,
    conn: &Value<'_>,
    tools: &Value<'_>,
) -> PyResult<()> {
    let py = out.py();
    let protected = !item.is_none() && item.get_item("protected")?.is_truthy()?;
    out.set_item("model_protected", protected)?;
    if protected || out.as_any().get_item("cleaner")?.is_truthy()? {
        out.set_item("web_tools", PyList::empty(py))
    } else {
        let kwargs = obj!(py,"mcp_model"=>controls.get_item("mcp_ok")?);
        out.set_item("web_tools", tools.call((conn,), Some(&kwargs))?)
    }
}

#[pyfunction]
pub(super) fn dialog_controls<'py>(
    out: &Dict<'py>,
    row: &Value<'py>,
    controls: &Value<'py>,
    settings: &Dict<'py>,
    consent: &Value<'py>,
    role: &Value<'py>,
    web_consent: &Value<'py>,
) -> PyResult<Dict<'py>> {
    out.set_item("external_web", false)?;
    out.update(settings.as_mapping())?;
    let item = out.as_any();
    let mcp = controls.get_item("mcp_ok")?.is_truthy()?
        || (item.get_item("proxied")?.is_truthy()? && !item.get_item("cleaner")?.is_truthy()?);
    out.set_item("mcp_ok", mcp)?;
    out.set_item("mcp_file_consent", consent)?;
    if (item.get_item("web")?.is_truthy()? && item.get_item("web_tools")?.contains("search")?)
        || (mcp && item.get_item("mcp_ids")?.is_truthy()?)
    {
        let external = web_consent.call1((row.get_item("id")?, row.get_item("web_consent")?))?;
        out.set_item("external_web", external)?;
    }
    let shown = if role.is_truthy()? {
        Some(obj!(out.py(),"id"=>role.get_item("id")?,"name"=>role.get_item("name")?))
    } else {
        None
    };
    out.set_item("role", shown)?;
    Ok(out.clone())
}

#[pyfunction]
pub(crate) fn chat_photo_url(py: Python<'_>, data: &[u8], mime: &str) -> String {
    let encode = || {
        let mut url = String::with_capacity(mime.len() + 13 + data.len().div_ceil(3) * 4);
        url.push_str("data:");
        url.push_str(mime);
        url.push_str(";base64,");
        STANDARD.encode_string(data, &mut url);
        url
    };
    if data.len() >= 65536 {
        py.detach(encode)
    } else {
        encode()
    }
}

#[pyfunction]
pub(super) fn turn_cancelled<'py>(
    shutdown: bool,
    gave_up: bool,
    words: Value<'py>,
) -> (&'static str, Option<Value<'py>>) {
    (
        if shutdown || gave_up {
            "error"
        } else {
            "stopped"
        },
        (gave_up && !shutdown).then_some(words),
    )
}

#[pyfunction]
pub(super) fn turn_dispatch_result<'py>(
    status: &str,
    error: &Value<'py>,
    seconds: &Value<'py>,
    metrics: &Dict<'py>,
) -> PyResult<(&'static str, Value<'py>)> {
    if !error.is_none() {
        return Ok(("error", error.clone()));
    }
    Ok((
        "done",
        chat_done(status, seconds, Some(metrics))?.into_any(),
    ))
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(chat_browser_alive, m)?)?;
    m.add_function(wrap_pyfunction!(chat_answer_busy, m)?)?;
    m.add_function(wrap_pyfunction!(dialog_message_batch, m)?)?;
    m.add_function(wrap_pyfunction!(dialog_snapshot, m)?)?;
    m.add_function(wrap_pyfunction!(dialog_prior_queries, m)?)?;
    m.add_function(wrap_pyfunction!(dialog_variant_choice, m)?)?;
    m.add_function(wrap_pyfunction!(dialog_web_controls, m)?)?;
    m.add_function(wrap_pyfunction!(dialog_controls, m)?)?;
    m.add_function(wrap_pyfunction!(chat_photo_url, m)?)?;
    m.add_function(wrap_pyfunction!(turn_cancelled, m)?)?;
    m.add_function(wrap_pyfunction!(turn_dispatch_result, m)?)?;
    Ok(())
}
