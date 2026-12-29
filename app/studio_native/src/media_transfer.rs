//! Потоковая запись на диск медиа и выдача записей ZIP с того же дескриптора.
use crate::{
    archive::ZipDirectory,
    bounded_body::media_references,
    disk_archive::zip_time,
    disk_resources::TransferBudget,
    media_persistence::{media_drop_stream, media_seek_archive},
    media_stream::media_temporary,
    sqlite::Obj,
};
use pyo3::exceptions::{PyFileNotFoundError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{PyBytes, PyDict, PySet, PyTuple};

type Registry<'py> = (Bound<'py, PyDict>, Bound<'py, PySet>, (String, String));
type Summed<'py> = (Obj<'py>, u32, u64, Option<String>);

// Включаются только ссылки на живой файл. У снимка владелец известен через chat_shares.
// Записи об удалении, происхождении и пересылке не удерживают содержимое на диске.
#[pyfunction]
fn media_reference_registry(py: Python<'_>) -> PyResult<Registry<'_>> {
    let references = obj!(py,
        "images"=>("media_id", "source_media_id", "mask_media_id"),
        "videos"=>("media_id", "source_media_id"),
        "attachments"=>("media_id",),
        "chat_media"=>("media_id",),
        "chat_project_files"=>("media_id",),
        "project_file_trash"=>("media_id",),
        "transcripts"=>("source_media_id", "result_media_id", "listen_media_id"),
        "voices"=>("media_id",),
        "voice_samples"=>("media_id",),
        "speeches"=>("media_id", "previous_media_id"),
        "scans"=>("source_media_id",),
        "scan_pages"=>("media_id",),
        "translations"=>("source_media_id",),
        "mcp_section_files"=>("media_id",),
        "transcript_files"=>("media_id",),
        "mcp_gallery_trash"=>("media_id", "source_media_id"),
        "chat_share_files"=>("media_id",)
    );
    let excluded = PySet::new(
        py,
        [
            ("project_index_failures", "media_id"),
            ("purge", "media_id"),
            ("mcp_media_uploads", "chat_media_id"),
            ("protected_chat_media", "media_id"),
            ("chat_result_media", "media_id"),
        ],
    )?;
    let queries = media_references(&references)?;
    Ok((references, excluded, queries))
}

// Шаги выполняются последовательно в пуле. При отмене Python дожидается начатого
// шага, после чего abort закрывает дескриптор, даже если отменили само открытие.
#[pyclass(module = "studio_native._core")]
struct MediaStreamWriter {
    file: Py<PyAny>,
    tmp: Py<PyAny>,
    output: Option<Py<PyAny>>,
    budget: TransferBudget,
}

#[pymethods]
impl MediaStreamWriter {
    #[new]
    fn new(file: &Obj<'_>, limit: i128) -> PyResult<Self> {
        Ok(Self {
            file: file.clone().unbind(),
            tmp: media_temporary(file)?.unbind(),
            output: None,
            budget: TransferBudget::new(limit, 0),
        })
    }

    fn prepare(&self, py: Python<'_>) -> PyResult<()> {
        let options = obj!(py,"parents"=>true,"exist_ok"=>true);
        self.file
            .bind(py)
            .getattr("parent")?
            .call_method("mkdir", (), Some(&options))?;
        Ok(())
    }

    fn open(&mut self, opener: &Obj<'_>) -> PyResult<()> {
        self.output = Some(opener.call1((self.tmp.bind(opener.py()), "wb"))?.unbind());
        Ok(())
    }

    fn write(&mut self, chunk: &Obj<'_>, limit_error: &Obj<'_>) -> PyResult<()> {
        if !self.budget.accept(chunk)? {
            return Err(PyErr::from_value(
                limit_error.call1(("файл больше предела",))?,
            ));
        }
        let file = self
            .output
            .as_ref()
            .ok_or_else(|| PyValueError::new_err("closed"))?;
        file.bind(chunk.py()).call_method1("write", (chunk,))?;
        Ok(())
    }

    fn close(&mut self, py: Python<'_>) -> PyResult<()> {
        if let Some(output) = self.output.as_ref() {
            output.bind(py).call_method0("close")?;
            self.output = None;
        }
        Ok(())
    }

    fn publish(&self, replace: &Obj<'_>) -> PyResult<i128> {
        let py = replace.py();
        replace.call1((self.tmp.bind(py), self.file.bind(py)))?;
        Ok(self.budget.size)
    }

    fn abort(&mut self, py: Python<'_>) -> PyResult<()> {
        let output = self.output.take().unwrap_or_else(|| py.None());
        let files = PyTuple::new(py, [self.tmp.bind(py), self.file.bind(py)])?;
        media_drop_stream(output.bind(py), &files)
    }
}

#[pyfunction]
fn media_archive_probe(directory: &Obj<'_>, relative: &Obj<'_>) -> PyResult<()> {
    let file = directory.call_method1("joinpath", (relative,))?;
    match file.call_method0("stat") {
        Err(err) if err.is_instance_of::<PyFileNotFoundError>(directory.py()) => {
            directory.call_method0("stat")?;
        }
        result => {
            result?;
        }
    }
    Ok(())
}

#[pyfunction]
fn media_open_archive<'py>(
    path: &Obj<'py>,
    chunk: isize,
    sha: bool,
    opener: &Obj<'py>,
    open: &Obj<'py>,
) -> PyResult<Summed<'py>> {
    let py = path.py();
    let owner = if opener.is_truthy()? {
        opener.call1((path,))?
    } else {
        open.call1((path, "rb"))?
    };
    let stream = owner.call_method0("__enter__")?;
    match media_seek_archive(&stream, chunk, sha) {
        Ok(sums) => Ok(sums),
        Err(error) => {
            owner.call_method1(
                "__exit__",
                (error.get_type(py), error.value(py), error.traceback(py)),
            )?;
            Err(error)
        }
    }
}

#[pyclass(module = "studio_native._core")]
struct MediaZipWriter {
    #[pyo3(get)]
    zone: Py<PyAny>,
    #[pyo3(get)]
    directory: Py<ZipDirectory>,
}

#[pymethods]
impl MediaZipWriter {
    #[new]
    fn new(zone: &Obj<'_>) -> PyResult<Self> {
        let py = zone.py();
        let limit = py.import("media")?.getattr("ZIP64_AT")?.extract()?;
        Ok(Self {
            zone: zone.clone().unbind(),
            directory: Py::new(py, ZipDirectory::new(limit))?,
        })
    }

    #[getter]
    fn count(&self, py: Python<'_>) -> PyResult<u64> {
        Ok(self.directory.bind(py).try_borrow()?.count)
    }

    fn entry<'py>(
        &self,
        py: Python<'py>,
        name: &str,
        created: f64,
        crc: u32,
        size: u64,
    ) -> PyResult<Bound<'py, PyBytes>> {
        let dos = zip_time(created, self.zone.bind(py))?;
        self.directory
            .bind(py)
            .try_borrow_mut()?
            .entry(py, name, dos, crc, size)
    }

    fn end<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyBytes>> {
        self.directory.bind(py).try_borrow()?.end(py)
    }
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(media_reference_registry, m)?)?;
    m.add_class::<MediaStreamWriter>()?;
    m.add_function(wrap_pyfunction!(media_archive_probe, m)?)?;
    m.add_function(wrap_pyfunction!(media_open_archive, m)?)?;
    m.add_class::<MediaZipWriter>()
}
