//! JSON-RPC. Оба обхода используют явный стек, в том числе для structuredContent.
use jiter::{Jiter, JiterError, Peek};
use pyo3::exceptions::{PyRecursionError, PyTypeError, PyValueError};
use pyo3::intern;
use pyo3::prelude::*;
use pyo3::types::PyBytes;
use pyo3::types::{PyBool, PyDict, PyFloat, PyInt, PyIterator, PyList, PySlice, PyString, PyTuple};

enum Parent<'py> {
    Array(Bound<'py, PyList>),
    Object(Bound<'py, PyDict>, Bound<'py, PyString>),
}

fn invalid(_: JiterError) -> PyErr {
    // Не включать в исключение текст, адрес или поля ответа.
    PyValueError::new_err("JSON")
}

#[pyfunction]
pub fn rpc_json<'py>(
    py: Python<'py>,
    data: &[u8],
    max_depth: usize,
) -> PyResult<Bound<'py, PyAny>> {
    parse::<false>(py, data, max_depth)
}

// При проверке табличных правок сохраняем десятичную запись без округления.
// Повтор ключа требует диагностики исходной таблицы с именем поля и номером строки.
#[pyfunction]
pub fn table_json<'py>(py: Python<'py>, text: &str) -> PyResult<Bound<'py, PyAny>> {
    parse::<true>(py, text.as_bytes(), 128)
}

fn parse<'py, const TABLE: bool>(
    py: Python<'py>,
    data: &[u8],
    max_depth: usize,
) -> PyResult<Bound<'py, PyAny>> {
    let mut parser = Jiter::new(data);
    let mut stack = Vec::new();
    'read: loop {
        let mut value = match parser.peek().map_err(invalid)? {
            Peek::Array => {
                let items = PyList::empty(py);
                if parser.known_array().map_err(invalid)?.is_some() {
                    if stack.len() >= max_depth {
                        return Err(PyRecursionError::new_err("JSON"));
                    }
                    stack.push(Parent::Array(items));
                    continue;
                }
                items.into_any()
            }
            Peek::Object => {
                let object = PyDict::new(py);
                if let Some(key) = parser.known_object().map_err(invalid)? {
                    if stack.len() >= max_depth {
                        return Err(PyRecursionError::new_err("JSON"));
                    }
                    stack.push(Parent::Object(object, PyString::new(py, key)));
                    continue;
                }
                object.into_any()
            }
            Peek::String => PyString::new(py, parser.known_str().map_err(invalid)?).into_any(),
            Peek::Null => {
                parser.known_null().map_err(invalid)?;
                py.None().into_bound(py)
            }
            peek @ (Peek::True | Peek::False) => {
                PyBool::new(py, parser.known_bool(peek).map_err(invalid)?)
                    .to_owned()
                    .into_any()
            }
            _ => {
                let raw = parser.next_number_bytes().map_err(invalid)?;
                let text = std::str::from_utf8(raw).map_err(|_| PyValueError::new_err("number"))?;
                // Не теряем точность целых id и не обходим ограничение длины int в CPython.
                if text.contains(['.', 'e', 'E']) {
                    if TABLE {
                        PyString::new(py, text).into_any()
                    } else {
                        let value = text
                            .parse::<f64>()
                            .map_err(|_| PyValueError::new_err("number"))?;
                        PyFloat::new(py, value).into_any()
                    }
                } else if let Ok(value) = text.parse::<i64>() {
                    value.into_pyobject(py)?.into_any()
                } else {
                    py.get_type::<PyInt>().call1((text,))?
                }
            }
        };
        while let Some(parent) = stack.pop() {
            match parent {
                Parent::Array(items) => {
                    items.append(value)?;
                    if parser.array_step().map_err(invalid)?.is_some() {
                        stack.push(Parent::Array(items));
                        continue 'read;
                    }
                    value = items.into_any();
                }
                Parent::Object(object, key) => {
                    if TABLE && object.contains(&key)? {
                        return Err(PyValueError::new_err("duplicate"));
                    }
                    object.set_item(key, value)?;
                    if let Some(next) = parser.next_key().map_err(invalid)? {
                        stack.push(Parent::Object(object, PyString::new(py, next)));
                        continue 'read;
                    }
                    value = object.into_any();
                }
            }
        }
        parser.finish().map_err(invalid)?;
        return Ok(value);
    }
}

struct Frame<'py> {
    iter: Bound<'py, PyIterator>,
    object: bool,
    first: bool,
}

fn scalar(
    out: &mut String,
    item: &Bound<'_, PyAny>,
    key: bool,
    room: usize,
    encode: &Bound<'_, PyAny>,
) -> PyResult<()> {
    let py = item.py();
    if item.is_instance_of::<PyString>() {
        // Обрезаем до экранирования. Одиночные суррогаты тоже должны давать ASCII \uXXXX.
        let end = room.saturating_sub(out.len()).min(item.len()?);
        let prefix = item.get_item(PySlice::new(py, 0, end as isize, 1))?;
        out.push_str(encode.call1((prefix,))?.extract::<&str>()?);
        return Ok(());
    }
    if key {
        out.push('"');
    }
    if item.is_none() {
        out.push_str("null");
    } else if let Ok(v) = item.cast::<PyBool>() {
        out.push_str(if v.is_true() { "true" } else { "false" });
    } else if item.is_instance_of::<PyInt>() {
        out.push_str(
            py.get_type::<PyInt>()
                .call_method1(intern!(py, "__repr__"), (item,))?
                .extract::<&str>()?,
        );
    } else if let Ok(v) = item.cast::<PyFloat>() {
        let n = v.value();
        if n.is_nan() {
            out.push_str("NaN");
        } else if n.is_infinite() {
            out.push_str(if n < 0.0 { "-Infinity" } else { "Infinity" });
        } else {
            out.push_str(
                py.get_type::<PyFloat>()
                    .call_method1(intern!(py, "__repr__"), (item,))?
                    .extract::<&str>()?,
            );
        }
    } else {
        return Err(PyTypeError::new_err("JSON"));
    }
    if key {
        out.push('"');
    }
    Ok(())
}

#[pyfunction]
pub fn json_head<'py>(py: Python<'py>, value: Bound<'py, PyAny>, room: usize) -> PyResult<String> {
    let encode = py
        .import("json.encoder")?
        .getattr("encode_basestring_ascii")?;
    let mut stack = Vec::new();
    let mut pending = Some(value);
    let mut out = String::new();
    while out.len() < room {
        if let Some(item) = pending.take() {
            let object = item.is_instance_of::<PyDict>();
            if object || item.is_instance_of::<PyList>() || item.is_instance_of::<PyTuple>() {
                out.push(if object { '{' } else { '[' });
                let iter = if object {
                    item.call_method0(intern!(py, "items"))?.try_iter()?
                } else {
                    item.try_iter()?
                };
                stack.push(Frame {
                    iter,
                    object,
                    first: true,
                });
            } else {
                scalar(&mut out, &item, false, room, &encode)?;
            }
            continue;
        }
        let Some(frame) = stack.last_mut() else {
            break;
        };
        let Some(item) = frame.iter.next().transpose()? else {
            out.push(if frame.object { '}' } else { ']' });
            stack.pop();
            continue;
        };
        if !frame.first {
            out.push_str(", ");
        }
        frame.first = false;
        if frame.object {
            scalar(&mut out, &item.get_item(0)?, true, room, &encode)?;
            out.push_str(": ");
            pending = Some(item.get_item(1)?);
        } else {
            pending = Some(item);
        }
    }
    out.truncate(room);
    Ok(out)
}

// По одному экземпляру на запрос. До завершения события данные остаются байтами:
// граница сетевых пакетов может разделять как CRLF, так и символ UTF-8.
#[pyclass]
#[derive(Default)]
pub struct Events {
    line: Vec<u8>,
    data: Vec<u8>,
    has_data: bool,
    cr: bool,
}

#[pymethods]
impl Events {
    #[new]
    fn new() -> Self {
        Self::default()
    }

    pub(super) fn feed<'py>(&mut self, py: Python<'py>, chunk: &[u8]) -> Vec<Bound<'py, PyBytes>> {
        let mut events = Vec::new();
        let mut start = 0;
        for end in memchr::memchr2_iter(b'\r', b'\n', chunk) {
            if self.cr && start == end && chunk[end] == b'\n' {
                self.cr = false;
                start = end + 1;
                continue;
            }
            self.line.extend_from_slice(&chunk[start..end]);
            self.cr = chunk[end] == b'\r';
            start = end + 1;
            if self.line.is_empty() {
                if !self.data.is_empty() {
                    events.push(PyBytes::new(py, &self.data));
                    self.data.clear();
                }
                self.has_data = false;
            } else if let Some(raw) = self.line.strip_prefix(b"data:") {
                if self.has_data {
                    self.data.push(b'\n');
                }
                self.has_data = true;
                let spaces = raw.iter().take_while(|&&b| b == b' ').count();
                self.data.extend_from_slice(&raw[spaces..]);
            }
            self.line.clear();
        }
        if start < chunk.len() {
            self.line.extend_from_slice(&chunk[start..]);
            self.cr = false;
        }
        events
    }
}
