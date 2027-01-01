//! Поток ZIP_STORED. Возвращаем путь вместе с блоком для повторной проверки прав сервером.
use crate::media_stream::MediaBlocks;
use pyo3::IntoPyObjectExt;
use pyo3::exceptions::{PyFileNotFoundError, PyOSError};
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyIterator};

type Value<'py> = Bound<'py, PyAny>;
type Block<'py> = (Value<'py>, Value<'py>);

struct Member {
    path: Py<PyAny>,
    stream: Py<PyAny>,
    size: u64,
    blocks: Option<MediaBlocks>,
}

#[pyclass]
struct MediaArchive {
    entries: Py<PyIterator>,
    writer: Py<PyAny>,
    read: Py<PyAny>,
    strict: bool,
    chunk: usize,
    error: Py<PyAny>,
    member: Option<Member>,
    done: bool,
}

impl MediaArchive {
    fn release(&mut self, py: Python<'_>, error: Option<&PyErr>) -> PyResult<()> {
        if let Some(member) = self.member.take() {
            let stream = member.stream.bind(py);
            if let Some(error) = error {
                stream.call_method1(
                    "__exit__",
                    (error.get_type(py), error.value(py), error.traceback(py)),
                )?;
            } else {
                stream.call_method1("__exit__", (py.None(), py.None(), py.None()))?;
            }
        }
        Ok(())
    }

    fn advance<'py>(&mut self, py: Python<'py>) -> PyResult<Option<Block<'py>>> {
        if self.done {
            return Ok(None);
        }
        if let Some(member) = &mut self.member {
            let blocks = match &mut member.blocks {
                Some(blocks) => blocks,
                None => member.blocks.insert(MediaBlocks::new(
                    member.stream.bind(py),
                    member.size,
                    self.chunk,
                    true,
                )?),
            };
            if let Some(data) = blocks.__next__(py)? {
                return Ok(Some((member.path.bind(py).clone(), data)));
            }
            self.release(py, None)?;
        }
        let writer = self.writer.bind(py);
        for item in self.entries.bind(py).clone() {
            let (name, path, created): (Value, Value, Value) = item?.extract()?;
            if path.is_none() {
                let header = writer.call_method1("entry", (name, created, 0, 0))?;
                return Ok(Some((path, header)));
            }
            let opened = match self.read.bind(py).call1((&path,)) {
                Ok(value) => value,
                Err(e) if e.is_instance_of::<PyFileNotFoundError>(py) => {
                    if self.strict {
                        return Err(PyErr::from_value(
                            self.error.bind(py).call1(("файл архива не найден",))?,
                        ));
                    }
                    continue;
                }
                Err(e) => return Err(e),
            };
            let (stream, crc, size, _): (Value, u32, u64, Value) = opened.extract()?;
            stream.call_method0("__enter__")?;
            self.member = Some(Member {
                path: path.clone().unbind(),
                stream: stream.unbind(),
                size,
                blocks: None,
            });
            // Данные читаем с того же дескриптора только после выдачи заголовка.
            let header = writer.call_method1("entry", (name, created, crc, size))?;
            return Ok(Some((path, header)));
        }
        self.done = true;
        Ok(Some((
            py.None().into_bound(py),
            writer.call_method0("end")?,
        )))
    }
}

#[pymethods]
impl MediaArchive {
    #[new]
    fn new(
        entries: &Value<'_>,
        writer: Py<PyAny>,
        read: Py<PyAny>,
        strict: bool,
        chunk: usize,
        error: Py<PyAny>,
    ) -> PyResult<Self> {
        Ok(Self {
            entries: entries.try_iter()?.unbind(),
            writer,
            read,
            strict,
            chunk,
            error,
            member: None,
            done: false,
        })
    }

    fn __iter__(slf: PyRef<'_, Self>) -> PyRef<'_, Self> {
        slf
    }

    fn __next__<'py>(&mut self, py: Python<'py>) -> PyResult<Option<Block<'py>>> {
        match self.advance(py) {
            Ok(value) => Ok(value),
            Err(error) => {
                self.done = true;
                self.release(py, Some(&error))?;
                Err(error)
            }
        }
    }

    fn close(&mut self, py: Python<'_>) -> PyResult<()> {
        self.done = true;
        self.release(py, None)
    }
}

// В HTTP-ответ не передаём имя и путь файла из ошибки чтения.
fn storage<T>(py: Python<'_>, result: PyResult<T>) -> PyResult<T> {
    match result {
        Err(e) if e.is_instance_of::<PyOSError>(py) => {
            let app = py.import("media")?;
            app.getattr("log")?
                .call_method1("warning", ("archive: хранилище оборвало чтение",))?;
            Err(PyErr::from_value(app.call_method1(
                "StorageError",
                ("хранилище оборвало чтение",),
            )?))
        }
        other => other,
    }
}

#[pyclass(module = "studio_native._core")]
struct ArchiveStream {
    archive: MediaArchive,
    include_path: bool,
}

#[pymethods]
impl ArchiveStream {
    fn __iter__(slf: PyRef<'_, Self>) -> PyRef<'_, Self> {
        slf
    }

    fn __next__<'py>(&mut self, py: Python<'py>) -> PyResult<Option<Value<'py>>> {
        let next = storage(py, self.archive.__next__(py))?;
        match next {
            Some(pair) if self.include_path => pair.into_bound_py_any(py).map(Some),
            Some((_, block)) => Ok(Some(block)),
            None => Ok(None),
        }
    }

    fn close(&mut self, py: Python<'_>) -> PyResult<()> {
        storage(py, self.archive.close(py))
    }
}

#[pyfunction]
fn media_zip_stream(
    entries: &Value<'_>,
    zone: &Value<'_>,
    strict: bool,
    opener: &Value<'_>,
    include_path: bool,
) -> PyResult<ArchiveStream> {
    let py = entries.py();
    let app = py.import("media")?;
    let mut read = app.getattr("open_summed")?;
    if opener.is_truthy()? {
        read = py.import("functools")?.call_method(
            "partial",
            (read,),
            Some(&obj!(py, "opener"=>opener)),
        )?;
    }
    let archive = storage(
        py,
        MediaArchive::new(
            entries,
            app.call_method1("ZipWriter", (zone,))?.unbind(),
            read.unbind(),
            strict,
            app.getattr("CHUNK")?.extract()?,
            app.getattr("StorageError")?.unbind(),
        ),
    )?;
    Ok(ArchiveStream {
        archive,
        include_path,
    })
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(media_zip_stream, m)?)?;
    m.add_class::<MediaArchive>()?;
    Ok(())
}
