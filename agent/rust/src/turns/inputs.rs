//! Вложения проверяются на компьютере заново, до любого обращения к CLI или диску.
use super::*;
use pyo3::exceptions::PyValueError;
use pyo3::types::PyBytes;

const IMAGES: [&str; 4] = ["image/png", "image/jpeg", "image/webp", "image/gif"];

#[pyfunction]
fn image_mime(raw: &[u8]) -> Option<&'static str> {
    if raw.starts_with(b"\x89PNG\r\n\x1a\n") {
        Some(IMAGES[0])
    } else if raw.starts_with(b"\xff\xd8\xff") {
        Some(IMAGES[1])
    } else if raw.starts_with(b"RIFF") && raw.get(8..12) == Some(b"WEBP") {
        Some(IMAGES[2])
    } else if raw.starts_with(b"GIF87a") || raw.starts_with(b"GIF89a") {
        Some(IMAGES[3])
    } else {
        None
    }
}

fn valid_mime(mime: &str) -> bool {
    let part = |s: &str| {
        !s.is_empty()
            && s.bytes()
                .all(|c| c.is_ascii_alphanumeric() || b"!#$&^_.+-".contains(&c))
    };
    mime.split_once('/')
        .is_some_and(|(a, b)| part(a) && part(b))
}

#[pyfunction]
fn attachment_name(value: &Bound<'_, PyAny>) -> PyResult<String> {
    let py = value.py();
    if !value.is_instance_of::<PyString>() || !(1..=200).contains(&value.len()?) {
        return Err(refused(py, "invalid", "нужно имя вложения до 200 знаков"));
    }
    // str.isprintable использует версию Unicode интерпретатора и отбрасывает суррогаты.
    let leaf = value
        .call_method1("replace", ("\\", "/"))?
        .call_method1("rsplit", ("/", 1))?
        .get_item(-1)?;
    let mut name = String::new();
    if leaf.call_method0("isprintable")?.is_truthy()? {
        name = leaf.extract()?;
    } else {
        for c in leaf.try_iter()? {
            let c = c?;
            if c.call_method0("isprintable")?.is_truthy()? {
                name.push_str(c.extract::<&str>()?);
            }
        }
    }
    let name = name.trim_matches([' ', '.']);
    if name.is_empty() {
        return Err(refused(py, "invalid", "нужно имя вложения"));
    }
    Ok(name.to_owned())
}

#[pyfunction]
fn attachment_suffix(name: &str) -> String {
    match name.rsplit_once('.') {
        Some((_, ext))
            if (1..=12).contains(&ext.len()) && ext.bytes().all(|b| b.is_ascii_alphanumeric()) =>
        {
            format!(".{ext}")
        }
        _ => ".bin".to_owned(),
    }
}

fn decode<'py>(data: &Bound<'py, PyAny>, image: bool) -> PyResult<Bound<'py, PyBytes>> {
    let py = data.py();
    let options = row!(py,"strict_mode"=>true);
    match py
        .import("binascii")?
        .call_method("a2b_base64", (data,), Some(&options))
    {
        Ok(raw) => Ok(raw.cast_into()?),
        Err(e) if e.is_instance_of::<PyValueError>(py) => Err(refused(
            py,
            "invalid",
            if image {
                "изображение не читается"
            } else {
                "вложение не читается"
            },
        )),
        Err(e) => Err(e),
    }
}

#[pyfunction]
fn validate_images(
    images: &Bound<'_, PyAny>,
    count: usize,
    maximum: usize,
    budget: usize,
) -> PyResult<usize> {
    let py = images.py();
    let bad = || refused(py, "invalid", "нужен PNG, JPEG, WebP или GIF");
    let overflow = || {
        refused(
            py,
            "invalid",
            &format!("можно прикрепить до {count} изображений"),
        )
    };
    let images = images.cast::<PyList>().map_err(|_| overflow())?;
    if images.len() > count {
        return Err(overflow());
    }
    let mut total = 0;
    for item in images.iter() {
        let item = item.cast::<PyDict>().map_err(|_| bad())?;
        let mime = field(item, "mime")?;
        let mime = mime.extract::<&str>().map_err(|_| bad())?;
        let data = field(item, "data")?;
        if !IMAGES.contains(&mime) || !data.is_instance_of::<PyString>() {
            return Err(bad());
        }
        if data.len()? > maximum.div_ceil(3).saturating_mul(4) {
            return Err(refused(py, "too_large", "изображение больше 10 МиБ"));
        }
        let raw = decode(&data, true)?;
        let bytes = raw.as_bytes();
        total += bytes.len();
        if bytes.len() > maximum || total > budget {
            return Err(refused(
                py,
                "too_large",
                "изображения больше предела: 10 МиБ на файл, 30 МиБ всего",
            ));
        }
        if image_mime(bytes) != Some(mime) {
            return Err(refused(
                py,
                "invalid",
                "формат изображения не совпадает с содержимым",
            ));
        }
    }
    Ok(total)
}

#[pyfunction]
fn validate_attachments<'py>(
    items: &Bound<'py, PyAny>,
    images: usize,
    mut total: usize,
    count: usize,
    maximum: usize,
    budget: usize,
) -> PyResult<Bound<'py, PyList>> {
    let py = items.py();
    let overflow = || {
        refused(
            py,
            "invalid",
            &format!("можно прикрепить до {count} файлов"),
        )
    };
    let bad = || refused(py, "invalid", "вложение не читается");
    let items = items.cast::<PyList>().map_err(|_| overflow())?;
    if items.len().saturating_add(images) > count {
        return Err(overflow());
    }
    let out = PyList::empty(py);
    for item in items.iter() {
        let item = item.cast::<PyDict>().map_err(|_| bad())?;
        let data = field(item, "data")?;
        if !data.is_instance_of::<PyString>() {
            return Err(bad());
        }
        attachment_name(&field(item, "name")?)?;
        let mime = field(item, "mime")?;
        if !mime.extract::<&str>().is_ok_and(valid_mime) {
            return Err(refused(py, "invalid", "нужен тип вложения"));
        }
        if mime.len()? > 200 || data.len()? > maximum.div_ceil(3).saturating_mul(4) {
            return Err(refused(py, "too_large", "вложение больше 10 МиБ"));
        }
        let raw = decode(&data, false)?;
        total = total.saturating_add(raw.as_bytes().len());
        if raw.as_bytes().len() > maximum || total > budget {
            return Err(refused(
                py,
                "too_large",
                "вложения больше предела: 10 МиБ на файл, 30 МиБ всего",
            ));
        }
        out.append(raw)?;
    }
    Ok(out)
}

#[pyfunction]
fn image_prompt<'py>(
    text: &Bound<'py, PyAny>,
    images: &Bound<'py, PyAny>,
) -> PyResult<Bound<'py, PyDict>> {
    let py = text.py();
    let blocks = PyList::empty(py);
    for image in images.try_iter()? {
        let image = image?;
        let source = row!(py,"type"=>"base64","media_type"=>image.get_item("mime")?,"data"=>image.get_item("data")?);
        blocks.append(row!(py,"type"=>"image","source"=>source))?;
    }
    if text.call_method0("strip")?.is_truthy()? {
        blocks.append(row!(py,"type"=>"text","text"=>text))?;
    }
    Ok(
        row!(py,"type"=>"user","message"=>row!(py,"role"=>"user","content"=>blocks),"parent_tool_use_id"=>py.None()),
    )
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("IMAGE_MIMES", pyo3::types::PyTuple::new(m.py(), IMAGES)?)?;
    m.add_function(wrap_pyfunction!(image_mime, m)?)?;
    m.add_function(wrap_pyfunction!(attachment_name, m)?)?;
    m.add_function(wrap_pyfunction!(attachment_suffix, m)?)?;
    m.add_function(wrap_pyfunction!(validate_images, m)?)?;
    m.add_function(wrap_pyfunction!(validate_attachments, m)?)?;
    m.add_function(wrap_pyfunction!(image_prompt, m)?)
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn raster_signatures() {
        assert_eq!(image_mime(b"RIFF1234WEBP"), Some("image/webp"));
        assert_eq!(image_mime(b"RIFFWEBP"), None);
        assert_eq!(image_mime(b"GIF89a"), Some("image/gif"));
        assert_eq!(image_mime(b"\xff\xd8\xff"), Some("image/jpeg"));
        assert_eq!(image_mime(b"\x89PNG\r\n\x1a\n"), Some("image/png"));
    }
    #[test]
    fn file_metadata() {
        assert!(valid_mime(
            "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
        ));
        for bad in ["foo", "/bar", "foo/", "foo/bar/", "text/plain\n", "a/я"] {
            assert!(!valid_mime(bad));
        }
        assert_eq!(attachment_suffix("a.b.PDF"), ".PDF");
        assert_eq!(attachment_suffix("a.b-b"), ".bin");
    }
}
