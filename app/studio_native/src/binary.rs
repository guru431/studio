//! Base64 для файлов и частей ответов. CPython допускает ненулевые младшие биты.
use base64::{
    Engine, alphabet,
    engine::general_purpose::{GeneralPurpose, PAD, STANDARD},
};
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyBytes, PyDict};
const STRICT: GeneralPurpose = GeneralPurpose::new(
    &alphabet::STANDARD,
    PAD.with_decode_allow_trailing_bits(true),
);

#[pyfunction]
pub fn base64_text(raw: &Bound<'_, PyAny>) -> PyResult<String> {
    let py = raw.py();
    if let Ok(bytes) = raw.cast::<PyBytes>() {
        let input = bytes.as_bytes();
        return Ok(if input.len() >= 65536 {
            py.detach(|| STANDARD.encode(input))
        } else {
            STANDARD.encode(input)
        });
    }
    // Внутренние инструменты могут передать произвольный объект буферного протокола.
    py.import("base64")?
        .call_method1("b64encode", (raw,))?
        .call_method0("decode")?
        .extract()
}

#[pyfunction]
pub fn base64_data<'py>(value: &Bound<'py, PyAny>) -> PyResult<Bound<'py, PyBytes>> {
    let py = value.py();
    let input = value
        .extract::<&str>()
        .map(str::as_bytes)
        .or_else(|_| value.extract::<&[u8]>());
    if let Ok(input) = input {
        if let Some(size) = decoded_len(input) {
            // Пишем прямо в результирующий объект, без второй копии бинарного файла.
            let bytes = PyBytes::new_with(py, size, |out| {
                let written = if input.len() >= 65536 {
                    py.detach(|| STRICT.decode_slice(input, out))
                } else {
                    STRICT.decode_slice(input, out)
                };
                if written == Ok(size) {
                    Ok(())
                } else {
                    Err(PyValueError::new_err(()))
                }
            });
            match bytes {
                Ok(result) => return Ok(result),
                Err(e) if e.is_instance_of::<PyValueError>(py) => (),
                Err(e) => return Err(e),
            }
        }
    }
    // Версии CPython различаются в обработке лишних '=' и текстах ошибок.
    let kwargs = obj!(py,"validate"=>true);
    Ok(py
        .import("base64")?
        .getattr("b64decode")?
        .call((value,), Some(&kwargs))?
        .cast_into::<PyBytes>()?)
}

fn decoded_len(input: &[u8]) -> Option<usize> {
    if input.len() % 4 != 0 {
        return None;
    }
    let padding = if input.ends_with(b"==") {
        2
    } else if input.ends_with(b"=") {
        1
    } else {
        0
    };
    Some(input.len() / 4 * 3 - padding)
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn padding_and_noncanonical_low_bits() {
        for (text, bytes) in [
            ("", &b""[..]),
            ("Zg==", b"f"),
            ("Zh==", b"f"),
            ("Zm9=", b"fo"),
            ("Zm9v", b"foo"),
        ] {
            let mut out = vec![0; decoded_len(text.as_bytes()).unwrap()];
            assert_eq!(STRICT.decode_slice(text, &mut out), Ok(bytes.len()));
            assert_eq!(bytes, out);
        }
        assert_eq!(decoded_len(b"Zg"), None);
        assert!(STRICT.decode("AA=Z").is_err());
    }
}
