//! Пределы multipart после разбора заголовков и кодировок MIME.
use crate::text::trim;
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyBytes, PyDict, PyList, PyString};
type Value<'py> = Bound<'py, PyAny>;
type Dict<'py> = Bound<'py, PyDict>;
type Bytes<'py> = Bound<'py, PyBytes>;

fn refuse(message: impl Into<String>, status: u16) -> PyErr {
    PyValueError::new_err((message.into(), status))
}

struct Part<'py> {
    key: String,
    data: Bytes<'py>,
    filename: Option<String>,
    mime: String,
}
impl<'py> Part<'py> {
    fn parse(item: Value<'py>, wrong: &str) -> PyResult<Self> {
        if item.is_none() {
            return Err(refuse(wrong, 400));
        }
        let (key, data, filename, mime) = item.extract()?;
        Ok(Self {
            key,
            data,
            filename,
            mime,
        })
    }
    fn text(&self, fields: &Dict<'py>) -> PyResult<()> {
        let text = std::str::from_utf8(self.data.as_bytes())
            .map_err(|_| refuse("поля формы должны быть в UTF-8", 400))?;
        fields.set_item(&self.key, text)
    }
}
const WRONG: &str = "некорректная часть multipart";

#[pyfunction]
pub fn image_fields<'py>(
    parts: &Value<'py>,
    extra: &Value<'py>,
    keys: Vec<String>,
    limit: usize,
    mask_limit: usize,
) -> PyResult<(Dict<'py>, Bytes<'py>)> {
    let label = keys.first().ok_or_else(|| refuse(WRONG, 400))?;
    let fields = PyDict::new(parts.py());
    let mut image = None;
    for item in parts.try_iter()? {
        let part = Part::parse(item?, WRONG)?;
        let size = part.data.as_bytes().len();
        if part.key == "mask" && !extra.is_none() {
            if extra.contains("mask")? || size == 0 || size > mask_limit {
                return Err(refuse("нужна одна непустая маска до 10 МиБ", 400));
            }
            extra.set_item("mask", part.data)?;
        } else if keys.contains(&part.key) {
            if image.is_some() {
                return Err(refuse(format!("нужен ровно один файл {label}"), 400));
            }
            if size == 0 || size > limit {
                return Err(refuse(
                    format!("фото должно быть непустым и не больше {} МиБ", limit >> 20),
                    413,
                ));
            }
            image = Some(part.data);
        } else {
            if part.filename.is_some() {
                let name: String = part.key.chars().take(40).collect();
                let repr = PyString::new(parts.py(), &name).repr()?;
                return Err(refuse(
                    format!("лишний файл в поле {repr}: картинка — в поле {label}"),
                    400,
                ));
            }
            if fields.contains(&part.key)? || size > 128 * 1024 {
                return Err(refuse("повторное или слишком большое поле формы", 400));
            }
            part.text(&fields)?;
        }
    }
    Ok((
        fields,
        image.ok_or_else(|| refuse(format!("нужен файл {label} (PNG, JPEG или WebP)"), 400))?,
    ))
}

#[pyfunction]
pub fn audio_type(mime: &str, name: &str, extensions: &Dict<'_>) -> PyResult<Option<String>> {
    let mime = trim(mime.split(';').next().unwrap_or_default()).to_lowercase();
    if mime.starts_with("audio/") || mime.starts_with("video/") {
        return Ok(Some(mime));
    }
    if !mime.is_empty() && mime != "application/octet-stream" {
        return Ok(None);
    }
    let suffix = std::path::Path::new(name)
        .extension()
        .and_then(|s| s.to_str())
        .unwrap_or("");
    extensions
        .get_item(format!(".{}", suffix.to_lowercase()))?
        .map(|v| v.extract())
        .transpose()
}

#[pyfunction]
pub fn audio_fields<'py>(
    parts: &Value<'py>,
    limit: usize,
    field_limit: usize,
    extensions: &Dict<'py>,
    wrong_mime: &str,
) -> PyResult<(Dict<'py>, Bytes<'py>, String, String)> {
    let fields = PyDict::new(parts.py());
    let mut sound = None;
    for item in parts.try_iter()? {
        let part = Part::parse(item?, WRONG)?;
        let size = part.data.as_bytes().len();
        if part.key == "audio" {
            if sound.is_some() {
                return Err(refuse("нужна одна запись audio", 400));
            }
            if size == 0 {
                return Err(refuse("пустая запись", 400));
            }
            if size > limit {
                return Err(refuse(format!("запись больше {} МиБ", limit >> 20), 413));
            }
            let name = part
                .filename
                .filter(|n| !n.is_empty())
                .unwrap_or_else(|| "audio".into());
            let mime = audio_type(&part.mime, &name, extensions)?
                .ok_or_else(|| refuse(wrong_mime, 415))?;
            sound = Some((part.data, mime, name));
        } else if part.filename.is_some() || fields.contains(&part.key)? || size > field_limit {
            return Err(refuse("лишний файл или слишком большое поле формы", 400));
        } else {
            part.text(&fields)?;
        }
    }
    let (data, mime, name) = sound.ok_or_else(|| refuse("нужна запись audio", 400))?;
    Ok((fields, data, mime, name))
}

#[pyfunction]
pub fn document_fields<'py>(
    parts: &Value<'py>,
    count: usize,
    maximum: usize,
    limit: usize,
    clean: &Value<'py>,
) -> PyResult<Bound<'py, PyList>> {
    let wrong = if maximum == 1 {
        "нужен ровно один файл в поле file"
    } else {
        "нужны файлы в поле file"
    };
    if count == 0 || maximum == 1 && count != 1 {
        return Err(refuse(wrong, 400));
    }
    if count > maximum {
        return Err(refuse(format!("больше {maximum} файлов за раз"), 422));
    }
    let out = PyList::empty(parts.py());
    let mut total = 0;
    for item in parts.try_iter()? {
        let part = Part::parse(item?, wrong)?;
        let name = part
            .filename
            .filter(|n| !n.is_empty() && part.key == "file")
            .ok_or_else(|| refuse(wrong, 400))?;
        let size = part.data.as_bytes().len();
        if size == 0 || size > limit {
            return Err(refuse(
                format!("файл должен быть непустым и не больше {} МиБ", limit >> 20),
                413,
            ));
        }
        total += size;
        out.append((clean.call1((name,))?, part.data))?;
    }
    if total > limit {
        return Err(refuse(
            format!("файлы вместе больше {} МиБ", limit >> 20),
            413,
        ));
    }
    Ok(out)
}

#[pyfunction]
pub fn thumbnail_size(width: u32, height: u32) -> (u32, u32) {
    let (w, h) = (width as f64, height as f64);
    let scale = 1_f64
        .min(2048. / w)
        .min(2048. / h)
        .min((2097152. / (w * h)).sqrt());
    (((w * scale) as u32).max(1), ((h * scale) as u32).max(1))
}
