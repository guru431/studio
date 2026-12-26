//! Представление каталогов «Моих файлов» после выбора разрешённого источника.
use crate::{
    computers::flag,
    schema::{at, items},
    text::space,
};
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyFloat, PyInt, PyList, PyString};
type Value<'py> = Bound<'py, PyAny>;
type Dict<'py> = Bound<'py, PyDict>;

fn printable<'a>(v: &'a Value<'_>, limit: usize) -> Option<&'a str> {
    let s = v.extract::<&str>().ok()?;
    (s.chars().count() <= limit && v.call_method0("isprintable").ok()?.is_truthy().ok()?)
        .then_some(s)
}

#[pyfunction]
pub fn storage_path(value: &Value<'_>, root: bool, limit: usize) -> PyResult<String> {
    let bad = || PyValueError::new_err("path");
    let path = printable(value, limit)
        .filter(|s| !s.contains('\\'))
        .ok_or_else(bad)?;
    let parts: Vec<_> = path
        .split('/')
        .filter(|s| !matches!(*s, "" | "."))
        .collect();
    if parts.contains(&"..") || parts.is_empty() && !root {
        return Err(bad());
    }
    Ok(parts.join("/"))
}

#[pyfunction]
pub fn storage_name<'py>(value: &Value<'py>, limit: usize) -> Option<Value<'py>> {
    printable(value, limit)
        .filter(|s| !s.is_empty() && !s.contains('/'))
        .map(|_| value.clone())
}

fn size<'py>(v: Option<Value<'py>>) -> Option<Value<'py>> {
    v.filter(|n| n.is_exact_instance_of::<PyInt>() && n.ge(0).unwrap_or(false))
}

#[pyfunction]
pub fn storage_size<'py>(value: &Value<'py>) -> PyResult<Value<'py>> {
    Ok(size(Some(value.clone())).unwrap_or(0i32.into_pyobject(value.py())?.into_any()))
}

#[pyfunction]
pub fn file_timestamp<'py>(value: &Value<'py>) -> Option<Value<'py>> {
    ((value.is_exact_instance_of::<PyInt>() || value.is_exact_instance_of::<PyFloat>())
        && value
            .extract::<f64>()
            .is_ok_and(|t| t.abs() <= 8_640_000_000_000.))
    .then(|| value.clone())
}

#[pyfunction]
pub fn storage_entry<'py>(entry: &Value<'py>, name: &Value<'py>) -> PyResult<Dict<'py>> {
    let py = entry.py();
    let folder = flag(entry, "dir");
    let time = |k: &str| at(entry, &[k]).as_ref().and_then(file_timestamp);
    let out = obj!(py, "name" => name, "dir" => folder,
        "size" => size(at(entry, &["size"])).unwrap_or(0i32.into_pyobject(py)?.into_any()),
        "mtime" => time("mtime").filter(|v|v.ge(0).unwrap_or(false)));
    if let Some(created) = time("created") {
        out.set_item("created", created)?;
    }
    if folder {
        for k in ["files", "folders"] {
            if let Some(v) = size(at(entry, &[k])) {
                out.set_item(k, v)?;
            }
        }
    } else if entry.contains("expires_at")? {
        out.set_item("expires_at", time("expires_at"))?;
    }
    Ok(out)
}

#[pyfunction]
pub fn storage_listing<'py>(
    reply: &Value<'py>,
    path: &str,
    limit: usize,
    maximum: usize,
) -> PyResult<Dict<'py>> {
    let py = reply.py();
    let entries = PyList::empty(py);
    for row in items(at(reply, &["entries"])) {
        if let Some(name) = at(&row, &["name"]).and_then(|v| storage_name(&v, limit)) {
            entries.append(storage_entry(&row, &name)?)?;
            if entries.len() >= maximum {
                break;
            }
        }
    }
    let out = obj!(py, "path" => path,
        "total_bytes" => size(at(reply, &["total_bytes"])).unwrap_or(0i32.into_pyobject(py)?.into_any()),
        "entries" => entries);
    if flag(reply, "zip_exclude") {
        out.set_item("zip_exclude", true)?;
    }
    Ok(out)
}

#[pyfunction]
pub fn preview_kind(path: &str, media: &Dict<'_>, text: &Value<'_>) -> PyResult<String> {
    let name = path.rsplit('/').next().unwrap_or_default();
    let suffix = format!(
        ".{}",
        name.rsplit_once('.')
            .map(|(_, ext)| ext)
            .unwrap_or_default()
            .to_lowercase()
    );
    if let Some(mime) = media.get_item(&suffix)? {
        return mime.extract();
    }
    Ok(if suffix == ".pdf" {
        "pdf"
    } else if text.contains(&suffix)? {
        "text"
    } else {
        ""
    }
    .into())
}

#[pyfunction]
pub fn local_kind(name: &str, mime: &str, media: &Dict<'_>, text: &Value<'_>) -> PyResult<String> {
    if media.values().contains(mime)? {
        return Ok(mime.into());
    }
    let kind = preview_kind(name, media, text)?;
    Ok(if matches!(kind.as_str(), "pdf" | "text") || kind == mime {
        kind
    } else {
        String::new()
    })
}

#[pyfunction]
pub fn stored_preview_kind(
    name: &str,
    mime: &str,
    media: &Dict<'_>,
    text: &Value<'_>,
) -> PyResult<String> {
    if matches!(
        mime,
        "text/plain" | "text/html" | "image/svg+xml" | "application/octet-stream"
    ) {
        let name = name.to_lowercase();
        if name.ends_with(".html") || name.ends_with(".htm") {
            return Ok("html".into());
        }
        if name.ends_with(".svg") {
            return Ok("svg".into());
        }
    }
    let kind = local_kind(name, mime, media, text)?;
    Ok(if kind.is_empty() && mime == "text/plain" {
        "text".into()
    } else {
        kind
    })
}

#[pyfunction]
pub fn local_files<'py>(
    rows: &Bound<'py, PyList>,
    route: Option<&str>,
    maximum: usize,
    speech_title: usize,
    media: &Dict<'py>,
    text: &Value<'py>,
) -> PyResult<Dict<'py>> {
    let py = rows.py();
    let entries = PyList::empty(py);
    for row in rows.iter().take(maximum) {
        let id = row.get_item("id")?;
        let source = format!("/api/media/{id}");
        let name = row.get_item("download_name")?;
        let section = row.get_item("section")?;
        let mut title = row.get_item("title")?;
        if title.is_truthy()? && section.eq("speech")? {
            let head: String = title
                .extract::<&str>()?
                .chars()
                .take(speech_title)
                .collect();
            let mut prefix = head
                .split(space)
                .filter(|s| !s.is_empty())
                .collect::<Vec<_>>()
                .join(" ");
            if !prefix.is_empty() && title.len()? > speech_title {
                prefix.push('…');
            }
            title = PyString::new(py, &prefix).into_any();
        }
        let kind = local_kind(
            name.extract()?,
            row.get_item("mime")?.extract()?,
            media,
            text,
        )?;
        let url = if matches!(kind.as_str(), "pdf" | "text") {
            format!("/api/my-files/0/preview/{id}")
        } else {
            source.clone()
        };
        let preview = if kind.is_empty() {
            None
        } else {
            Some(obj!(py, "url" => url, "kind" => kind))
        };
        let stamp = row.get_item("created")?;
        let item = obj!(py, "id" => id, "name" => name, "dir" => false,
            "size" => row.get_item("size")?, "section" => section,
            "created" => &stamp, "mtime" => &stamp, "download" => format!("{source}?download=1"),
            "preview" => preview);
        if title.is_truthy()? {
            item.set_item("title", title)?;
        }
        if row.get_item("protected")?.is_truthy()? {
            item.set_item("protected", true)?;
        }
        if let Some(route) = route.filter(|s| !s.is_empty()) {
            let urls = PyList::empty(py);
            let quote = py.import("urllib.parse")?.getattr("quote")?;
            for key in py
                .import("json")?
                .call_method1("loads", (row.get_item("delete_ids")?,))?
                .try_iter()?
            {
                let segment = quote.call1((key?, ""))?;
                urls.append(format!("/api/{route}/{segment}"))?;
            }
            if !urls.is_empty() {
                item.set_item("delete_urls", urls)?;
            }
        }
        entries.append(item)?;
    }
    let next = if maximum > 0 && rows.len() > maximum {
        Some(rows.get_item(maximum - 1)?.get_item("id")?)
    } else {
        None
    };
    Ok(obj!(py, "path" => "", "entries" => entries, "next" => next))
}
