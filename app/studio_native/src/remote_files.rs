//! Ответы файловых операций моста: размеры дерева, загрузка частями и проверка снимка UTF-8.
use crate::events::project_path;
use crate::schema::{at, items, string};
use crate::text::decimal;
use crate::workspace::{count, event_time};
use pyo3::exceptions::{PyOverflowError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{PyBool, PyDict, PyInt, PyList, PySlice, PyString};
use regex::Regex;
use std::sync::LazyLock;
type Value<'py> = Bound<'py, PyAny>;
type Dict<'py> = Bound<'py, PyDict>;

fn invalid() -> PyErr {
    PyValueError::new_err("bridge")
}

fn yes(data: &Value<'_>, field: &str) -> bool {
    at(data, &[field]).is_some_and(|v| v.is(PyBool::new(data.py(), true)))
}

#[pyfunction]
pub fn folder_stats<'py>(data: &Value<'py>, path: &str, max: usize) -> PyResult<Dict<'py>> {
    let py = data.py();
    let rows = at(data, &["items"])
        .and_then(|v| v.cast_into::<PyList>().ok())
        .ok_or_else(invalid)?;
    if rows.is_empty() || rows.len() > 5000 {
        return Err(invalid());
    }
    let mut found = false;
    let mut complete = yes(data, "complete");
    let result = PyList::empty(py);
    let prefix = format!("{path}/");
    for row in rows {
        let name = at(&row, &["path"])
            .filter(|v| project_path(v, max))
            .ok_or_else(invalid)?;
        let s = name.extract::<&str>()?;
        if !path.is_empty() && path != s && !s.starts_with(&prefix) {
            return Err(invalid());
        }
        found |= path == s;
        let done = yes(&row, "complete");
        complete &= done;
        result.append(obj!(py,"path"=>name,"size"=>count(&row,"size").ok_or_else(invalid)?,
            "files"=>count(&row,"files").ok_or_else(invalid)?,"folders"=>count(&row,"folders").ok_or_else(invalid)?,"complete"=>done))?;
    }
    if !found {
        return Err(invalid());
    }
    let skipped = match count(data, "skipped_links") {
        Some(v) => v,
        None => 0i32.into_pyobject(py)?.into_any(),
    };
    Ok(
        obj!(py,"items"=>result,"complete"=>complete,"skipped_links"=>skipped,
        "checked_at"=>at(data,&["checked_at"]).and_then(|v|event_time(&v))),
    )
}

#[pyfunction]
pub fn folder_skills<'py>(
    data: &Value<'py>,
    folders: &Value<'py>,
    limit: usize,
    maximum: isize,
) -> PyResult<Dict<'py>> {
    let py = data.py();
    let result = PyList::empty(py);
    let mut truncated = yes(data, "truncated");
    for row in items(at(data, &["items"])) {
        let Some(name) = at(&row, &["name"]).and_then(string) else {
            continue;
        };
        if name.len() > 64
            || !name
                .as_bytes()
                .first()
                .is_some_and(u8::is_ascii_alphanumeric)
            || !name
                .bytes()
                .all(|c| c.is_ascii_alphanumeric() || matches!(c, b'.' | b'-' | b'_'))
        {
            continue;
        }
        let Some(folder) = at(&row, &["folder"]) else {
            continue;
        };
        if !folders.contains(&folder)? {
            continue;
        }
        if result.len() == limit {
            truncated = true;
            break;
        }
        let desc = match at(&row, &["description"]) {
            Some(s) if s.is_instance_of::<PyString>() => {
                s.get_item(PySlice::new(py, 0, maximum, 1))?
            }
            _ => PyString::new(py, "").into_any(),
        };
        result.append(obj!(py,"name"=>name,"folder"=>folder,"description"=>desc))?;
    }
    Ok(obj!(py,"items"=>result,"truncated"=>truncated))
}

fn hex(s: &str, n: usize) -> bool {
    s.len() == n
        && s.bytes()
            .all(|b| b.is_ascii_digit() || matches!(b, b'a'..=b'f'))
}

#[pyfunction]
pub fn upload_span(token: &str, header: &str, len: u64) -> Option<(u64, u64)> {
    static SPAN: LazyLock<Regex> =
        LazyLock::new(|| Regex::new(r"^bytes (\d{1,10})-(\d{1,10})/(\d{1,10})$").unwrap());
    if !hex(token, 32) || len == 0 {
        return None;
    }
    let span = SPAN.captures(header)?;
    let (offset, end, total) = (decimal(&span[1])?, decimal(&span[2])?, decimal(&span[3])?);
    (offset.checked_add(len)? == end + 1 && end < total && total <= 2 << 30)
        .then_some((offset, total))
}

fn decode<'py>(data: &Value<'py>) -> PyResult<Value<'py>> {
    let py = data.py();
    let options = obj!(py,"strict_mode"=>true);
    py.import("binascii")?
        .getattr("a2b_base64")?
        .call((data,), Some(&options))
        .map_err(|_| invalid())
}

#[pyfunction]
pub fn bridge_bytes<'py>(data: &Value<'py>, limit: usize) -> PyResult<Value<'py>> {
    let text = at(data, &["data"]).ok_or_else(invalid)?;
    if text.is_instance_of::<PyString>() && text.len()? > limit.div_ceil(3) * 4 {
        return Err(PyOverflowError::new_err("size"));
    }
    let raw = decode(&text)?;
    if raw.len()? > limit {
        return Err(PyOverflowError::new_err("size"));
    }
    Ok(raw)
}

#[pyclass]
pub struct TextPreview {
    #[pyo3(get)]
    snapshot: Option<String>,
    #[pyo3(get)]
    offset: usize,
    size: Option<usize>,
    max: usize,
    chunk: usize,
    tail: Vec<u8>,
}

#[pymethods]
impl TextPreview {
    #[new]
    fn new(max: usize, chunk: usize) -> Self {
        Self {
            snapshot: None,
            offset: 0,
            size: None,
            max,
            chunk,
            tail: Vec::new(),
        }
    }

    #[getter]
    fn complete(&self) -> bool {
        self.size == Some(self.offset)
    }

    fn append<'py>(&mut self, part: &Value<'py>) -> PyResult<Value<'py>> {
        let encoded = at(part, &["data"])
            .filter(|v| v.is_instance_of::<PyString>())
            .ok_or_else(invalid)?;
        let snap = at(part, &["snapshot"])
            .and_then(string)
            .ok_or_else(invalid)?;
        let size = at(part, &["size"]).ok_or_else(invalid)?;
        let total = if let Some(n) = self.size {
            if !size.eq(n)? || self.snapshot.as_ref() != Some(&snap) {
                return Err(invalid());
            }
            n
        } else {
            if !size.is_exact_instance_of::<PyInt>() || !hex(&snap, 64) {
                return Err(invalid());
            }
            size.extract::<usize>()
                .ok()
                .filter(|n| *n <= self.max)
                .ok_or_else(invalid)?
        };
        let count = (total - self.offset).min(self.chunk);
        if encoded.len()? != count.div_ceil(3) * 4 {
            return Err(invalid());
        }
        let raw = decode(&encoded)?;
        let bytes = raw.extract::<&[u8]>()?;
        if bytes.len() != count {
            return Err(invalid());
        }
        let end = self.offset + count;
        let mut tail = std::mem::take(&mut self.tail);
        let pending = part
            .py()
            .detach(|| {
                if bytes.contains(&0) {
                    return None;
                }
                let mut start = 0;
                if !tail.is_empty() {
                    while start < bytes.len() && bytes[start] & 0xc0 == 0x80 && tail.len() < 4 {
                        tail.push(bytes[start]);
                        start += 1;
                    }
                    if let Err(e) = std::str::from_utf8(&tail) {
                        return (e.error_len().is_none() && start == bytes.len() && end < total)
                            .then_some(tail);
                    }
                    tail.clear();
                }
                if let Err(e) = std::str::from_utf8(&bytes[start..]) {
                    if e.error_len().is_some() || end == total {
                        return None;
                    }
                    tail.extend_from_slice(&bytes[start + e.valid_up_to()..]);
                }
                Some(tail)
            })
            .ok_or_else(|| PyValueError::new_err("binary"))?;
        self.tail = pending;
        self.offset = end;
        self.snapshot = Some(snap);
        self.size = Some(total);
        Ok(raw)
    }
}
