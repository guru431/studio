//! Вложения хода моста. Для обычного base64 достаточно проверить алфавит и длину,
// не выделяя ещё один буфер размером с файл.
use pyo3::exceptions::{PyOverflowError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PyString};

type List<'py> = Bound<'py, PyList>;

fn decoded_size(s: &Bound<'_, PyAny>, message: &'static str) -> PyResult<usize> {
    let py = s.py();
    let s = s
        .extract::<&str>()
        .map_err(|_| PyValueError::new_err(message))?;
    let payload = s.trim_end_matches('=');
    let padding = s.len() - payload.len();
    if payload
        .bytes()
        .any(|b| !b.is_ascii_alphanumeric() && !matches!(b, b'+' | b'/'))
    {
        return Err(PyValueError::new_err(message));
    }
    if padding <= 2 && s.len() % 4 == 0 {
        return Ok(s.len() / 4 * 3 - padding);
    }
    // Дополнительные '=' после полной четвёрки CPython разных версий разбирает по-разному.
    if padding > 0 && payload.len() % 4 == 0 {
        let options = PyDict::new(py);
        options.set_item("validate", true)?;
        return py
            .import("base64")?
            .getattr("b64decode")?
            .call((s,), Some(&options))
            .map_err(|_| PyValueError::new_err(message))?
            .len();
    }
    Err(PyValueError::new_err(message))
}

#[pyfunction]
pub fn turn_images<'py>(images: &List<'py>, limit: usize, maximum: usize) -> PyResult<List<'py>> {
    let mut remaining = maximum;
    for image in images {
        let n = decoded_size(&image.get_item("data")?, "изображение не читается")?;
        if n == 0 {
            return Err(PyValueError::new_err("изображение пустое"));
        }
        if n > limit || n > remaining {
            return Err(PyOverflowError::new_err(
                "изображения больше предела: 10 МиБ на файл, 30 МиБ всего",
            ));
        }
        remaining -= n;
    }
    Ok(images.clone())
}

#[pyfunction]
pub fn turn_attachments<'py>(
    items: &List<'py>,
    images: &List<'py>,
    limit: usize,
    maximum: usize,
) -> PyResult<List<'py>> {
    let py = items.py();
    let mut total = 0usize;
    for image in images {
        let data = image.get_item("data")?;
        let s = data.extract::<&str>()?;
        total = total.saturating_add(
            (s.len() / 4 * 3)
                .saturating_sub(s.bytes().rev().take(2).filter(|b| *b == b'=').count()),
        );
    }
    let out = PyList::empty(py);
    for item in items {
        let raw = item.get_item("name")?;
        let raw = raw.cast::<PyString>()?;
        let normalized;
        let basename = if let Ok(name) = raw.to_str() {
            name
        } else {
            normalized = raw
                .call_method1("encode", ("utf-8", "ignore"))?
                .call_method0("decode")?;
            normalized.extract::<&str>()?
        };
        let basename = basename.rsplit(['\\', '/']).next().unwrap_or_default();
        let mut name = String::new();
        for c in basename.chars() {
            if (' '..='~').contains(&c)
                || !c.is_ascii()
                    && PyString::new(py, c.encode_utf8(&mut [0; 4]))
                        .call_method0("isprintable")?
                        .is_truthy()?
            {
                name.push(c);
            }
        }
        let name = name.trim_matches([' ', '.']);
        if name.is_empty() {
            return Err(PyValueError::new_err("нужно имя вложения"));
        }
        let n = decoded_size(&item.get_item("data")?, "вложение не читается")?;
        total = total.saturating_add(n);
        if n > limit || total > maximum {
            return Err(PyOverflowError::new_err(
                "вложения больше предела: 10 МиБ на файл, 30 МиБ всего",
            ));
        }
        let result = item.cast::<PyDict>()?.copy()?;
        result.set_item("name", name)?;
        out.append(result)?;
    }
    Ok(out)
}
