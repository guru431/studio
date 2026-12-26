//! Контрольные суммы полных сообщений и блоков файлов.
use pyo3::prelude::*;
use pyo3::types::PyBytes;
use sha2::{Digest, Sha256};

fn digest(py: Python<'_>, bytes: &[u8]) -> [u8; 32] {
    if bytes.len() >= 65536 {
        py.detach(|| Sha256::digest(bytes).into())
    } else {
        Sha256::digest(bytes).into()
    }
}

fn hashed(data: &Bound<'_, PyAny>) -> PyResult<[u8; 32]> {
    if let Ok(bytes) = data.cast::<PyBytes>() {
        return Ok(digest(data.py(), bytes.as_bytes()));
    }
    // Снимок для изменяемых объектов буферного протокола до освобождения GIL.
    let bytes = data
        .py()
        .import("builtins")?
        .call_method1("memoryview", (data,))?;
    if !bytes.getattr("c_contiguous")?.is_truthy()? {
        return Err(pyo3::exceptions::PyBufferError::new_err(
            "memoryview: underlying buffer is not C-contiguous",
        ));
    }
    let copy = bytes.call_method0("tobytes")?;
    Ok(digest(data.py(), copy.cast::<PyBytes>()?.as_bytes()))
}

pub(super) fn hex(bytes: [u8; 32]) -> String {
    use std::fmt::Write;
    let mut out = String::with_capacity(64);
    for b in bytes {
        write!(out, "{b:02x}").unwrap();
    }
    out
}

#[pyfunction]
pub fn sha256_hex(data: &Bound<'_, PyAny>) -> PyResult<String> {
    Ok(hex(hashed(data)?))
}

#[pyfunction]
pub fn sha256_bytes<'py>(data: &Bound<'py, PyAny>) -> PyResult<Bound<'py, PyBytes>> {
    Ok(PyBytes::new(data.py(), &hashed(data)?))
}
