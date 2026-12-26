//! Чтение дерева сообщений EML и полей OLE Outlook.
//! Потоки OLE открывает olefile, декодирование вложенных частей выполняет email.
use crate::mail::{attachment_folders, mail_files, mail_text, sent_micros};
use pyo3::prelude::*;
use pyo3::types::{PyBytes, PyDict, PyList, PyString};

type Value<'py> = Bound<'py, PyAny>;
type Body<'py> = (String, Bound<'py, PyList>);

fn html_text<'py>(source: &Value<'py>) -> PyResult<Value<'py>> {
    source
        .py()
        .import("lxml.html")?
        .call_method1("fromstring", (source,))?
        .call_method0("text_content")
}

fn stream<'py>(msg: &Value<'py>, path: &str) -> PyResult<Bound<'py, PyBytes>> {
    let data = msg
        .call_method1("openstream", (path,))?
        .call_method0("read")?;
    Ok(data.cast_into::<PyBytes>()?)
}

fn property<'py>(msg: &Value<'py>, tag: &str, prefix: &str) -> PyResult<Value<'py>> {
    for (kind, encoding) in [
        ("001F", Some("utf-16-le")),
        ("001E", Some("cp1251")),
        ("0102", None),
    ] {
        let path = format!("{prefix}__substg1.0_{tag}{kind}");
        if msg.call_method1("exists", (&path,))?.is_truthy()? {
            let raw = stream(msg, &path)?;
            return match encoding {
                Some(enc) => raw
                    .call_method1("decode", (enc, "replace"))?
                    .call_method1("rstrip", ("\0",)),
                None => Ok(raw.into_any()),
            };
        }
    }
    Ok(PyString::new(msg.py(), "").into_any())
}

fn sent_date(msg: &Value<'_>) -> PyResult<String> {
    const NAME: &str = "__properties_version1.0";
    if msg.call_method1("exists", (NAME,))?.is_truthy()? {
        if let Some(micros) = sent_micros(stream(msg, NAME)?.as_bytes()) {
            let py = msg.py();
            let dt = py.import("datetime")?;
            let utc = dt.getattr("timezone")?.getattr("utc")?;
            let origin = dt.call_method("datetime", (1601, 1, 1), Some(&obj!(py,"tzinfo"=>utc)))?;
            let elapsed =
                dt.call_method("timedelta", (), Some(&obj!(py,"microseconds"=>micros)))?;
            return origin.add(elapsed)?.call_method0("isoformat")?.extract();
        }
    }
    Ok(String::new())
}

#[pyfunction]
pub fn outlook_mail<'py>(msg: &Value<'py>, clean: &Value<'py>) -> PyResult<Body<'py>> {
    let py = msg.py();
    let sent = sent_date(msg)?;
    let mut content = property(msg, "1000", "")?;
    if !content.is_truthy()? {
        let html = property(msg, "1013", "")?;
        if html.is_truthy()? {
            content = html_text(&html)?;
        }
    }
    let headers = obj!(py, "From"=>property(msg,"0C1A","")?, "To"=>property(msg,"0E04","")?,
        "Cc"=>property(msg,"0E03","")?, "Date"=>sent, "Subject"=>property(msg,"0037","")?);
    let text = mail_text(&headers, &content)?;
    let files = PyList::empty(py);
    for folder in attachment_folders(msg.call_method0("listdir")?.extract()?) {
        let mut name = property(msg, "3707", &folder)?;
        if !name.is_truthy()? {
            name = property(msg, "3704", &folder)?;
        }
        files.append((name, property(msg, "3701", &folder)?))?;
    }
    Ok((text, mail_files(&files, clean)?))
}

#[pyfunction]
pub fn mime_mail<'py>(msg: &Value<'py>, clean: &Value<'py>) -> PyResult<Body<'py>> {
    let py = msg.py();
    let body = msg.call_method(
        "get_body",
        (),
        Some(&obj!(py,"preferencelist"=>("plain","html"))),
    )?;
    let content = if body.is_truthy()? {
        let value = body.call_method0("get_content")?;
        if body.call_method0("get_content_type")?.eq("text/html")? {
            html_text(&value)?
        } else {
            value
        }
    } else {
        PyString::new(py, "").into_any()
    };
    let text = mail_text(msg, &content)?;
    let files = PyList::empty(py);
    let decode = obj!(py,"decode"=>true);
    for part in msg.call_method0("walk")?.try_iter()? {
        let part = part?;
        let name = part.call_method0("get_filename")?;
        if !name.is_truthy()? && !part.call_method0("is_attachment")?.is_truthy()? {
            continue;
        }
        let data = part.call_method("get_payload", (), Some(&decode))?;
        let data = if data.is_none() {
            part.call_method0("as_bytes")?
        } else {
            data
        };
        files.append((name, data))?;
    }
    Ok((text, mail_files(&files, clean)?))
}
