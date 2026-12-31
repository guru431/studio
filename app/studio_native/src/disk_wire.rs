//! ZIP_STORED для WebDAV. Длина и CRC поступают после данных.
//! Первый блок содержит заголовок, остальные выдаются без копирования.
use crate::archive::ZipDirectory;
use crate::async_task::{Io, Task, Value as Owned};
use crate::disk_archive::zip_time;
use crate::disk_resources::disk_archive_member;
use crc32fast::Hasher;
use pyo3::IntoPyObjectExt;
use pyo3::exceptions::{PyUnicodeEncodeError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{PyBytes, PyDict, PyList, PySet};

type Value<'py> = Bound<'py, PyAny>;
type Bytes<'py> = Bound<'py, PyBytes>;
type Entry<'py> = (Value<'py>, Option<Bytes<'py>>);

const FILE_TIME: (u16, u16) = (0, 33);
const DESCRIPTOR: [u8; 4] = 0x08074b50u32.to_le_bytes();
const TOO_LARGE: (u16, &str, &str) = (
    413,
    "yandex_disk_size",
    "Общий размер файлов архива превышает 2 ГиБ",
);

struct File {
    name: String,
    header: Vec<u8>,
    overhead: usize,
    size: u64,
    crc: Hasher,
}

#[pyclass]
struct DiskZip {
    directory: ZipDirectory,
    left: u64,
    file: Option<File>,
    index: usize,
    prefix: usize,
}

fn invalid_entry() -> PyErr {
    PyValueError::new_err("ZIP entry")
}

#[pymethods]
impl DiskZip {
    #[new]
    fn new(maximum: u64) -> Self {
        Self {
            directory: ZipDirectory::streaming(1 << 31),
            left: maximum,
            file: None,
            index: 0,
            prefix: 0,
        }
    }

    // У плана до 10 000 путей. Строим имя только текущей записи.
    fn next_entry<'py>(
        &mut self,
        items: &Bound<'py, PyList>,
        request: &Value<'py>,
        row: &Value<'py>,
        check: &Value<'py>,
        now: &Value<'py>,
    ) -> PyResult<Option<Entry<'py>>> {
        if self.index >= items.len() {
            return Ok(None);
        }
        let item = items.get_item(self.index)?;
        if self.index == 0 {
            self.prefix = item.get_item(0)?.len()?.saturating_sub(1);
        }
        let (parts, folder, name) = disk_archive_member(&item, self.prefix)?;
        let header = if folder {
            check.call1((request, row))?;
            let py = items.py();
            let dos = zip_time(now.call0()?.extract()?, &py.None().into_bound(py))?;
            Some(self.folder(py, &name, dos)?)
        } else {
            self.begin(&name)?;
            None
        };
        self.index += 1;
        Ok(Some((parts, header)))
    }

    fn folder<'py>(
        &mut self,
        py: Python<'py>,
        name: &str,
        dos: (u16, u16),
    ) -> PyResult<Bytes<'py>> {
        if self.file.is_some() || !name.ends_with('/') {
            return Err(invalid_entry());
        }
        let mut local = self.directory.header(name, dos, 0, 0)?;
        local.extend_from_slice(&DESCRIPTOR);
        local.extend_from_slice(&[0; 12]);
        self.directory.commit(name, dos, 0, 0, local.len())?;
        Ok(PyBytes::new(py, &local))
    }

    fn begin(&mut self, name: &str) -> PyResult<()> {
        if self.file.is_some() || name.ends_with('/') {
            return Err(invalid_entry());
        }
        let header = self.directory.header(name, FILE_TIME, 0, 0)?;
        self.file = Some(File {
            name: name.to_owned(),
            overhead: header.len() + 24,
            header,
            size: 0,
            crc: Hasher::new(),
        });
        Ok(())
    }

    #[pyo3(signature=(data, fail=None))]
    fn push<'py>(
        &mut self,
        data: Bytes<'py>,
        fail: Option<&Value<'py>>,
    ) -> PyResult<Option<Bytes<'py>>> {
        let file = self.file.as_mut().ok_or_else(invalid_entry)?;
        let bytes = data.as_bytes();
        let size = bytes.len() as u64;
        if size > self.left {
            if let Some(reject) = fail {
                reject.call1(TOO_LARGE)?;
            }
            return Ok(None);
        }
        self.left -= size;
        file.size += size;
        data.py().detach(|| file.crc.update(bytes));
        if file.header.is_empty() {
            return Ok(Some(data));
        }
        let header = std::mem::take(&mut file.header);
        PyBytes::new_with(data.py(), header.len() + bytes.len(), |out| {
            let (prefix, body) = out.split_at_mut(header.len());
            prefix.copy_from_slice(&header);
            body.copy_from_slice(bytes);
            Ok(())
        })
        .map(Some)
    }

    fn finish<'py>(&mut self, py: Python<'py>) -> PyResult<Bytes<'py>> {
        let file = self.file.take().ok_or_else(invalid_entry)?;
        let crc = file.crc.finalize();
        let mut tail = file.header;
        tail.extend_from_slice(&DESCRIPTOR);
        tail.extend_from_slice(&crc.to_le_bytes());
        tail.extend_from_slice(&file.size.to_le_bytes());
        tail.extend_from_slice(&file.size.to_le_bytes());
        self.directory
            .commit(&file.name, FILE_TIME, crc, file.size, file.overhead)?;
        Ok(PyBytes::new(py, &tail))
    }

    fn close<'py>(&mut self, py: Python<'py>) -> PyResult<Bytes<'py>> {
        if self.file.is_some() {
            return Ok(PyBytes::new(py, b""));
        }
        self.directory.end(py)
    }
}

#[pyfunction]
pub(super) fn disk_connection_query<'py>(
    uid: i64,
    account: &Value<'py>,
) -> PyResult<(&'static str, Value<'py>)> {
    if account.is_none() {
        Ok((
            "SELECT id, secret_enc FROM yandex_disk_connections WHERE user_id = ? ORDER BY id",
            (uid,).into_bound_py_any(account.py())?,
        ))
    } else {
        Ok((
            "SELECT id, secret_enc FROM yandex_disk_connections WHERE user_id = ? AND id = ?",
            (uid, account).into_bound_py_any(account.py())?,
        ))
    }
}

#[pyfunction]
pub(super) fn disk_account_write<'py>(
    uid: i64,
    previous: &Value<'py>,
    encrypted: &Value<'py>,
) -> PyResult<(&'static str, Value<'py>)> {
    if previous.is_none() {
        Ok((
            "INSERT INTO yandex_disk_connections(user_id, secret_enc) VALUES (?, ?)",
            (uid, encrypted).into_bound_py_any(previous.py())?,
        ))
    } else {
        Ok((
            "UPDATE yandex_disk_connections SET secret_enc = ? WHERE user_id = ? AND id = ?",
            (encrypted, uid, previous.get_item("id")?).into_bound_py_any(previous.py())?,
        ))
    }
}

#[pyfunction]
pub(super) fn disk_archive_error(
    error: &Value<'_>,
    selecting: bool,
) -> PyResult<(u16, &'static str, &'static str)> {
    let code = error.str()?.into_any();
    Ok(
        if error.is_instance_of::<PyUnicodeEncodeError>() || code.eq("path")? {
            (
                422,
                "yandex_disk_path",
                "Недопустимое имя или путь на Яндекс Диске",
            )
        } else if selecting {
            (422, "yandex_disk_input", "Проверьте данные Яндекс Диска")
        } else if code.eq("size")? {
            TOO_LARGE
        } else {
            (
                413,
                "yandex_disk_size",
                "Слишком много файлов или уровней папок для архива",
            )
        },
    )
}

#[pyfunction]
fn disk_download_error(held: &Value<'_>, detail: &Value<'_>, cancelled: bool) -> PyResult<()> {
    held.setattr("status", "error")?;
    if cancelled {
        held.setattr("error", "Скачивание прервано")
    } else if detail.is_none() {
        held.setattr("error", "Яндекс Диск не выполнил запрос")
    } else {
        held.setattr("error", detail.get_item("message")?)
    }
}

#[pyfunction]
pub(super) fn disk_download_failure<'py>(
    held: &Value<'py>,
    error: &Value<'py>,
    started: bool,
) -> PyResult<Value<'py>> {
    let py = held.py();
    let app = py.import("yandex_disk")?;
    let cancelled = error.is_instance(&app.getattr("asyncio")?.getattr("CancelledError")?)?;
    let http = app.getattr("HTTPException")?;
    let local = error.is_instance(&http)?;
    let detail = if local {
        error.getattr("detail")?
    } else {
        py.None().into_bound(py)
    };
    disk_download_error(held, &detail, cancelled)?;
    if cancelled {
        return Ok(error.clone());
    }
    if started {
        return app
            .getattr("media")?
            .call_method1("StorageError", ("WebDAV download interrupted",));
    }
    if local {
        return Ok(error.clone());
    }
    http.call1((
        502,
        obj!(py,"code"=>"yandex_disk_upstream","message"=>held.getattr("error")?),
    ))
}

#[pyfunction]
pub(super) fn disk_upload_slot(uploads: &Bound<'_, PySet>, uid: i64) -> PyResult<bool> {
    if uploads.len() >= 8 || uploads.contains(uid)? {
        return Ok(false);
    }
    uploads.add(uid)?;
    Ok(true)
}

#[pyfunction]
pub(super) fn disk_archive_listing(items: &Value<'_>) -> PyResult<bool> {
    for item in items.try_iter()? {
        if !item?.get_item(1)?.is_truthy()? {
            return Ok(true);
        }
    }
    Ok(false)
}

#[pyfunction]
pub(super) fn disk_archive_needed(items: &Value<'_>) -> PyResult<bool> {
    Ok(items.len()? > 1 || items.get_item(0)?.get_item(1)?.is_truthy()?)
}

impl DiskZip {
    async fn copy(&mut self, io: &Io, source: &Owned) -> PyResult<()> {
        while let Some(block) = io.next(source).await? {
            let bytes = Python::attach(|py| -> PyResult<_> {
                let data = block.into_bound(py).cast_into::<PyBytes>()?;
                let fail = py.import("yandex_disk")?.getattr("fail")?;
                self.push(data, Some(&fail))?
                    .ok_or_else(invalid_entry)
                    .map(|v| v.into_any().unbind())
            })?;
            io.emit(bytes).await?;
        }
        Ok(())
    }

    async fn write(
        &mut self,
        io: &Io,
        request: Owned,
        row: Owned,
        auth: Owned,
        items: Owned,
    ) -> PyResult<()> {
        loop {
            let entry = Python::attach(|py| {
                self.next_entry(
                    items.bind(py).cast()?,
                    request.bind(py),
                    row.bind(py),
                    &py.import("yandex_disk")?.getattr("check_connection")?,
                    &py.import("clock")?.getattr("NOW")?,
                )
                .map(|pair| pair.map(|(parts, header)| (parts.unbind(), header.map(Bound::unbind))))
            })?;
            let Some((parts, header)) = entry else {
                return Ok(());
            };
            if let Some(header) = header {
                io.emit(header.into_any()).await?;
                continue;
            }
            let source = Python::attach(|py| {
                py.import("yandex_disk")?
                    .call_method1("disk_bytes", (&request, &row, &auth, parts))
                    .map(Bound::unbind)
            })?;
            let result = self.copy(io, &source).await;
            io.wait(|py| source.bind(py).call_method0("aclose")).await?;
            result?;
            let end = Python::attach(|py| self.finish(py).map(|v| v.into_any().unbind()))?;
            io.emit(end).await?;
        }
    }
}

#[pyfunction]
fn disk_zip_stream(request: Owned, row: Owned, auth: Owned, items: Owned, maximum: u64) -> Task {
    Task::new(move |io| async move {
        let mut archive = DiskZip::new(maximum);
        let sent = archive.write(&io, request, row, auth, items).await;
        let directory = Python::attach(|py| archive.close(py).map(|v| v.into_any().unbind()))?;
        sent?;
        io.emit(directory).await?;
        Ok(Python::attach(|py| py.None()))
    })
}

async fn content(io: &Io, first: Owned, source: &Owned, held: &Owned) -> PyResult<()> {
    io.emit(first).await?;
    while let Some(block) = io.next(source).await? {
        Python::attach(|py| held.setattr(py, "touched", py.import("clock")?.call_method0("NOW")?))?;
        io.emit(block).await?;
    }
    Python::attach(|py| held.setattr(py, "status", "done"))
}

#[pyfunction]
pub(super) fn disk_file_stream(held: Owned, source: Owned, first: Owned) -> Task {
    Task::new(move |io| async move {
        let sent = content(&io, first, &source, &held).await.or_else(|e| {
            Python::attach(|py| {
                let app = py.import("yandex_disk")?;
                if e.is_instance(py, &app.getattr("HTTPException")?)
                    || e.is_instance(py, &py.import("httpx")?.getattr("HTTPError")?)
                {
                    return Err(PyErr::from_value(disk_download_failure(
                        held.bind(py),
                        e.value(py),
                        true,
                    )?));
                }
                Err(e)
            })
        });
        io.wait(|py| {
            held.bind(py)
                .call_method1("finish", (py.import("clock")?.call_method0("NOW")?,))?;
            source.bind(py).call_method0("aclose")
        })
        .await?;
        sent?;
        Ok(Python::attach(|py| py.None()))
    })
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(disk_zip_stream, m)?)?;
    m.add_function(wrap_pyfunction!(disk_file_stream, m)?)?;
    m.add_function(wrap_pyfunction!(disk_connection_query, m)?)?;
    m.add_function(wrap_pyfunction!(disk_account_write, m)?)?;
    m.add_function(wrap_pyfunction!(disk_archive_error, m)?)?;
    m.add_function(wrap_pyfunction!(disk_download_error, m)?)?;
    m.add_function(wrap_pyfunction!(disk_download_failure, m)?)?;
    m.add_function(wrap_pyfunction!(disk_upload_slot, m)?)?;
    m.add_function(wrap_pyfunction!(disk_archive_listing, m)?)?;
    m.add_function(wrap_pyfunction!(disk_archive_needed, m)?)?;
    m.add_class::<DiskZip>()?;
    Ok(())
}
