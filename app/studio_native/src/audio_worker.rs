//! Переход ответственности за временные файлы между сервером и изолированным аудиоворкером.
use crate::{
    audio_wire::audio_packet,
    bounded_body::BoundedBody,
    sqlite::Obj,
    workbench_jobs::stage_audio_sources,
    worker_runtime::{audio_source_copy, audio_worker_result},
};
use pyo3::prelude::*;
use pyo3::types::PyBytes;

enum Phase {
    Preparing,
    Ready(usize),
    Submitted,
    Accepted,
}

#[pyclass(module = "studio_native._core")]
pub(super) struct AudioTransfer {
    folder: Py<PyAny>,
    operation: Py<PyAny>,
    error: Py<PyAny>,
    phase: Phase,
    body: BoundedBody,
}

impl AudioTransfer {
    fn failed(&self, py: Python<'_>) -> PyResult<PyErr> {
        Ok(PyErr::from_value(self.error.bind(py).call0()?))
    }
}

#[pymethods]
impl AudioTransfer {
    #[new]
    pub(super) fn new(
        folder: Py<PyAny>,
        operation: Py<PyAny>,
        limit: usize,
        error: Py<PyAny>,
    ) -> Self {
        Self {
            folder,
            operation,
            error,
            phase: Phase::Preparing,
            body: BoundedBody::new(limit),
        }
    }

    fn stage(&mut self, sources: &Obj<'_>, parts: usize, maximum: u64) -> PyResult<()> {
        let py = sources.py();
        let count = stage_audio_sources(
            self.folder.bind(py),
            sources,
            parts,
            maximum,
            self.error.bind(py),
            |src, dst, remaining| audio_source_copy(py, src.extract()?, dst.extract()?, remaining),
        )?;
        self.phase = Phase::Ready(count);
        Ok(())
    }

    fn submit(&mut self, writer: &Obj<'_>, options: &Obj<'_>) -> PyResult<()> {
        let py = writer.py();
        let Phase::Ready(count) = self.phase else {
            return Err(self.failed(py)?);
        };
        let name = self.folder.bind(py).getattr("name")?;
        writer.call_method1(
            "write",
            (audio_packet(
                &name,
                self.operation.bind(py),
                count,
                options,
            )?,),
        )?;
        // После write папка может уже читаться другой стороной, даже если drain прервётся.
        self.phase = Phase::Submitted;
        Ok(())
    }

    fn acknowledge(&mut self, py: Python<'_>, reply: &[u8]) -> PyResult<()> {
        if !matches!(self.phase, Phase::Submitted) || reply != b"+" {
            return Err(self.failed(py)?);
        }
        self.phase = Phase::Accepted;
        Ok(())
    }

    fn append(&mut self, block: &Obj<'_>) -> PyResult<()> {
        if !matches!(self.phase, Phase::Accepted) || !self.body.append(block)? {
            return Err(self.failed(block.py())?);
        }
        Ok(())
    }

    fn copy_result(&self, destination: &Obj<'_>, types: &Obj<'_>, spool: &Obj<'_>) -> PyResult<()> {
        let py = destination.py();
        if !matches!(self.phase, Phase::Accepted) {
            return Err(self.failed(py)?);
        }
        let ext = types.get_item(self.operation.bind(py))?;
        let path = self
            .folder
            .bind(py)
            .call_method1("joinpath", (format!("result.{}", ext.extract::<&str>()?),))?;
        audio_worker_result(
            &path,
            destination,
            &spool.getattr("open_regular")?,
            spool.getattr("OUTPUT_MAX")?.extract()?,
            self.error.bind(py),
        )
    }

    fn take<'py>(&mut self, py: Python<'py>) -> PyResult<Bound<'py, PyBytes>> {
        if !matches!(self.phase, Phase::Accepted) {
            return Err(self.failed(py)?);
        }
        self.body.take(py)
    }

    #[getter]
    pub(super) fn cleanup(&self) -> bool {
        !matches!(self.phase, Phase::Submitted)
    }
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_class::<AudioTransfer>()?;
    Ok(())
}
