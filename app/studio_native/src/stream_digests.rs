//! Чтение с открытого сервером дескриптора. Владелец управляет его сроком жизни и позицией.
use crate::file_blocks::{sha_blocks, zip_blocks};
use pyo3::prelude::*;
use pyo3::types::PyBytes;

type Value<'py> = Bound<'py, PyAny>;

fn blocks<'py>(read: Value<'py>, chunk: isize) -> impl Iterator<Item = PyResult<Value<'py>>> {
    let end = PyBytes::new(read.py(), b"");
    std::iter::from_fn(move || match read.call1((chunk,)) {
        Err(error) => Some(Err(error)),
        Ok(raw) => match raw.eq(&end) {
            Ok(true) => None,
            Ok(false) => Some(Ok(raw)),
            Err(error) => Some(Err(error)),
        },
    })
}

#[pyfunction]
fn stream_sha256(source: &Value<'_>, chunk: isize) -> PyResult<String> {
    sha_blocks(source.py(), blocks(source.getattr("read")?, chunk))
}

#[pyfunction]
pub(super) fn stream_zip_sums(
    source: &Value<'_>,
    chunk: isize,
    sha: bool,
) -> PyResult<(u32, u64, Option<String>)> {
    zip_blocks(source.py(), blocks(source.getattr("read")?, chunk), sha)
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(stream_sha256, m)?)?;
    m.add_function(wrap_pyfunction!(stream_zip_sums, m)?)?;
    Ok(())
}
