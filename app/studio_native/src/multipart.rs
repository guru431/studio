//! Браузерные формы с простыми заголовками. Все остальные варианты передаются целиком MIME-парсеру.
use memchr::memmem;
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyBytes, PyDict, PyList};

type Value<'py> = Bound<'py, PyAny>;

struct Part<'a> {
    key: &'a str,
    filename: Option<&'a str>,
    mime: &'a str,
    data: &'a [u8],
}

fn token(s: &str) -> bool {
    !s.is_empty()
        && s.bytes()
            .all(|b| b.is_ascii_alphanumeric() || b"-_+.".contains(&b))
}

fn part<'a>(head: &'a [u8], data: &'a [u8]) -> Option<Part<'a>> {
    let headers = std::str::from_utf8(head).ok()?;
    let (disposition, mime) = match headers.split_once("\r\n") {
        None => (headers, ""),
        Some((d, h)) => {
            let value = h.strip_prefix("Content-Type: ")?;
            let (kind, sub) = value.split_once('/')?;
            if !token(kind)
                || !token(sub)
                || kind.eq_ignore_ascii_case("multipart")
                || kind.eq_ignore_ascii_case("message")
            {
                return None;
            }
            (d, value)
        }
    };
    let params = disposition
        .strip_prefix("Content-Disposition: form-data; name=\"")?
        .strip_suffix('"')?;
    let (key, filename) = match params.split_once("\"; filename=\"") {
        Some((key, name)) => {
            if name.trim() != name
                || !name
                    .bytes()
                    .all(|b| b.is_ascii_alphanumeric() || b" -_+.()".contains(&b))
            {
                return None;
            }
            (key, Some(name))
        }
        None => (params, None),
    };
    if !token(key) {
        return None;
    }
    Some(Part {
        key,
        filename,
        mime: if key == "audio" { mime } else { "" },
        data,
    })
}

fn browser_parts<'a>(raw: &'a [u8], content_type: &str) -> Option<Vec<Part<'a>>> {
    let boundary = content_type.strip_prefix("multipart/form-data; boundary=")?;
    if boundary.is_empty()
        || boundary.len() > 70
        || !boundary
            .bytes()
            .all(|c| c.is_ascii_alphanumeric() || b"-_.".contains(&c))
    {
        return None;
    }
    let marker = format!("--{boundary}");
    let find = memmem::Finder::new(marker.as_bytes());
    let mut rest = raw.strip_prefix(marker.as_bytes())?;
    let mut fields = Vec::new();
    loop {
        if matches!(rest, b"--\r\n" | b"--") {
            return (!fields.is_empty()).then_some(fields);
        }
        rest = rest.strip_prefix(b"\r\n")?;
        // Не принимаем двусмысленную границу в теле, заголовок с переносами или MIME-кодировкой.
        let end = find.find(rest)?;
        let item = rest[..end].strip_suffix(b"\r\n")?;
        let sep = memmem::find(item, b"\r\n\r\n")?;
        fields.push(part(&item[..sep], &item[sep + 4..])?);
        rest = &rest[end + marker.len()..];
    }
}

#[pyfunction]
fn multipart_form<'py>(
    raw: &Bound<'py, PyBytes>,
    content_type: &str,
    expected: &str,
    error: &Value<'py>,
    mime: &Value<'py>,
) -> PyResult<Value<'py>> {
    let py = raw.py();
    if !content_type
        .get(.."multipart/form-data;".len())
        .is_some_and(|s| s.eq_ignore_ascii_case("multipart/form-data;"))
    {
        return Err(PyErr::from_value(error.call1((
            format!("ожидается multipart/form-data с {expected}"),
            400,
        ))?));
    }
    let data = raw.as_bytes();
    let Some(parts) = py.detach(|| browser_parts(data, content_type)) else {
        return mime.call1((raw, content_type, error));
    };
    let result = PyList::empty(py);
    for p in parts {
        result.append((
            p.key,
            PyBytes::new(py, p.data),
            p.filename,
            p.mime.to_ascii_lowercase(),
        ))?;
    }
    Ok((result.len(), result).into_pyobject(py)?.into_any())
}

#[pyfunction]
pub(super) fn history_fit(fmt: Option<&str>, size: (u32, u32), maximum: u64, history: u64) -> bool {
    let pixels = u64::from(size.0) * u64::from(size.1);
    matches!(fmt, Some("PNG" | "JPEG" | "WEBP")) && maximum < pixels && pixels <= history
}

#[pyfunction]
pub(super) fn photo_fields<'py>(
    fields: &Bound<'py, PyDict>,
    source: Option<&[u8]>,
) -> PyResult<Bound<'py, PyDict>> {
    if let Some(raw) = source {
        fields.set_item("source_media_id", String::from_utf8_lossy(raw).as_ref())?;
    } else if fields.contains("source_media_id")? {
        return Err(PyValueError::new_err(
            "нужно одно фото: файл или фото из истории",
        ));
    }
    Ok(fields.clone())
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(multipart_form, m)?)?;
    m.add_function(wrap_pyfunction!(history_fit, m)?)?;
    m.add_function(wrap_pyfunction!(photo_fields, m)?)?;
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn exact_boundaries_and_binary_data() {
        let form=b"--test\r\nContent-Disposition: form-data; name=\"file\"; filename=\"a b.bin\"\r\nContent-Type: application/octet-stream\r\n\r\n\xff\0\r\n\r\n--test--\r\n";
        let ct = "multipart/form-data; boundary=test";
        let parts = browser_parts(form, ct).unwrap();
        assert_eq!(parts[0].data, b"\xff\0\r\n");
        assert_eq!(parts[0].filename, Some("a b.bin"));
        for len in 0..form.len() - 2 {
            assert!(browser_parts(&form[..len], ct).is_none());
        }
    }
}
