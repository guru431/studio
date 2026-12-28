//! Пути и свойства WebDAV. Из href извлекаются только компоненты пути.
use crate::text::{space, trim};
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PyString, PyTuple};
use std::fmt::Write;

type Value<'py> = Bound<'py, PyAny>;
type Dict<'py> = Bound<'py, PyDict>;

fn valid(name: &str) -> bool {
    !matches!(name, "" | "." | "..")
        && name.len() <= 255
        && !name
            .bytes()
            .any(|b| matches!(b, 0..=31 | 127 | b'/' | b'\\'))
}

#[pyfunction]
pub fn disk_parts<'py>(
    py: Python<'py>,
    path: &str,
    empty: bool,
    max: usize,
) -> PyResult<Option<Bound<'py, PyTuple>>> {
    if empty && path.is_empty() {
        return Ok(Some(PyTuple::empty(py)));
    }
    if path.len() > max || !path.split('/').all(valid) {
        return Ok(None);
    }
    Ok(Some(PyTuple::new(py, path.split('/').collect::<Vec<_>>())?))
}

#[pyfunction]
pub fn disk_child<'py>(
    py: Python<'py>,
    mut parent: Vec<String>,
    name: String,
    max: usize,
) -> PyResult<Option<Bound<'py, PyTuple>>> {
    if !valid(&name) {
        return Ok(None);
    }
    parent.push(name);
    disk_parts(py, &parent.join("/"), false, max)
}

#[pyfunction]
pub fn disk_url(parts: Vec<String>, folder: bool) -> String {
    let mut out = String::new();
    for part in &parts {
        out.push('/');
        for b in part.bytes() {
            if b.is_ascii_alphanumeric() || matches!(b, b'-' | b'_' | b'.' | b'~') {
                out.push(b as char);
            } else {
                write!(out, "%{b:02X}").unwrap();
            }
        }
    }
    if parts.is_empty() || folder {
        out.push('/');
    }
    out
}

pub(super) fn decode(name: &str) -> Option<String> {
    let mut input = name.as_bytes();
    let mut bytes = Vec::with_capacity(input.len());
    while let Some((&b, rest)) = input.split_first() {
        input = rest;
        if b == b'%' && input.len() >= 2 && input[..2].iter().all(u8::is_ascii_hexdigit) {
            let digits = std::str::from_utf8(&input[..2]).unwrap();
            bytes.push(u8::from_str_radix(digits, 16).unwrap());
            input = &input[2..];
            continue;
        }
        bytes.push(b);
    }
    String::from_utf8(bytes).ok()
}

fn components(path: &str) -> Option<Vec<String>> {
    if path == "/" {
        return Some(Vec::new());
    }
    let s = path.strip_prefix('/')?;
    s.strip_suffix('/')
        .unwrap_or(s)
        .split('/')
        // В href закодированный слеш не должен разделять компоненты пути.
        .map(|component| decode(component).filter(|s| valid(s)))
        .collect()
}

#[pyfunction]
pub fn dav_resources<'py>(tree: &Value<'py>) -> PyResult<Bound<'py, PyList>> {
    let py = tree.py();
    let split = py.import("urllib.parse")?.getattr("urlsplit")?;
    let result = PyList::empty(py);
    for item in tree
        .call_method1("findall", ("{DAV:}response",))?
        .try_iter()?
    {
        let item = item?;
        let href = item.call_method1("findtext", ("{DAV:}href", ""))?;
        let url = match split.call1((trim(href.extract()?),)) {
            Ok(url) => url,
            Err(e) if e.is_instance_of::<PyValueError>(py) => continue,
            Err(e) => return Err(e),
        };
        let Some(parts) = components(url.getattr("path")?.extract()?) else {
            continue;
        };
        let props = PyDict::new(py);
        for stat in item
            .call_method1("findall", ("{DAV:}propstat",))?
            .try_iter()?
        {
            let stat = stat?;
            let status = stat.call_method1("findtext", ("{DAV:}status", ""))?;
            let Some(code) = status
                .extract::<&str>()?
                .split(space)
                .filter(|s| !s.is_empty())
                .nth(1)
            else {
                continue;
            };
            if code.len() != 3 || !code.bytes().all(|b| b.is_ascii_digit()) {
                continue;
            }
            let n = code.parse::<u16>().unwrap();
            if !(100..600).contains(&n) {
                continue;
            }
            for value in stat
                .call_method1("findall", ("{DAV:}prop/*",))?
                .try_iter()?
            {
                let value = value?;
                props.set_item(value.getattr("tag")?, (n, value))?;
            }
        }
        result.append((PyTuple::new(py, parts)?, props))?;
    }
    Ok(result)
}

fn property<'py>(props: &Dict<'py>, name: &str) -> PyResult<Option<Value<'py>>> {
    if let Some(pair) = props.get_item(name)? {
        if pair.get_item(0)?.eq(200)? {
            return Ok(Some(pair.get_item(1)?));
        }
    }
    Ok(None)
}

#[pyfunction]
pub fn dav_kind(props: &Dict<'_>) -> PyResult<Option<&'static str>> {
    let Some(value) = property(props, "{DAV:}resourcetype")? else {
        return Ok(None);
    };
    Ok(Some(
        if value.call_method1("find", ("{DAV:}collection",))?.is_none() {
            "file"
        } else {
            "folder"
        },
    ))
}

#[pyfunction]
pub fn dav_text(props: &Dict<'_>, name: &str) -> PyResult<String> {
    let Some(value) = property(props, name)? else {
        return Ok(String::new());
    };
    let text = value.getattr("text")?;
    Ok(if text.is_none() {
        String::new()
    } else {
        trim(text.extract()?).to_owned()
    })
}

#[pyfunction]
pub fn dav_listing<'py>(resources: &Dict<'py>, parent: Vec<String>) -> PyResult<Dict<'py>> {
    let py = resources.py();
    let mut rows = Vec::new();
    for (parts, props) in resources {
        let path = parts.extract::<Vec<String>>()?;
        let Some((name, dir)) = path.split_last() else {
            continue;
        };
        if dir != parent {
            continue;
        }
        let props = props.cast::<PyDict>()?;
        let Some(kind) = dav_kind(props)? else {
            continue;
        };
        let length = dav_text(props, "{DAV:}getcontentlength")?;
        let size =
            if kind == "file" && length.len() <= 16 && length.bytes().all(|b| b.is_ascii_digit()) {
                length.parse::<u64>().ok()
            } else {
                None
            };
        let modified = dav_text(props, "{DAV:}getlastmodified")?;
        let key = PyString::new(py, name)
            .call_method0("casefold")?
            .extract::<String>()?;
        rows.push((
            (kind != "folder", key),
            obj!(py,"name"=>name,"kind"=>kind,"modified"=>modified,"size"=>size),
        ));
    }
    rows.sort_by(|a, b| a.0.cmp(&b.0));
    let items = PyList::empty(py);
    let folders = PyList::empty(py);
    for ((file, _), item) in rows {
        if !file {
            folders.append(item.get_item("name")?)?;
        }
        items.append(item)?;
    }
    Ok(obj!(py,"folders"=>folders,"items"=>items))
}
