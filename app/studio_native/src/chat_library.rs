//! Представление общих проектов чата, подготовка записей и загрузок.
use crate::dialogs::{human_text, skill_mark};
use crate::digests::sha256_bytes;
use crate::text::trim;
use pyo3::exceptions::{PyRecursionError, PyValueError, PyZeroDivisionError};
use pyo3::prelude::*;
use pyo3::types::{PyBytes, PyDict, PyList, PySet, PyTuple};

type Value<'py> = Bound<'py, PyAny>;
type Dict<'py> = Bound<'py, PyDict>;
type List<'py> = Bound<'py, PyList>;
type ProjectFields<'py> = (Value<'py>, Value<'py>, Value<'py>, Value<'py>);
type BlockAction<'py> = (&'static str, Option<Bound<'py, PyBytes>>);

#[pyfunction]
pub(super) fn chat_project_fields<'py>(
    body: &Value<'py>,
    inbox_name: &Value<'py>,
) -> PyResult<Option<ProjectFields<'py>>> {
    let name = if inbox_name.is_none() {
        let name = body.getattr("name")?.call_method0("strip")?;
        if !name.is_truthy()? || name.call_method0("casefold")?.eq("без проекта")? {
            return Ok(None);
        }
        name
    } else {
        inbox_name.clone()
    };
    Ok(Some((
        name,
        body.getattr("description")?.call_method0("strip")?,
        body.getattr("context")?.call_method0("strip")?,
        body.getattr("memory_on")?,
    )))
}

#[pyfunction]
pub(super) fn chat_project_card<'py>(
    row: &Value<'py>,
    personal_memory: bool,
) -> PyResult<Dict<'py>> {
    let card = PyDict::new(row.py());
    for key in ["id", "name", "description", "context", "created"] {
        card.set_item(key, row.get_item(key)?)?;
    }
    let inbox = row.get_item("inbox")?.is_truthy()?;
    card.set_item("inbox", inbox)?;
    card.set_item(
        "memory_on",
        if inbox {
            personal_memory
        } else {
            row.get_item("memory_on")?.is_truthy()?
        },
    )?;
    Ok(card)
}

#[pyfunction]
pub(super) fn chat_project_list<'py>(
    rows: &Value<'py>,
    uid: &Value<'py>,
    personal_memory: bool,
) -> PyResult<Dict<'py>> {
    let list = PyList::empty(rows.py());
    for row in rows.try_iter()? {
        let row = row?;
        let card = if row.get_item("user_id")?.eq(uid)? {
            let item = chat_project_card(&row, personal_memory)?;
            item.set_item("member_count", row.get_item("members")?)?;
            item
        } else {
            // Участникам не передаются контекст владельца, состояние памяти и число участников.
            let item = PyDict::new(rows.py());
            for key in ["id", "name", "description", "created", "role"] {
                item.set_item(key, row.get_item(key)?)?;
            }
            item.set_item("inbox", false)?;
            item
        };
        card.set_item("pinned", row.get_item("pinned")?.is_truthy()?)?;
        list.append(card)?;
    }
    Ok(obj!(rows.py(),"items"=>list))
}

#[pyfunction]
pub(super) fn chat_member_preview<'py>(
    dialogs: &Value<'py>,
    files: &List<'py>,
    total: usize,
    offset: usize,
    maximum: usize,
    role: &str,
) -> PyResult<Dict<'py>> {
    let py = dialogs.py();
    let rows = PyList::empty(py);
    for row in dialogs.try_iter()? {
        let row = row?;
        rows.append(
            obj!(py,"title"=>row.get_item("title")?,"writable"=>row.get_item("writable")?),
        )?;
    }
    let page = files.get_slice(offset, offset.saturating_add(maximum));
    Ok(
        obj!(py,"dialogs"=>rows,"files"=>page,"dialog_count"=>total,"file_count"=>files.len(),"page_size"=>maximum,"write"=>role=="editor"),
    )
}

#[pyfunction]
pub(super) fn shared_dialog<'py>(title: &Value<'py>, messages: &Value<'py>) -> PyResult<Dict<'py>> {
    let py = messages.py();
    let visible = PyList::empty(py);
    for row in messages.try_iter()? {
        let row = row?;
        let item = obj!(py,"role"=>row.get_item("role")?,"content"=>row.get_item("content")?);
        let raw = row.get_item("skill")?;
        if raw.is_truthy()? {
            let name = skill_mark(&raw)?
                .map(|v| v.as_any().get_item("name"))
                .transpose()?;
            if name
                .as_ref()
                .is_some_and(|v| v.is_truthy().unwrap_or(false))
            {
                item.set_item("content", human_text(&row)?)?;
            } else {
                item.set_item("content", "")?;
            }
            item.set_item("skill", name)?;
        }
        visible.append(item)?;
    }
    Ok(obj!(py,"title"=>title,"messages"=>visible))
}

#[pyfunction]
pub(super) fn library_text<'py>(text: &Value<'py>, required: bool) -> PyResult<Value<'py>> {
    let raw = text
        .extract::<&str>()
        .map_err(|_| PyValueError::new_err("bad character"))?;
    if required && trim(raw).is_empty() {
        return Err(PyValueError::new_err("blank"));
    }
    if raw.contains('\0') {
        return Err(PyValueError::new_err("bad character"));
    }
    Ok(text.clone())
}

#[pyfunction]
pub(crate) fn library_role_defaults<'py>(
    builtin: &Dict<'py>,
    now: &Value<'py>,
) -> PyResult<List<'py>> {
    let rows = PyList::empty(builtin.py());
    for (lang, items) in builtin {
        for (i, item) in items.try_iter()?.enumerate() {
            let item = item?;
            rows.append((
                &lang,
                item.get_item(1)?,
                item.get_item(2)?,
                i,
                item.get_item(0)?,
                now,
                now,
            ))?;
        }
    }
    Ok(rows)
}

#[pyfunction]
pub(crate) fn library_skill_defaults<'py>(
    lang: &Value<'py>,
    items: &Value<'py>,
    existing: &Value<'py>,
    keys: &Value<'py>,
    maximum: usize,
) -> PyResult<List<'py>> {
    let py = items.py();
    let have = PySet::empty(py)?;
    let mut position = 0i64;
    let mut room = usize::MAX;
    if !existing.is_none() {
        room = maximum.saturating_sub(existing.len()?);
        for row in existing.try_iter()? {
            let row = row?;
            position = position.max(
                row.get_item("position")?
                    .extract::<i64>()?
                    .saturating_add(1),
            );
            have.add(row.get_item("builtin")?)?;
        }
    }
    let rows = PyList::empty(py);
    for item in items.try_iter()? {
        if rows.len() >= room {
            break;
        }
        let item = item?;
        let key = item.getattr("key")?;
        if !existing.is_none() && (!keys.contains(&key)? || have.contains(&key)?) {
            continue;
        }
        rows.append((
            key,
            lang,
            item.getattr("name")?,
            item.getattr("description")?,
            item.getattr("text")?,
            item.getattr("scope")?,
            u8::from(item.getattr("quick")?.is_truthy()?),
            u8::from(item.getattr("parts")?.is_truthy()?),
            position,
        ))?;
        position = position.saturating_add(1);
    }
    Ok(rows)
}

#[pyfunction]
pub(crate) fn project_file_bindings<'py>(
    uid: &Value<'py>,
    message_id: &Value<'py>,
    saved: &List<'py>,
    names: &List<'py>,
    ids: &List<'py>,
    now: &Value<'py>,
) -> PyResult<(List<'py>, List<'py>)> {
    if saved.len() != names.len() || names.len() != ids.len() {
        return Err(PyValueError::new_err("attachment count"));
    }
    let updates = PyList::empty(uid.py());
    let attachments = PyList::empty(uid.py());
    for ((file, name), id) in saved.iter().zip(names).zip(ids) {
        let mid = file.get_item(1)?;
        updates.append((&name, &mid, uid))?;
        attachments.append((id, uid, message_id, name, mid, now, file.get_item(0)?))?;
    }
    Ok((updates, attachments))
}

#[pyfunction]
pub(crate) fn project_trash_bindings<'py>(
    rows: &List<'py>,
    archived: &Dict<'py>,
    now: &Value<'py>,
    uid: &Value<'py>,
    pid: &Value<'py>,
) -> PyResult<List<'py>> {
    let binds = PyList::empty(rows.py());
    for row in rows {
        let parent = row.get_item("parent_id")?;
        let values = [
            archived.as_any().get_item(row.get_item("id")?)?,
            archived.as_any().get_item(row.get_item("root")?)?,
            now.clone(),
            uid.clone(),
            pid.clone(),
            row.get_item("user_id")?,
            archived.get_item(&parent)?.unwrap_or(parent),
            row.get_item("name")?,
            row.get_item("created")?,
            row.get_item("mtime")?,
            row.get_item("media_id")?,
            row.get_item("source_section")?,
            row.get_item("sources")?,
            row.get_item("ttl_days")?,
        ];
        binds.append(PyTuple::new(rows.py(), values)?)?;
    }
    Ok(binds)
}

#[pyfunction]
pub(super) fn project_upload_mode(
    partial: &Dict<'_>,
    uid: &Value<'_>,
    key: &Value<'_>,
    start: usize,
    maximum: u64,
) -> PyResult<&'static str> {
    let item = partial.get_item(uid)?;
    if let Some(item) = &item {
        if item.get_item("busy")?.is_truthy()? {
            return Ok("busy");
        }
        if item.get_item("key")?.eq(key)? {
            return Ok("resume");
        }
    }
    if start != 0 || item.is_none() && partial.len() >= 64 {
        return Ok("reject");
    }
    let mut reserved = key.get_item(3)?.extract::<u64>()?;
    for (owner, prior) in partial {
        if !owner.eq(uid)? {
            reserved =
                reserved.saturating_add(prior.get_item("key")?.get_item(3)?.extract::<u64>()?);
        }
    }
    Ok(if reserved > maximum.saturating_mul(4) {
        "reject"
    } else {
        "new"
    })
}

#[pyfunction]
pub(super) fn project_block_action<'py>(
    item: &Value<'py>,
    raw: &Value<'py>,
    start: usize,
    block: usize,
) -> PyResult<BlockAction<'py>> {
    let offset = item.get_item("offset")?.extract::<usize>()?;
    if start > offset {
        return Ok(("retry", None));
    }
    let digest = sha256_bytes(raw)?;
    if start == offset {
        return Ok(("append", Some(digest)));
    }
    let index = start
        .checked_div(block)
        .ok_or_else(|| PyZeroDivisionError::new_err("block"))?;
    let same = item.get_item("hashes")?.get_item(index)?.eq(digest)?;
    Ok((if same { "repeat" } else { "mismatch" }, None))
}

#[pyfunction]
pub(super) fn project_chat_selection<'py>(
    items: &Value<'py>,
    selection: &Value<'py>,
) -> PyResult<Option<List<'py>>> {
    let rows = PyDict::new(items.py());
    for row in items.try_iter()? {
        let row = row?;
        rows.set_item(format!("chat-{}", row.get_item("id")?), row)?;
    }
    let result = PyList::empty(items.py());
    for key in selection.try_iter()? {
        let Some(row) = rows.get_item(key?)? else {
            return Ok(None);
        };
        if row.get_item("protected")?.is_truthy()? {
            return Ok(None);
        }
        result.append(row)?;
    }
    Ok(Some(result))
}

#[pyfunction]
fn project_zip_tree<'py>(
    rows: &Value<'py>,
    children: &Value<'py>,
    asset: &Value<'py>,
    selected: bool,
) -> PyResult<List<'py>> {
    project_zip_walk(
        rows,
        |id| children.call1((id,)),
        |row, mid, strict| asset.call1((row, mid, strict)),
        selected,
    )
}

pub(super) fn project_zip_walk<'py>(
    rows: &Value<'py>,
    children: impl Fn(&str) -> PyResult<Value<'py>>,
    asset: impl Fn(&Value<'py>, &Value<'py>, bool) -> PyResult<Value<'py>>,
    selected: bool,
) -> PyResult<List<'py>> {
    let py = rows.py();
    let entries = PyList::empty(py);
    let mut stack = vec![(rows.try_iter()?, String::new(), selected, None)];
    while let Some((iter, prefix, strict, _)) = stack.last_mut() {
        let Some(row) = iter.next() else {
            stack.pop();
            continue;
        };
        let row = row?;
        let name = format!("{prefix}{}", row.get_item("name")?);
        let mut timestamp = row.get_item("mtime")?;
        if timestamp.is_none() {
            timestamp = row.get_item("created")?;
        }
        let mid = row.get_item("media_id")?;
        if mid.is_none() {
            let path = format!("{name}/");
            entries.append((&path, py.None(), timestamp))?;
            let id = row.get_item("id")?.extract::<String>()?;
            if stack
                .iter()
                .any(|(_, _, _, parent)| parent.as_ref() == Some(&id))
            {
                return Err(PyRecursionError::new_err("project folder cycle"));
            }
            let children = children(&id)?.try_iter()?;
            stack.push((children, path, false, Some(id)));
        } else {
            let file = asset(&row, &mid, *strict)?;
            if !file.is_none() {
                entries.append((name, file, timestamp))?;
            }
        }
    }
    Ok(entries)
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(chat_project_fields, m)?)?;
    m.add_function(wrap_pyfunction!(chat_project_card, m)?)?;
    m.add_function(wrap_pyfunction!(chat_project_list, m)?)?;
    m.add_function(wrap_pyfunction!(chat_member_preview, m)?)?;
    m.add_function(wrap_pyfunction!(shared_dialog, m)?)?;
    m.add_function(wrap_pyfunction!(library_text, m)?)?;
    m.add_function(wrap_pyfunction!(library_role_defaults, m)?)?;
    m.add_function(wrap_pyfunction!(library_skill_defaults, m)?)?;
    m.add_function(wrap_pyfunction!(project_file_bindings, m)?)?;
    m.add_function(wrap_pyfunction!(project_trash_bindings, m)?)?;
    m.add_function(wrap_pyfunction!(project_upload_mode, m)?)?;
    m.add_function(wrap_pyfunction!(project_block_action, m)?)?;
    m.add_function(wrap_pyfunction!(project_chat_selection, m)?)?;
    m.add_function(wrap_pyfunction!(project_zip_tree, m)?)?;
    Ok(())
}
