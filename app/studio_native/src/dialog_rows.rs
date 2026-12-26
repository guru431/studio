//! Строки доступных диалогов, подготовка хода, копии вложений и ссылки ветки.
use crate::context::merge_content;
use crate::dialog_output::dialog_card;
use crate::response::dialog_marks;
use crate::schema::{at, is, items};
use crate::turn::json;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PyString};

type Value<'py> = Bound<'py, PyAny>;
type Dict<'py> = Bound<'py, PyDict>;
type List<'py> = Bound<'py, PyList>;
type MessageParts<'py> = (List<'py>, Value<'py>, Option<Dict<'py>>);

#[pyfunction]
pub fn dialog_list<'py>(
    rows: &Value<'py>,
    uid: &Value<'py>,
    inbox: &Value<'py>,
    alive: &Value<'py>,
) -> PyResult<Dict<'py>> {
    let py = rows.py();
    let out = PyList::empty(py);
    for row in rows.try_iter()? {
        let row = row?;
        let item = if row.get_item("writable")?.is_truthy()? {
            let mut project = row.get_item("project_id")?;
            if !project.is_truthy()? {
                project = inbox.call1((row.get_item("user_id")?,))?;
            }
            let item = dialog_card(&row, &project)?;
            item.update(dialog_marks(&row, alive)?.as_mapping())?;
            item
        } else {
            // Чужое обсуждение доступно только по имени. Метки и подключение видит автор.
            let item = PyDict::new(py);
            for name in ["id", "title", "updated", "project_id"] {
                item.set_item(name, row.get_item(name)?)?;
            }
            item.set_item("readonly", true)?;
            if row.get_item("user_id")?.eq(uid)? {
                item.set_item("can_reclaim", true)?;
            }
            item
        };
        item.set_item("last_message_at", row.get_item("last_message_at")?)?;
        out.append(item)?;
    }
    Ok(obj!(py,"items"=>out))
}

#[pyfunction]
pub fn message_parts<'py>(
    row: &Value<'py>,
    atts: &Value<'py>,
    views: &Value<'py>,
    task: &Value<'py>,
    file_step: &Value<'py>,
    attachment_view: &Value<'py>,
    card: &Value<'py>,
) -> PyResult<MessageParts<'py>> {
    let py = row.py();
    let (mut steps, live) = if task.is_truthy()? {
        let (reasoning, seconds) = task
            .call_method0("thought_out")?
            .extract::<(Value<'py>, Value<'py>)>()?;
        let wait = task.call_method0("waited")?;
        let info = if task.getattr("card_wait")?.is_none() {
            None
        } else {
            Some(card.call1(("chat", row.get_item("id")?))?)
        };
        let live = obj!(py, "content" => task.getattr("content")?, "reasoning" => reasoning, "reasoning_sec" => seconds,
            "ocr" => task.getattr("scan_state")?, "wait" => wait, "recovery" => task.getattr("recovery")?,
            "turn_tokens" => task.getattr("reported_tokens")?, "card" => info);
        (task.getattr("steps")?, Some(live))
    } else {
        let raw = row.get_item("tools")?;
        let steps = if raw.is_truthy()? {
            py.import("json")?.call_method1("loads", (raw,))?
        } else {
            PyList::empty(py).into_any()
        };
        (steps, None)
    };
    if file_step.is_truthy()? {
        let result = PyList::empty(py);
        for step in steps.try_iter()? {
            result.append(file_step.call1((step?,))?)?;
        }
        steps = result.into_any();
    }
    let attachments = PyList::empty(py);
    for item in atts.try_iter()? {
        let item = item?;
        attachments.append(if views.is_none() {
            attachment_view.call1((item,))?
        } else {
            views.get_item(item.get_item("id")?)?
        })?;
    }
    Ok((attachments, steps, live))
}

#[pyfunction]
pub fn append_user<'py>(messages: &List<'py>, content: &Value<'py>) -> PyResult<()> {
    let py = messages.py();
    if let Some(last) = messages.iter().next_back() {
        if last.get_item("role")?.eq("user")? {
            last.set_item(
                "content",
                merge_content(py, &last.get_item("content")?, content)?,
            )?;
            return Ok(());
        }
    }
    messages.append(obj!(py,"role"=>"user","content"=>content))
}

#[pyfunction]
pub fn pending_scans<'py>(
    atts: &Value<'py>,
    rows: &Value<'py>,
    removed: &Value<'py>,
) -> PyResult<List<'py>> {
    let out = PyList::empty(atts.py());
    for attachment in atts.try_iter()? {
        let item = attachment?;
        if item.get_item("kind")?.eq("document")? {
            out.append(item.get_item("id")?)?;
        }
    }
    for row in rows.try_iter()? {
        let id = row?.get_item("id")?;
        if !removed.contains(&id)? {
            out.append(id)?;
        }
    }
    Ok(out)
}

#[pyfunction]
pub fn pending_table(attachments: &Value<'_>, maximum: usize) -> PyResult<bool> {
    for attachment in attachments.try_iter()? {
        let row = attachment?;
        let name = row.get_item("name")?.extract::<String>()?.to_lowercase();
        if (name.ends_with(".csv") || name.ends_with(".tsv"))
            && row.get_item("kind")?.eq("document")?
            && !row.get_item("cleaner_used")?.is_truthy()?
            && row.get_item("source_transcript_id")?.is_none()
        {
            let chars = row.get_item("chars")?;
            if chars.gt(0)? && chars.le(maximum)? {
                return Ok(true);
            }
        }
    }
    Ok(false)
}

#[pyfunction]
pub fn draft_files<'py>(rows: &List<'py>, expected: &Value<'py>) -> PyResult<Option<List<'py>>> {
    if !expected.is_none() && expected.len()? != rows.len() {
        return Ok(None);
    }
    let unread = PyList::empty(rows.py());
    for (i, row) in rows.iter().enumerate() {
        let id = row.get_item("id")?;
        if !expected.is_none() && !expected.get_item(i)?.eq(&id)? {
            return Ok(None);
        }
        if row.get_item("kind")?.eq("document")? && row.get_item("text")?.is_none() {
            unread.append(id)?;
        }
    }
    Ok(Some(unread))
}

#[pyfunction]
pub fn fork_references<'py>(
    rows: &List<'py>,
    ids: &Dict<'py>,
    attachments: &Dict<'py>,
) -> PyResult<List<'py>> {
    let py = rows.py();
    let out = PyList::empty(py);
    if attachments.is_empty() {
        return Ok(out);
    }
    let loads = py.import("json")?.getattr("loads")?;
    for message in rows {
        let raw = message.get_item("tools")?;
        if !raw.is_truthy()? {
            continue;
        }
        let steps = loads.call1((raw,))?;
        let mut changed = false;
        for step in steps.try_iter()? {
            let step = step?;
            if !is(&step, &["kind"], "knowledge") {
                continue;
            }
            for hit in items(at(&step, &["hits"])) {
                let Some(reference) = at(&hit, &["id"]) else {
                    continue;
                };
                let Ok(reference) = reference.extract::<&str>() else {
                    continue;
                };
                let mut parts = reference.split(':');
                if let (Some("attachment"), Some(id), Some(suffix), None) =
                    (parts.next(), parts.next(), parts.next(), parts.next())
                {
                    if let Some(new) = attachments.get_item(id)? {
                        hit.set_item(
                            "id",
                            format!("attachment:{}:{suffix}", new.extract::<&str>()?),
                        )?;
                        changed = true;
                    }
                }
            }
        }
        if changed {
            out.append((
                json(&steps)?,
                ids.as_any().get_item(message.get_item("id")?)?,
            ))?;
        }
    }
    Ok(out)
}

#[pyfunction]
pub fn turn_signature<'py>(body: &Value<'py>) -> PyResult<Value<'py>> {
    let py = body.py();
    let fields = PyList::new(
        py,
        [
            body.getattr("text")?,
            body.getattr("attachment_ids")?,
            body.getattr("regenerate")?,
        ],
    )?;
    let edit = body.getattr("edit")?;
    if !edit.is_none() {
        fields.append(edit.getattr("id")?)?;
        fields.append(edit.getattr("last_id")?)?;
        let removed = edit.getattr("remove_attachment_ids")?;
        if removed.is_truthy()? {
            fields.append(removed)?;
        }
    }
    let skill = body.getattr("skill_id")?;
    let keep = body.getattr("skill_keep")?;
    if !skill.is_none() || keep.is_truthy()? {
        fields.append(PyList::new(py, [skill, keep])?)?;
    }
    let kwargs = obj!(py,"ensure_ascii"=>false,"separators"=>(",",":"));
    py.import("json")?
        .call_method("dumps", (fields,), Some(&kwargs))
}

#[pyfunction]
pub fn turn_check(
    body: &Value<'_>,
    attachments: &Value<'_>,
    saved: &Value<'_>,
    maximum: usize,
) -> PyResult<Option<&'static str>> {
    if !body.getattr("regenerate")?.is_truthy()?
        && !body.getattr("text")?.call_method0("strip")?.is_truthy()?
        && !attachments.is_truthy()?
        && !saved.is_truthy()?
        && body.getattr("skill_id")?.is_none()
        && !body.getattr("skill_keep")?.is_truthy()?
    {
        return Ok(Some("empty"));
    }
    Ok((attachments.len()? + saved.len()? > maximum).then_some("attachments"))
}

#[pyfunction]
pub fn dialog_diff<'py>(
    name: &Value<'py>,
    revisions: &Value<'py>,
    texts: &Value<'py>,
) -> PyResult<Dict<'py>> {
    let py = name.py();
    if !texts.is_truthy()? || texts.contains(py.None())? {
        return Ok(obj!(py,"change"=>py.None(),"revisions"=>revisions));
    }
    let before = if texts.len()? == 2 {
        texts.get_item(0)?
    } else {
        PyString::new(py, "").into_any()
    };
    let change = obj!(py,"path"=>name,"before"=>before,"after"=>texts.get_item(-1)?,"whole"=>true);
    Ok(obj!(py,"revisions"=>revisions,"change"=>change))
}

#[pyfunction]
pub fn observed_ratio(
    chars: &Value<'_>,
    usage: &Dict<'_>,
    minimum: usize,
    bounds: (f64, f64),
) -> PyResult<Option<f64>> {
    let Some(tokens) = usage.get_item("in")?.filter(|v| !v.is_none()) else {
        return Ok(None);
    };
    if tokens.lt(minimum)? || chars.le(0)? {
        return Ok(None);
    }
    let ratio = chars.div(tokens)?.extract::<f64>()?;
    Ok((bounds.0..=bounds.1).contains(&ratio).then_some(ratio))
}

#[pyfunction]
pub fn usage_budget<'py>(tokens: &Value<'py>, used: &Value<'py>) -> PyResult<Dict<'py>> {
    let reached = tokens.gt(0)? && used.is_truthy()? && used.ge(tokens)?;
    Ok(obj!(tokens.py(),"tokens"=>tokens,"used"=>used,"reached"=>reached))
}
