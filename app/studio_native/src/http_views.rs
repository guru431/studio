//! Снимок статики, подстановки страниц и разбор служебных полей HTTP.
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyBytes, PyDict, PyList, PyTuple};
type Dict<'py> = Bound<'py, PyDict>;
type Value<'py> = Bound<'py, PyAny>;
type List<'py> = Bound<'py, PyList>;

use crate::{
    schema::{at, is},
    text::trim,
};
use base64::{Engine, engine::general_purpose::STANDARD};
use regex::Regex;
use sha2::{Digest, Sha256};
use std::sync::LazyLock;

#[pyfunction]
pub fn static_version(entries: &Value<'_>) -> PyResult<String> {
    let mut digest = Sha256::new();
    for row in entries.try_iter()? {
        let row = row?;
        let name = row.get_item(0)?;
        let body = row.get_item(1)?;
        digest.update(name.extract::<&str>()?.as_bytes());
        digest.update([0]);
        digest.update(body.extract::<&[u8]>()?);
    }
    Ok(format!("{:x}", digest.finalize())[..12].to_owned())
}

#[pyfunction]
pub fn import_hash(imports: &str) -> String {
    STANDARD.encode(Sha256::digest(imports.as_bytes()))
}

#[pyfunction]
pub fn static_entry<'py>(
    raw: &Bound<'py, PyBytes>,
    mime: Option<&str>,
) -> PyResult<Bound<'py, PyTuple>> {
    let etag = format!("\"{:x}\"", Sha256::digest(raw.as_bytes()));
    (
        raw,
        mime.filter(|v| !v.is_empty())
            .unwrap_or("application/octet-stream"),
        etag,
    )
        .into_pyobject(raw.py())
}

#[pyfunction]
pub fn static_reply<'py>(
    assets: &Dict<'py>,
    path: &str,
    scope: &Value<'py>,
) -> PyResult<Bound<'py, PyTuple>> {
    let py = scope.py();
    let method = scope.get_item("method")?;
    let get = method.eq("GET")?;
    if !get && !method.eq("HEAD")? {
        return Err(PyValueError::new_err(405));
    }
    let asset = assets
        .get_item(path.replace('\\', "/"))?
        .ok_or_else(|| PyValueError::new_err(404))?;
    let raw = asset.get_item(0)?;
    let mime = asset.get_item(1)?;
    let etag = asset.get_item(2)?;
    let headers = obj!(py,"ETag"=>&etag,"Cache-Control"=>"public, max-age=31536000, immutable");
    let mut fresh = false;
    if let Some(fields) = at(scope, &["headers"]) {
        for field in fields.try_iter()? {
            let field = field?;
            if field.get_item(0)?.eq(PyBytes::new(py, b"if-none-match"))? {
                fresh = field
                    .get_item(1)?
                    .eq(PyBytes::new(py, etag.extract::<&str>()?.as_bytes()))?;
            }
        }
    }
    if fresh {
        return (304, PyBytes::new(py, b""), py.None(), headers).into_pyobject(py);
    }
    headers.set_item("Content-Length", raw.len()?.to_string())?;
    let body = if get {
        raw
    } else {
        PyBytes::new(py, b"").into_any()
    };
    (200, body, mime, headers).into_pyobject(py)
}

#[pyfunction]
pub fn static_cache(
    path: &str,
    query_version: bool,
    status: u16,
    version: &str,
    versioned: &str,
) -> String {
    if query_version || path.starts_with(&format!("/static/v/{version}/")) {
        if matches!(status, 200 | 304) {
            versioned.into()
        } else {
            "no-store".into()
        }
    } else {
        "no-cache".into()
    }
}

fn escaped(value: &str) -> String {
    let mut out = String::with_capacity(value.len());
    for c in value.chars() {
        match c {
            '&' => out.push_str("&amp;"),
            '<' => out.push_str("&lt;"),
            '>' => out.push_str("&gt;"),
            '"' => out.push_str("&quot;"),
            '\'' => out.push_str("&#x27;"),
            _ => out.push(c),
        }
    }
    out
}

#[pyfunction]
pub fn page_field(template: &str, field: &str, value: &str) -> String {
    template.replace(field, &escaped(value))
}

#[pyfunction]
pub fn render_page(
    template: &str,
    offline: bool,
    version: &str,
    error: &str,
    imports: &str,
    preloads: &str,
) -> String {
    let template = template.replace("{{v}}", version);
    // Офлайн-оболочка использует уже сохранённые при установке адреса.
    let page = if offline {
        template
    } else {
        static ATTR: LazyLock<Regex> =
            LazyLock::new(|| Regex::new(r#"(?:src|href)="/static/"#).unwrap());
        let mut out = String::with_capacity(template.len());
        let mut start = 0;
        for tag in ATTR.find_iter(&template) {
            let end = tag.end();
            out.push_str(&template[start..end]);
            if !template[end..].starts_with("v/") {
                out.push_str("v/");
                out.push_str(version);
                out.push('/');
            }
            start = end;
        }
        out.push_str(&template[start..]);
        out
    };
    page_field(&page, "{{error}}", error)
        .replace("{{imports}}", imports)
        .replace("{{preloads}}", preloads)
}

#[pyfunction]
pub fn login_target(
    value: &str,
    sections: &Value<'_>,
    maximum: usize,
    login_next: &str,
    resume: &str,
) -> PyResult<String> {
    if value == login_next {
        return Ok(resume.to_owned());
    }
    let Some(rest) = value
        .strip_prefix("#/")
        .filter(|_| value.is_ascii() && value.len() <= maximum)
    else {
        return Ok("/".to_owned());
    };
    let word = |b: u8| b.is_ascii_alphanumeric() || matches!(b, b'_' | b'-');
    let path = match rest.split_once('?') {
        Some((path, query))
            if (1..=256).contains(&query.len())
                && query.bytes().all(|b| word(b) || b"=&.".contains(&b)) =>
        {
            path
        }
        Some(_) => return Ok("/".to_owned()),
        None => rest,
    };
    let mut parts = path.split('/');
    if !sections.contains(parts.next().unwrap_or_default())?
        || parts
            .enumerate()
            .any(|(i, part)| i >= 4 || !(1..=64).contains(&part.len()) || !part.bytes().all(word))
    {
        return Ok("/".to_owned());
    }
    Ok(format!("/{value}"))
}

/// 'phone' | 'computer' по User-Agent входа; пусто — None. Грубо: «версия для ПК» на телефоне — компьютер.
#[pyfunction]
pub fn device_class(user_agent: Option<&str>) -> Option<&'static str> {
    let agent = user_agent.filter(|s| !s.is_empty())?;
    static MOBILE: LazyLock<Regex> = LazyLock::new(|| {
        Regex::new("(?i)mob[iİı]|andro[iİı]d|[iİı]phone|[iİı]pad|[iİı]pod").unwrap()
    });
    Some(if MOBILE.is_match(agent) {
        "phone"
    } else {
        "computer"
    })
}

#[pyfunction]
pub fn forwarded_ip(values: &List<'_>, fallback: &Value<'_>) -> PyResult<Py<PyAny>> {
    if let Some(last) = values.len().checked_sub(1) {
        let line = values.get_item(last)?;
        let ip = trim(
            line.extract::<&str>()?
                .rsplit(',')
                .next()
                .unwrap_or_default(),
        );
        if !ip.is_empty() {
            return Ok(ip.into_pyobject(values.py())?.into_any().unbind());
        }
    }
    Ok(fallback.clone().unbind())
}

#[pyfunction]
pub fn request_origin(primary: &str, alternate: &str, managed: &str, host: &str) -> Option<String> {
    let primary = primary.trim_end_matches('/');
    if alternate.is_empty() && managed.is_empty() {
        return Some(primary.to_owned());
    }
    let target = format!("https://{}", host.to_lowercase());
    [primary, alternate, managed]
        .into_iter()
        .find(|origin| origin.to_lowercase() == target)
        .map(str::to_owned)
}

#[pyfunction]
pub fn invalid_request<'py>(
    errors: &List<'py>,
    bad_email: &Value<'py>,
    email: &str,
    attachments: &str,
) -> PyResult<Dict<'py>> {
    let py = errors.py();
    let mut detail = ("invalid", "неверные данные запроса");
    for e in errors {
        if let Some(error) = at(&e, &["ctx", "error"]) {
            if error.is_instance(bad_email)? {
                detail = ("email", email);
                break;
            }
        }
        if is(&e, &["type"], "too_long") {
            if let Some(loc) = at(&e, &["loc"]) {
                if loc.len()? > 0 && loc.get_item(loc.len()? - 1)?.eq("attachment_ids")? {
                    detail = ("attachments", attachments);
                }
            }
        }
    }
    Ok(obj!(py,"detail"=>obj!(py,"code"=>detail.0,"message"=>detail.1)))
}
