//! Чтение и запись JSON. Подписи зеркал используют сортировку ключей.
use pyo3::exceptions::{PyRecursionError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{PyBool, PyBytes, PyDict, PyFloat, PyInt, PyList, PyString, PyTuple};
use sha2::{Digest, Sha256};
use std::fmt::Write;

type Value<'py> = Bound<'py, PyAny>;

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(bridge_json_bytes, m)?)?;
    m.add_function(wrap_pyfunction!(bridge_socket_text, m)?)?;
    m.add_function(wrap_pyfunction!(mirror_json, m)?)?;
    m.add_function(wrap_pyfunction!(mirror_digest, m)?)?;
    m.add_function(wrap_pyfunction!(json_encode, m)?)?;
    m.add_function(wrap_pyfunction!(json_decode, m)?)?;
    m.add_function(wrap_pyfunction!(json_bytes, m)?)?;
    m.add_function(wrap_pyfunction!(json_utf8_size, m)?)?;
    Ok(())
}

pub(super) fn decode_str<'py>(py: Python<'py>, text: &str) -> PyResult<Value<'py>> {
    if let Some(value) = parsed(py, text.as_bytes())? {
        return Ok(value);
    }
    py.import("json")?.call_method1("loads", (text,))
}

// Итеративный разбор, общий с MCP. Глубокие структуры обрабатывает CPython
// с его ограничением стека и исключением RecursionError.
fn parsed<'py>(py: Python<'py>, raw: &[u8]) -> PyResult<Option<Value<'py>>> {
    match crate::mcp::rpc_json(py, raw, 128) {
        Err(e)
            if e.is_instance_of::<PyValueError>(py) || e.is_instance_of::<PyRecursionError>(py) =>
        {
            Ok(None)
        }
        other => other.map(Some),
    }
}

#[pyfunction]
pub(super) fn json_decode<'py>(data: &Value<'py>) -> PyResult<Value<'py>> {
    let py = data.py();
    let bytes = if let Ok(text) = data.cast_exact::<PyString>() {
        text.to_str().ok().map(str::as_bytes)
    } else {
        data.cast_exact::<PyBytes>().ok().map(|b| b.as_bytes())
    };
    if let Some(raw) = bytes {
        if let Some(value) = parsed(py, raw)? {
            return Ok(value);
        }
    }
    // Сохраняем JSONDecodeError с позицией, BOM, UTF-16/32, NaN и одиночные суррогаты.
    py.import("json")?.call_method1("loads", (data,))
}

#[derive(Clone, Copy)]
struct Format {
    ascii: bool,
    compact: bool,
    sorted: bool,
    indent: Option<usize>,
}

impl Format {
    const EVENT: Self = Self {
        ascii: true,
        compact: false,
        sorted: false,
        indent: None,
    };
    const HTTP: Self = Self {
        compact: true,
        ..Self::EVENT
    };
    const SOCKET: Self = Self {
        ascii: false,
        ..Self::EVENT
    };
    const MIRROR: Self = Self {
        sorted: true,
        ..Self::HTTP
    };

    fn line(self, out: &mut String, depth: u8) {
        if let Some(width) = self.indent {
            out.push('\n');
            out.extend(std::iter::repeat_n(' ', width * usize::from(depth)));
        }
    }

    fn item(self, out: &mut String, first: bool, depth: u8) {
        if !first {
            out.push(',');
            if !self.compact && self.indent.is_none() {
                out.push(' ');
            }
        }
        self.line(out, depth + 1);
    }

    fn string(self, out: &mut String, text: &str) {
        if text.len() >= 65536 {
            out.reserve(text.len() + 16);
        }
        out.push('"');
        let ascii = self.ascii;
        let mut start = 0;
        // Большую строку Base64 достаточно скопировать целиком. В escape попадают только
        // управляющие символы, обратная косая черта, кавычки и не-ASCII в ответе браузеру.
        let bytes = text.as_bytes();
        while start < bytes.len() {
            let at = bytes[start..]
                .iter()
                .position(|&b| b < 32 || b == b'"' || b == b'\\' || (ascii && b >= 127));
            let Some(at) = at else {
                out.push_str(&text[start..]);
                break;
            };
            let pos = start + at;
            out.push_str(&text[start..pos]);
            start = pos + 1;
            match bytes[pos] {
                b'"' => out.push_str("\\\""),
                b'\\' => out.push_str("\\\\"),
                b'\n' => out.push_str("\\n"),
                b'\r' => out.push_str("\\r"),
                b'\t' => out.push_str("\\t"),
                8 => out.push_str("\\b"),
                12 => out.push_str("\\f"),
                _ => {
                    let c = text[pos..].chars().next().unwrap();
                    start = pos + c.len_utf8();
                    for &unit in c.encode_utf16(&mut [0; 2]).iter() {
                        const HEX: &[u8; 16] = b"0123456789abcdef";
                        out.push_str("\\u");
                        for shift in [12, 8, 4, 0] {
                            out.push(HEX[((unit >> shift) & 15) as usize] as char);
                        }
                    }
                }
            }
        }
        out.push('"');
    }

    fn sequence<'py>(
        self,
        out: &mut String,
        seq: impl Iterator<Item = Value<'py>>,
        depth: u8,
    ) -> Option<()> {
        out.push('[');
        let mut first = true;
        for item in seq {
            self.item(out, first, depth);
            first = false;
            self.write(out, &item, depth + 1)?;
        }
        if !first {
            self.line(out, depth);
        }
        out.push(']');
        Some(())
    }

    // Не погружаемся в произвольно глубокий объект или цикл в стеке Rust.
    // Нестандартные ключи, суррогаты и подклассы оставляем кодировщику Python.
    fn write(self, out: &mut String, obj: &Value<'_>, depth: u8) -> Option<()> {
        if depth >= 32 {
            return None;
        }
        if obj.is_none() {
            out.push_str("null");
        } else if obj.is_exact_instance_of::<PyBool>() {
            out.push_str(if obj.is(PyBool::new(obj.py(), true)) {
                "true"
            } else {
                "false"
            });
        } else if obj.is_exact_instance_of::<PyString>() {
            self.string(out, obj.extract::<&str>().ok()?);
        } else if obj.is_exact_instance_of::<PyInt>() {
            if let Ok(number) = obj.extract::<i64>() {
                write!(out, "{number}").ok()?;
            } else {
                // Десятичная запись произвольной точности с лимитом CPython.
                out.push_str(obj.repr().ok()?.to_str().ok()?);
            }
        } else if obj.is_exact_instance_of::<PyFloat>() {
            if !obj.extract::<f64>().ok()?.is_finite() {
                return None;
            }
            // Сохраняем вид экспоненты и отрицательного нуля CPython.
            out.push_str(obj.repr().ok()?.to_str().ok()?);
        } else if let Ok(row) = obj.cast_exact::<PyDict>() {
            out.push('{');
            if self.sorted {
                // Порядок UTF-8 совпадает с лексикографическим порядком скалярных значений Python.
                let mut entries = Vec::with_capacity(row.len());
                for (key, value) in row {
                    entries.push((
                        key.cast_exact::<PyString>().ok()?.to_str().ok()?.to_owned(),
                        value,
                    ));
                }
                entries.sort_unstable_by(|a, b| a.0.cmp(&b.0));
                for (i, (key, value)) in entries.into_iter().enumerate() {
                    self.item(out, i == 0, depth);
                    self.string(out, &key);
                    out.push_str(if self.compact { ":" } else { ": " });
                    self.write(out, &value, depth + 1)?;
                }
            } else {
                for (i, (key, value)) in row.iter().enumerate() {
                    self.item(out, i == 0, depth);
                    self.string(out, key.cast_exact::<PyString>().ok()?.to_str().ok()?);
                    out.push_str(if self.compact { ":" } else { ": " });
                    self.write(out, &value, depth + 1)?;
                }
            }
            if !row.is_empty() {
                self.line(out, depth);
            }
            out.push('}');
        } else if let Ok(seq) = obj.cast_exact::<PyList>() {
            self.sequence(out, seq.iter(), depth)?;
        } else if let Ok(seq) = obj.cast_exact::<PyTuple>() {
            self.sequence(out, seq.iter(), depth)?;
        } else {
            return None;
        }
        Some(())
    }

    fn encode(self, value: &Value<'_>) -> Option<String> {
        let mut out = String::new();
        self.write(&mut out, value, 0)?;
        Some(out)
    }
}

// Пропускаем через стандартный кодировщик только значения и параметры вне форматов сервера.
#[pyfunction(signature=(value, *, ensure_ascii=true, allow_nan=true, sort_keys=false, separators=None, indent=None))]
pub(super) fn json_encode<'py>(
    value: &Value<'py>,
    ensure_ascii: bool,
    allow_nan: bool,
    sort_keys: bool,
    separators: Option<(String, String)>,
    indent: Option<usize>,
) -> PyResult<Value<'py>> {
    let py = value.py();
    let compact = separators
        .as_ref()
        .is_some_and(|(item, key)| item == "," && key == ":");
    if (separators.is_none() || compact) && matches!(indent, None | Some(0..=2)) {
        let format = Format {
            ascii: ensure_ascii,
            sorted: sort_keys,
            compact,
            indent,
        };
        if let Some(text) = format.encode(value) {
            return Ok(PyString::new(py, &text).into_any());
        }
    }
    let opts = obj!(py,"ensure_ascii"=>ensure_ascii,"allow_nan"=>allow_nan,"sort_keys"=>sort_keys,
        "separators"=>separators,"indent"=>indent);
    py.import("json")?
        .call_method("dumps", (value,), Some(&opts))
}

pub(super) fn default_json<'py>(value: &Value<'py>) -> PyResult<Value<'py>> {
    json_encode(value, true, true, false, None, None)
}

// Формируем байты напрямую, без промежуточного Python str (включая длинные строки Base64).
#[pyfunction(signature=(value, *, ensure_ascii=true, compact=false, indent=None, allow_nan=true))]
pub(super) fn json_bytes<'py>(
    value: &Value<'py>,
    ensure_ascii: bool,
    compact: bool,
    indent: Option<usize>,
    allow_nan: bool,
) -> PyResult<Bound<'py, PyBytes>> {
    let format = Format {
        ascii: ensure_ascii,
        compact,
        indent,
        sorted: false,
    };
    if matches!(indent, None | Some(0..=2)) {
        if let Some(text) = format.encode(value) {
            return Ok(PyBytes::new(value.py(), text.as_bytes()));
        }
    }
    let py = value.py();
    let separators = compact.then_some((",", ":"));
    let opts = obj!(py, "ensure_ascii"=>ensure_ascii, "separators"=>separators, "indent"=>indent, "allow_nan"=>allow_nan);
    Ok(py
        .import("json")?
        .call_method("dumps", (value,), Some(&opts))?
        .call_method0("encode")?
        .cast_into()?)
}

#[pyfunction]
fn json_utf8_size(value: &Value<'_>) -> PyResult<usize> {
    if let Some(text) = Format::SOCKET.encode(value) {
        return Ok(text.len());
    }
    crate::turn::json(value)?.call_method0("encode")?.len()
}

pub(super) fn compact_json<'py>(value: &Value<'py>, sorted: bool) -> PyResult<Value<'py>> {
    json_encode(
        value,
        false,
        true,
        sorted,
        Some((",".into(), ":".into())),
        None,
    )
}

fn ascii(value: &Value<'_>, format: Format) -> PyResult<String> {
    if let Some(text) = format.encode(value) {
        return Ok(text);
    }
    let py = value.py();
    let options = obj!(py, "ensure_ascii"=>true,"allow_nan"=>format.sorted);
    if format.sorted {
        options.set_item("sort_keys", true)?;
    }
    if format.compact {
        options.set_item("separators", (",", ":"))?;
    }
    py.import("json")?
        .call_method("dumps", (value,), Some(&options))?
        .extract()
}

pub(super) fn event_json(value: &Value<'_>) -> PyResult<String> {
    ascii(value, Format::EVENT)
}

#[pyfunction]
pub(super) fn mirror_json(value: &Value<'_>) -> PyResult<String> {
    ascii(value, Format::MIRROR)
}

#[pyfunction]
pub(super) fn mirror_digest(value: &Value<'_>) -> PyResult<String> {
    let text = mirror_json(value)?;
    let digest = || crate::digests::hex(Sha256::digest(text.as_bytes()).into());
    Ok(if text.len() >= 65536 {
        value.py().detach(digest)
    } else {
        digest()
    })
}

#[pyfunction]
pub(super) fn bridge_json_bytes<'py>(value: &Value<'py>) -> PyResult<Bound<'py, PyBytes>> {
    Ok(PyBytes::new(
        value.py(),
        ascii(value, Format::HTTP)?.as_bytes(),
    ))
}

#[pyfunction]
fn bridge_socket_text<'py>(value: &Value<'py>, dumps: &Value<'py>) -> PyResult<Value<'py>> {
    let py = value.py();
    if let Some(text) = Format::SOCKET.encode(value) {
        return Ok(PyString::new(py, &text).into_any());
    }
    dumps.call((value,), Some(&obj!(py,"ensure_ascii"=>false)))
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn all_string_escape_paths() {
        let mut text = String::new();
        Format::HTTP.string(&mut text, "x\u{0}q\"/\\\n\r\t\u{8}\u{c}\u{7f}Я🚲");
        assert_eq!(text, r#""x\u0000q\"/\\\n\r\t\b\f\u007f\u042f\ud83d\udeb2""#);
        text.clear();
        Format::SOCKET.string(&mut text, "Я🚲\n");
        assert_eq!(text, r#""Я🚲\n""#);
    }
}
