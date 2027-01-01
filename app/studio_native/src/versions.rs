//! Вложения диалога и версии файлов. Проверки доступа выполняет владелец маршрута.
use crate::schema::{at, items};
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PyString};
use regex::Regex;
use std::sync::LazyLock;
type Value<'py> = Bound<'py, PyAny>;
type List<'py> = Bound<'py, PyList>;
type Dict<'py> = Bound<'py, PyDict>;
type Pair<'py> = (Value<'py>, List<'py>, List<'py>);

fn steps<'py>(row: &Value<'py>) -> PyResult<Option<Value<'py>>> {
    let raw = row.get_item("tools")?;
    if raw.is_truthy()? {
        Ok(Some(crate::agent_json::json_decode(&raw)?))
    } else {
        Ok(None)
    }
}

fn field<'py>(entry: &Value<'py>, key: &str) -> Value<'py> {
    at(entry, &[key]).unwrap_or_else(|| PyString::new(entry.py(), "").into_any())
}

#[pyfunction]
pub fn dialog_files<'py>(
    attachments: &Value<'py>,
    media: &Value<'py>,
    chat: &str,
    messages: &Value<'py>,
    resolve: &Value<'py>,
) -> PyResult<List<'py>> {
    dialog_files_with(attachments, media, chat, messages, |step| {
        resolve.call1((step,))
    })
}

pub(super) fn dialog_files_with<'py>(
    attachments: &Value<'py>,
    media: &Value<'py>,
    chat: &str,
    messages: &Value<'py>,
    mut resolve: impl FnMut(Value<'py>) -> PyResult<Value<'py>>,
) -> PyResult<List<'py>> {
    let py = attachments.py();
    let out = PyList::empty(py);
    for (kind, rows) in [("attachment", attachments), ("media", media)] {
        for row in rows.try_iter()? {
            let row = row?;
            let mime = row.get_item("mime")?;
            let suffix = if mime.extract::<&str>()?.starts_with("image/") {
                ""
            } else {
                "?download=1"
            };
            let url = format!("/api/media/{}{suffix}", row.get_item("media_id")?);
            out.append(obj!(py, "kind" => kind, "name" => row.get_item("name")?,
                "size" => row.get_item("size")?, "mime" => mime, "url" => url))?;
        }
    }
    for message in messages.try_iter()? {
        let message = message?;
        for (i, step) in items(steps(&message)?).enumerate() {
            if !step.is_instance_of::<PyDict>() {
                continue;
            }
            for (n, entry) in items(Some(resolve(step)?)).enumerate() {
                if !entry.is_instance_of::<PyDict>() {
                    continue;
                }
                let url = format!(
                    "/api/chats/{chat}/messages/{}/files/{i}/{n}",
                    message.get_item("id")?
                );
                out.append(obj!(py, "kind" => "result", "name" => field(&entry,"name"),
                    "size" => py.None(), "mime" => field(&entry,"mime"), "url" => url))?;
            }
        }
    }
    Ok(out)
}

#[pyfunction]
pub fn session_versions<'py>(
    recent: &List<'py>,
    messages: &Value<'py>,
    limit: usize,
) -> PyResult<(List<'py>, bool)> {
    static VERSION: LazyLock<Regex> =
        LazyLock::new(|| Regex::new(r" \((?:[2-9]|[1-9][0-9]+)\)(\.[^.]+)?$").unwrap());
    let py = recent.py();
    let mut events = vec![];
    for index in (0..recent.len().min(limit)).rev() {
        let row = recent.get_item(index)?;
        let item = py.get_type::<PyDict>().call1((row,))?;
        events.push((
            item.get_item("created")?.extract::<f64>()?,
            item.get_item("order_id")?.extract::<i64>()?,
            item,
        ));
    }
    for msg in messages.try_iter()? {
        let msg = msg?;
        for step in items(steps(&msg)?) {
            for file in items(at(&step, &["files"])) {
                let Some(mid) =
                    at(&file, &["local_media"]).filter(|v| v.is_truthy().unwrap_or(false))
                else {
                    continue;
                };
                let Some(name) = at(&file, &["name"]).filter(|v| v.is_truthy().unwrap_or(false))
                else {
                    continue;
                };
                let created = msg.get_item("created")?;
                let order = msg.get_item("rowid")?;
                let item = obj!(py, "name" => &name, "artifact_name" => &name, "mid" => mid,
                    "mime" => field(&file,"mime"),
                    "created" => &created, "order_id" => &order, "message_id" => msg.get_item("id")?);
                events.push((created.extract()?, order.extract()?, item.into_any()));
            }
        }
    }
    events.sort_by(|a, b| a.0.total_cmp(&b.0).then_with(|| a.1.cmp(&b.1)));
    let grouped = PyDict::new(py);
    let start = events.len().saturating_sub(limit);
    for (_, _, item) in events.into_iter().skip(start) {
        let artifact = item.get_item("artifact_name")?;
        let mut name = if artifact.is_truthy()? {
            artifact.clone()
        } else {
            item.get_item("name")?
        };
        if !artifact.is_truthy()? {
            let s = name.extract::<&str>()?;
            if let std::borrow::Cow::Owned(base) = VERSION.replace(s, "$1") {
                let base = PyString::new(py, &base);
                if grouped.contains(base.call_method0("casefold")?)? {
                    name = base.into_any();
                }
            }
        }
        let key = name.call_method0("casefold")?;
        let versions = match grouped.get_item(&key)? {
            Some(group) => group.get_item("versions")?.cast_into::<PyList>()?,
            None => {
                let list = PyList::empty(py);
                grouped.set_item(key, obj!(py, "name" => name, "versions" => &list))?;
                list
            }
        };
        let mid = item.get_item("mid")?;
        if !versions.iter().any(|v| {
            v.get_item("mid")
                .and_then(|id| id.eq(&mid))
                .unwrap_or(false)
        }) {
            versions.append(item)?;
        }
    }
    Ok((grouped.values(), recent.len() > limit || start > 0))
}

#[pyfunction]
pub fn version_list<'py>(groups: &List<'py>, truncated: bool) -> PyResult<Dict<'py>> {
    let py = groups.py();
    let out = PyList::empty(py);
    for group in groups {
        let versions = group.get_item("versions")?;
        out.append(obj!(py, "name" => group.get_item("name")?,
            "media_id" => versions.get_item(-1)?.get_item("mid")?, "versions" => versions.len()?))?;
    }
    Ok(obj!(py, "items" => out, "truncated" => truncated))
}

#[pyfunction]
pub fn version_pair<'py>(
    groups: &List<'py>,
    mid: &str,
    before: Option<&str>,
    after: Option<&str>,
) -> PyResult<Option<Pair<'py>>> {
    let py = groups.py();
    for group in groups {
        let versions = group.get_item("versions")?;
        let last = versions.get_item(-1)?;
        if !last.get_item("mid")?.eq(mid)? {
            continue;
        }
        let lookup = PyDict::new(py);
        let revisions = PyList::empty(py);
        for v in versions.try_iter()? {
            let item = v?;
            let id = item.get_item("mid")?;
            lookup.set_item(&id, &item)?;
            revisions.append(
                obj!(py, "media_id" => id, "message_id" => item.get_item("message_id")?,
                "created" => item.get_item("created")?),
            )?;
        }
        let pair = PyList::empty(py);
        if let Some(id) = before {
            let Some(v) = lookup.get_item(id)? else {
                return Ok(None);
            };
            pair.append(v)?;
        } else if versions.len()? > 1 {
            pair.append(versions.get_item(-2)?)?;
        }
        if let Some(id) = after {
            let Some(v) = lookup.get_item(id)? else {
                return Ok(None);
            };
            pair.append(v)?;
        } else {
            pair.append(last)?;
        }
        for v in &pair {
            let mime = v.get_item("mime")?;
            let mime = mime.extract::<&str>()?;
            if !mime.starts_with("text/") && !matches!(mime, "application/json" | "image/svg+xml") {
                return Ok(Some((
                    group.get_item("name")?,
                    revisions,
                    PyList::empty(py),
                )));
            }
        }
        return Ok(Some((group.get_item("name")?, revisions, pair)));
    }
    Ok(None)
}
