//! Загрузки, поиск, корзина и состав ZIP проектов. В видимые группы попадают только проверенные сервером файлы.
use crate::archive::ArchiveNames;
use crate::project_tree::project_name;
use crate::storage::{file_timestamp, preview_kind, stored_preview_kind};
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PyString};
use regex::Regex;
use std::collections::HashSet;
use std::sync::LazyLock;

type Value<'py> = Bound<'py, PyAny>;
type Dict<'py> = Bound<'py, PyDict>;
type List<'py> = Bound<'py, PyList>;

#[pyfunction]
pub fn project_file_kind(
    name: &str,
    mime: &Value<'_>,
    office: &Value<'_>,
    media: &Dict<'_>,
    text: &Value<'_>,
) -> PyResult<String> {
    let suffix = name
        .rsplit_once('.')
        .map(|(_, ext)| ext.to_lowercase())
        .unwrap_or_default();
    if office.contains(format!(".{suffix}"))? {
        return Ok("office".into());
    }
    if matches!(suffix.as_str(), "markdown" | "mdown") {
        return Ok("text".into());
    }
    stored_preview_kind(name, mime.extract()?, media, text)
}

#[pyfunction]
pub fn project_breadcrumb<'py>(
    row: &Value<'py>,
    pid: &Value<'py>,
    entry: &Value<'py>,
) -> PyResult<Dict<'py>> {
    let py = row.py();
    let mut path = Vec::new();
    let mut labels = Vec::new();
    let mut current = row.clone();
    while !current.is_none() {
        path.push(current.get_item("id")?.extract::<String>()?);
        labels.push(current.get_item("name")?.extract::<String>()?);
        let parent = current.get_item("parent_id")?;
        if !parent.is_truthy()? {
            break;
        }
        current = entry.call1((pid, parent))?;
    }
    path.reverse();
    labels.reverse();
    Ok(obj!(py, "path" => path.join("/"), "label" => labels.join("/")))
}

#[pyfunction]
pub fn project_chat_matches<'py>(
    items: &List<'py>,
    rows: &Value<'py>,
    query: &str,
    visible: &Value<'py>,
    folder: &str,
    page: usize,
) -> PyResult<()> {
    for row in rows.try_iter()? {
        let row = row?;
        let name = row.get_item("download_name")?;
        if name.call_method0("casefold")?.contains(query)? {
            let id = row.get_item("id")?;
            if visible
                .call1((row.get_item("user_id")?, &id))?
                .is_truthy()?
            {
                let path = format!("{folder}/chat-{}", id.extract::<&str>()?);
                items.append(obj!(row.py(), "path" => path, "label" => name))?;
            }
        }
        if items.len() > page {
            break;
        }
    }
    Ok(())
}

#[pyfunction]
pub fn project_search_page<'py>(
    items: &List<'py>,
    page: usize,
    counters: &Dict<'py>,
) -> PyResult<Dict<'py>> {
    let complete = !counters.as_any().get_item("pending")?.is_truthy()?
        && !counters.as_any().get_item("failed")?.is_truthy()?;
    let out = obj!(items.py(), "items" => items.get_slice(0,page), "more" => items.len()>page, "complete" => complete);
    if counters.iter().any(|(_, v)| v.is_truthy().unwrap_or(false)) {
        out.set_item("index", counters)?;
    }
    Ok(out)
}

#[pyfunction]
pub fn project_chat_folder(entries: &List<'_>, rows: &Value<'_>, folder: &str) -> PyResult<()> {
    let mut count = 0usize;
    let mut size = 0u128;
    for row in rows.try_iter()? {
        size += row?.get_item("size")?.extract::<u64>()? as u128;
        count += 1;
    }
    if count > 0 {
        entries.insert(
            0,
            obj!(entries.py(), "id" => folder, "dir" => true, "from_chat" => true,
            "size" => size, "files" => count, "folders" => 0),
        )?;
    }
    Ok(())
}

fn hex(value: &str, length: usize) -> bool {
    value.len() == length && value.bytes().all(|c| matches!(c,b'0'..=b'9'|b'a'..=b'f'))
}

#[pyfunction]
pub fn project_block(
    header: &str,
    root: &str,
    maximum: u64,
    block: u64,
) -> Option<(u64, u64, u64)> {
    static RANGE: LazyLock<Regex> =
        LazyLock::new(|| Regex::new(r"^bytes ([0-9]{1,10})-([0-9]{1,10})/([0-9]{1,10})$").unwrap());
    if !hex(root, 64) || block == 0 {
        return None;
    }
    let captures = RANGE.captures(header)?;
    let start = captures[1].parse::<u64>().ok()?;
    let end = captures[2].parse::<u64>().ok()?;
    let size = captures[3].parse::<u64>().ok()?;
    (start <= end
        && end < size
        && size <= maximum
        && start % block == 0
        && end + 1 == start.saturating_add(block).min(size))
    .then_some((start, end, size))
}

#[pyfunction]
pub fn project_upload_headers<'py>(
    name: &str,
    length: &str,
    raw_mtime: &str,
    maximum: u64,
    media: &Dict<'py>,
    text: &Value<'py>,
) -> PyResult<Option<(String, Option<Value<'py>>)>> {
    if !length.is_empty()
        && length.bytes().all(|b| b.is_ascii_digit())
        && (length.len() > 10 || length.parse::<u64>().is_ok_and(|n| n > maximum))
    {
        return Ok(None);
    }
    let kind = preview_kind(name, media, text)?;
    let mime = if media.values().contains(&kind)? {
        kind
    } else {
        "application/octet-stream".to_owned()
    };
    let digits = raw_mtime.strip_prefix('-').unwrap_or(raw_mtime);
    let time = if (1..=16).contains(&digits.len()) && digits.bytes().all(|b| b.is_ascii_digit()) {
        let ms = raw_mtime.parse::<i64>().unwrap();
        file_timestamp(&(ms as f64 / 1000.).into_pyobject(media.py())?.into_any())
    } else {
        None
    };
    Ok(Some((mime, time)))
}

#[pyfunction]
pub fn project_selection(
    ids: &Value<'_>,
    maximum: usize,
    chat: bool,
) -> PyResult<Option<Vec<String>>> {
    if !chat && ids.len()? > maximum {
        return Ok(None);
    }
    let mut seen = HashSet::new();
    let mut order = Vec::new();
    for id in ids.try_iter()? {
        let Ok(id) = id?.extract::<String>() else {
            return Ok(None);
        };
        let value = if chat {
            id.strip_prefix("chat-").unwrap_or_default()
        } else {
            &id
        };
        if !hex(value, 32) {
            return Ok(None);
        }
        if seen.insert(id.clone()) {
            if order.len() >= maximum {
                return Ok(None);
            }
            order.push(id);
        }
    }
    Ok((!order.is_empty()).then_some(order))
}

#[pyfunction]
pub fn project_trash_groups<'py>(rows: &Value<'py>) -> PyResult<List<'py>> {
    let py = rows.py();
    let groups = PyDict::new(py);
    let out = PyList::empty(py);
    for row in rows.try_iter()? {
        let row = row?;
        let key = row.get_item("root_id")?;
        if let Some(group) = groups.get_item(&key)? {
            group.cast::<PyList>()?.append(row)?;
        } else {
            let group = PyList::empty(py);
            if row.get_item("id")?.eq(&key)? {
                out.append(&group)?;
            }
            group.append(row)?;
            groups.set_item(key, group)?;
        }
    }
    Ok(out)
}

#[pyfunction]
pub fn project_trash_cards<'py>(groups: &Value<'py>) -> PyResult<Dict<'py>> {
    let py = groups.py();
    let items = PyList::empty(py);
    for group in groups.try_iter()? {
        let group = group?;
        let root = group.get_item(0)?;
        let mut files = 0usize;
        let mut bytes = 0u128;
        for row in group.try_iter()? {
            let row = row?;
            files += usize::from(row.get_item("media_id")?.is_truthy()?);
            bytes += row
                .get_item("size")?
                .extract::<Option<u64>>()?
                .unwrap_or_default() as u128;
        }
        items.append(
            obj!(py,"id"=>root.get_item("id")?,"name"=>root.get_item("name")?,
            "deleted"=>root.get_item("deleted")?,"files"=>files,"bytes"=>bytes),
        )?;
    }
    Ok(obj!(py,"items"=>items))
}

#[pyfunction]
pub fn project_archive_names(
    entries: &List<'_>,
    rows: &Value<'_>,
    root: bool,
    limit: usize,
) -> PyResult<Vec<String>> {
    let py = entries.py();
    let mut folder = String::new();
    if root {
        let mut names = HashSet::new();
        for entry in entries {
            let name = entry.get_item(0)?;
            let component = name
                .extract::<&str>()?
                .split('/')
                .next()
                .unwrap_or_default();
            names.insert(
                PyString::new(py, component)
                    .call_method0("casefold")?
                    .extract::<String>()?,
            );
        }
        folder.push_str("Файлы диалогов");
        while names.contains(&folder.to_lowercase()) {
            folder.push('_');
        }
        folder.push('/');
    }
    let normalize = py.import("unicodedata")?.getattr("normalize")?;
    let mut seen = ArchiveNames::default();
    let mut out = Vec::new();
    for row in rows.try_iter()? {
        let name = normalize.call1(("NFC", row?.get_item("download_name")?))?;
        let safe = project_name(name.extract()?, limit, true).unwrap_or_default();
        out.push(format!("{folder}{}", seen.media(&safe)));
    }
    Ok(out)
}
