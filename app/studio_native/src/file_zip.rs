//! ZIP_STORED для уже прочитанных файлов. BytesIO отдаёт результат без ещё одной копии архива.
use crate::{archive::ZipDirectory, disk_archive::zip_time};
use pyo3::exceptions::{PyOverflowError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::PyBytes;

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_class::<StoredZip>()
}

#[pyclass]
pub(super) struct StoredZip {
    directory: ZipDirectory,
    output: Py<PyAny>,
    maximum: usize,
    size: usize,
    closed: bool,
}

#[pymethods]
impl StoredZip {
    #[new]
    pub(super) fn new(py: Python<'_>, maximum: usize) -> PyResult<Self> {
        Ok(Self {
            directory: ZipDirectory::for_files(),
            output: py.import("io")?.call_method0("BytesIO")?.unbind(),
            maximum,
            size: 0,
            closed: false,
        })
    }

    pub(super) fn add(
        &mut self,
        name: &str,
        data: &Bound<'_, PyBytes>,
        created: f64,
    ) -> PyResult<()> {
        if self.closed {
            return Err(PyValueError::new_err("closed"));
        }
        let py = data.py();
        let raw = data.as_bytes();
        if self.size.saturating_add(raw.len()) > self.maximum {
            return Err(PyOverflowError::new_err("size"));
        }
        let crc = if raw.len() >= 65536 {
            py.detach(|| crc32fast::hash(raw))
        } else {
            crc32fast::hash(raw)
        };
        let time = zip_time(created, &py.None().into_bound(py))?;
        let header = self
            .directory
            .entry(py, name, time, crc, raw.len() as u64)?;
        let out = self.output.bind(py);
        out.call_method1("write", (&header,))?;
        out.call_method1("write", (data,))?;
        self.size += header.as_bytes().len() + raw.len();
        Ok(())
    }

    pub(super) fn finish<'py>(&mut self, py: Python<'py>) -> PyResult<Bound<'py, PyBytes>> {
        let out = self.output.bind(py);
        if !self.closed {
            let trailer = self.directory.end(py)?;
            self.size += trailer.as_bytes().len();
            self.closed = true;
            if self.size <= self.maximum {
                out.call_method1("write", (trailer,))?;
            }
        }
        if self.size > self.maximum {
            return Err(PyOverflowError::new_err("size"));
        }
        Ok(out.call_method0("getvalue")?.cast_into()?)
    }
}
