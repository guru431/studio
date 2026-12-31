//! Порядок проверок между порциями ZIP. В потоке нет курсора и второго экземпляра данных.
use crate::archive_index::export_info;
use crate::archive_store::archive_readable;
use crate::archive_stream::{ArchiveRecords, archive_file_header, archive_source};
use crate::async_task::{Io, Task, Value};
use crate::export_state::export_limits;
use crate::sqlite::Obj;
use pyo3::exceptions::PyFileNotFoundError;
use pyo3::exceptions::PyOSError;
use pyo3::prelude::*;
use pyo3::types::PyString;
use pyo3::types::{PyDict, PyList};

type Triple<'py> = (Obj<'py>, Obj<'py>, Obj<'py>);

#[pyclass(module = "studio_native._core")]
struct ArchiveDelivery {
    uid: Py<PyAny>,
    db: Py<PyAny>,
    files: Py<PyAny>,
    out: Py<PyAny>,
    digest: Py<PyAny>,
    live: Py<PyAny>,
    revoked: Py<PyAny>,
    policy: Py<PyAny>,
    protected: Py<PyAny>,
    left: u64,
}

impl ArchiveDelivery {
    fn deny<T>(&self, py: Python<'_>) -> PyResult<T> {
        Err(PyErr::from_value(self.revoked.bind(py).call0()?))
    }

    fn readable<'py>(&self, value: &Obj<'py>, scope: Triple<'py>) -> PyResult<()> {
        let py = value.py();
        self.check(py)?;
        let (ids, chat, table) = scope;
        if !archive_readable(
            self.db.bind(py),
            self.uid.bind(py),
            self.files.bind(py),
            value,
            &ids,
            &chat,
            &table,
            self.policy.bind(py),
        )? {
            return self.deny(py);
        }
        Ok(())
    }
}

#[pymethods]
impl ArchiveDelivery {
    #[new]
    fn new(
        db: Py<PyAny>,
        uid: Py<PyAny>,
        files: Py<PyAny>,
        out: Py<PyAny>,
        session: Triple<'_>,
        policy: Py<PyAny>,
        protected: Py<PyAny>,
    ) -> Self {
        let (digest, live, revoked) = session;
        Self {
            db,
            uid,
            files,
            out,
            digest: digest.unbind(),
            live: live.unbind(),
            revoked: revoked.unbind(),
            policy,
            protected,
            left: 0,
        }
    }

    fn check(&self, py: Python<'_>) -> PyResult<()> {
        let digest = self.digest.bind(py);
        if !digest.is_none()
            && !self
                .live
                .bind(py)
                .call1((digest, self.uid.bind(py)))?
                .is_truthy()?
        {
            return self.deny(py);
        }
        Ok(())
    }

    fn record<'py>(
        &self,
        name: &Obj<'py>,
        now: &Obj<'py>,
        value: &Obj<'py>,
        scope: Triple<'py>,
        sums: (u32, usize, Obj<'py>),
        listed: bool,
    ) -> PyResult<Obj<'py>> {
        let py = value.py();
        self.readable(value, scope)?;
        let (crc, size, digest) = sums;
        if listed {
            self.files.bind(py).call_method1("entry", (name, digest))?;
        }
        self.out
            .bind(py)
            .call_method1("entry", (name, now, crc, size))
    }

    fn release<'py>(&self, value: &Obj<'py>, scope: Triple<'py>) -> PyResult<()> {
        self.readable(value, scope)?;
        self.files.bind(value.py()).call_method0("released")?;
        Ok(())
    }

    fn media_header<'py>(
        &mut self,
        row: &Obj<'py>,
        paths: &Obj<'py>,
        crc: u32,
        size: u64,
    ) -> PyResult<Option<Obj<'py>>> {
        let py = row.py();
        self.check(py)?;
        let header = archive_file_header(
            self.uid.bind(py),
            self.files.bind(py),
            row,
            paths,
            self.out.bind(py),
            (crc, size),
            self.protected.bind(py),
        )?;
        self.left = if header.is_some() { size } else { 0 };
        Ok(header)
    }

    fn read_size(&self, py: Python<'_>, maximum: u64) -> PyResult<u64> {
        if self.left > 0 {
            self.check(py)?;
        }
        Ok(maximum.min(self.left))
    }

    fn block(&mut self, row: &Obj<'_>, block: &Obj<'_>) -> PyResult<()> {
        let py = row.py();
        self.check(py)?;
        if self
            .protected
            .bind(py)
            .call1((self.uid.bind(py), row.get_item("id")?))?
            .is_truthy()?
        {
            return self.deny(py);
        }
        let count = block.len()? as u64;
        if count == 0 {
            return Err(PyOSError::new_err("файл стал короче"));
        }
        self.left = self
            .left
            .checked_sub(count)
            .ok_or_else(|| PyOSError::new_err("размер файла изменился"))?;
        Ok(())
    }

    fn end<'py>(&self, py: Python<'py>) -> PyResult<Obj<'py>> {
        self.check(py)?;
        self.out.bind(py).call_method0("end")
    }
}

#[pyfunction]
pub(super) fn archive_issue<'py>(
    tickets: &Bound<'py, PyDict>,
    uid: i64,
    sections: &Obj<'py>,
    rows: &Bound<'py, PyList>,
    timing: (f64, f64, usize),
    token: &Obj<'py>,
    summary: &Obj<'py>,
) -> PyResult<Bound<'py, PyDict>> {
    let (now, ttl, keep) = timing;
    let id = token.call1((18,))?.extract::<String>()?;
    tickets.set_item(&id, (uid, sections, now))?;
    export_limits(tickets, Some(uid), now, ttl, keep)?;
    export_info(&id, rows, &summary.call1((uid, sections))?)
}

#[pyfunction]
pub(super) fn archive_response<'py>(
    running: &Bound<'py, PyDict>,
    uid: i64,
    selected: &Obj<'py>,
    rows: &Obj<'py>,
    digest: &Obj<'py>,
    lifecycle: Triple<'py>,
    http: (Obj<'py>, Obj<'py>, Obj<'py>, Obj<'py>),
) -> PyResult<Obj<'py>> {
    let py = running.py();
    let (stream, release, finalize) = lifecycle;
    let (media, response, now, log) = http;
    let mark = py.import("builtins")?.getattr("object")?.call0()?;
    running.set_item(uid, &mark)?;
    let open = || -> PyResult<_> {
        let body = stream.call(
            (uid, selected, rows, &mark),
            Some(&obj!(py,"session_digest"=>digest)),
        )?;
        finalize.call1((&body, &release, uid, &mark))?;
        log.call_method1("info", ("export: %d файлов", rows.len()?))?;
        let date = py.import("datetime")?.getattr("datetime")?.call_method1(
            "fromtimestamp",
            (now.call0()?, media.call_method1("user_zone", (uid,))?),
        )?;
        let day = date.call_method1("strftime", ("%Y-%m-%d",))?;
        let name = media.call_method1("disposition", (format!("studio-export-{day}.zip"),))?;
        let headers = obj!(py,"Content-Disposition"=>name,"Cache-Control"=>"no-store","X-Content-Type-Options"=>"nosniff");
        response.call(
            (body,),
            Some(&obj!(py,"media_type"=>"application/zip","headers"=>headers)),
        )
    };
    let result = open();
    if result.is_err() {
        release.call1((uid, mark))?;
    }
    result
}

// Между заголовком и данными читатель может закрыть сессию или изменить права.
#[derive(Default)]
struct Scope {
    ids: Option<Value>,
    chat: Option<Value>,
    table: Option<String>,
}

impl Scope {
    fn bind<'py>(&self, py: Python<'py>) -> PyResult<Triple<'py>> {
        (self.ids.as_ref(), self.chat.as_ref(), self.table.as_deref())
            .into_pyobject(py)?
            .extract()
    }
}

struct Export {
    delivery: ArchiveDelivery,
    paths: Value,
    now: Value,
    chunk: u64,
}

impl Export {
    async fn entry(
        &self,
        io: &Io,
        name: &str,
        value: Value,
        scope: Scope,
        listed: bool,
    ) -> PyResult<()> {
        let packed = io
            .wait(|py| {
                py.import("asyncio")?.call_method1(
                    "to_thread",
                    (py.import("takeout")?.getattr("_pack")?, &value),
                )
            })
            .await?;
        let (header, data) = Python::attach(|py| -> PyResult<_> {
            let (data, crc, digest): (Value, u32, Obj<'_>) = packed.into_bound(py).extract()?;
            let header = self.delivery.record(
                PyString::new(py, name).as_any(),
                self.now.bind(py),
                value.bind(py),
                scope.bind(py)?,
                (crc, data.bind(py).len()?, digest),
                listed,
            )?;
            Ok((header.unbind(), data))
        })?;
        io.emit(header).await?;
        Python::attach(|py| self.delivery.release(value.bind(py), scope.bind(py)?))?;
        io.emit(data).await
    }

    async fn documents(&self, io: &Io, uid: i64, sections: &Value) -> PyResult<()> {
        let mut records = Python::attach(|py| {
            let t = py.import("takeout")?;
            ArchiveRecords::new(
                self.delivery.db.clone_ref(py),
                uid,
                sections.bind(py),
                self.delivery.files.clone_ref(py),
                (
                    t.getattr("TABLES")?.cast_into()?,
                    t.getattr("MCP_GALLERIES")?.cast_into()?,
                    t.getattr("_LIVE_MCP_RECORDS")?,
                ),
                (
                    t.getattr("_chat_projects")?.unbind(),
                    t.getattr("_chat")?.unbind(),
                    t.getattr("_pages")?.unbind(),
                    t.getattr("_mcp_pages")?.unbind(),
                    t.getattr("workspace")?.getattr("doc")?.unbind(),
                ),
            )
        })?;
        while let Some((name, data, scope)) = Python::attach(|py| {
            records.__next__(py).map(|row| {
                row.map(|(name, data, chat, ids, table)| {
                    (
                        name,
                        data.unbind(),
                        Scope {
                            ids: ids.map(Bound::unbind),
                            chat: chat.map(Bound::unbind),
                            table,
                        },
                    )
                })
            })
        })? {
            self.entry(io, &name, data, scope, true).await?;
        }
        Ok(())
    }

    async fn send_file(
        &mut self,
        io: &Io,
        row: &Value,
        file: &Value,
        crc: u32,
        size: u64,
    ) -> PyResult<bool> {
        let header = Python::attach(|py| {
            self.delivery
                .media_header(row.bind(py), self.paths.bind(py), crc, size)
                .map(|v| v.map(Bound::unbind))
        })?;
        let Some(header) = header else {
            return Ok(false);
        };
        io.emit(header).await?;
        loop {
            let length = Python::attach(|py| self.delivery.read_size(py, self.chunk))?;
            if length == 0 {
                return Ok(true);
            }
            let block = io
                .wait(|py| {
                    py.import("async_file")?
                        .call_method1("file_io", (file.getattr(py, "read")?, length))
                })
                .await?;
            Python::attach(|py| self.delivery.block(row.bind(py), block.bind(py)))?;
            io.emit(block).await?;
        }
    }

    async fn media(&mut self, io: &Io, rows: &Value) -> PyResult<()> {
        let count = Python::attach(|py| rows.bind(py).len())?;
        for i in 0..count {
            let (row, source) = Python::attach(|py| -> PyResult<_> {
                let row = rows.bind(py).get_item(i)?;
                let delivery = &self.delivery;
                let dir = py.import("state")?.getattr("CFG")?.getattr("media_dir")?;
                let source = archive_source(
                    delivery.db.bind(py),
                    delivery.uid.bind(py),
                    delivery.files.bind(py),
                    &row,
                    &dir,
                    delivery.protected.bind(py),
                )?;
                Ok((row.unbind(), source.map(Bound::unbind)))
            })?;
            let Some(source) = source else { continue };
            let opened = io
                .wait(|py| {
                    let files = py.import("async_file")?;
                    files.call_method(
                        "file_io",
                        (
                            py.import("media")?.getattr("open_summed")?,
                            source,
                            self.chunk,
                            true,
                        ),
                        Some(&obj!(py,"dispose"=>files.getattr("discard_summed")?)),
                    )
                })
                .await;
            let (file, crc, size, digest): (Value, u32, u64, Value) = match opened {
                Ok(data) => Python::attach(|py| data.extract(py))?,
                Err(e) if Python::attach(|py| e.is_instance_of::<PyFileNotFoundError>(py)) => {
                    // Отмонтированное хранилище прерывает весь архив.
                    io.wait(|py| {
                        py.import("asyncio")?.call_method1(
                            "to_thread",
                            (py.import("state")?
                                .getattr("CFG")?
                                .getattr("media_dir")?
                                .getattr("stat")?,),
                        )
                    })
                    .await?;
                    Python::attach(|py| {
                        self.delivery
                            .files
                            .bind(py)
                            .call_method1("absent", (row.bind(py).get_item("id")?,))
                            .map(drop)
                    })?;
                    continue;
                }
                Err(e) => return Err(e),
            };
            let sent = self.send_file(io, &row, &file, crc, size).await;
            io.wait(|py| {
                py.import("async_file")?
                    .call_method1("file_io", (file.getattr(py, "close")?,))
            })
            .await?;
            if sent? {
                Python::attach(|py| {
                    self.delivery
                        .files
                        .bind(py)
                        .call_method1("file", (row, size, digest))
                        .map(drop)
                })?;
            }
        }
        Ok(())
    }

    async fn write(&mut self, io: &Io, uid: i64, sections: Value, rows: Value) -> PyResult<()> {
        let start = Python::attach(|py| -> PyResult<_> {
            self.delivery.check(py)?;
            let t = py.import("takeout")?;
            let settings = t.call_method1("_settings", (uid,))?;
            if settings.is_none() {
                return Ok(None);
            }
            let profile = settings.get_item("profile")?;
            let user =
                obj!(py,"login"=>profile.get_item("login")?,"name"=>profile.get_item("name")?);
            let readme = t.getattr("README")?.call_method1("encode", ("utf-8",))?;
            Ok(Some((readme.unbind(), settings.unbind(), user.unbind())))
        })?;
        let Some((readme, settings, user)) = start else {
            return Ok(());
        };
        self.entry(io, "README.txt", readme, Scope::default(), true)
            .await?;
        self.entry(io, "settings.json", settings, Scope::default(), true)
            .await?;
        self.documents(io, uid, &sections).await?;
        if let Err(e) = self.media(io, &rows).await {
            return Python::attach(|py| {
                if !e.is_instance_of::<PyOSError>(py) {
                    return Err(e);
                }
                py.import("takeout")?
                    .getattr("log")?
                    .call_method1("warning", ("export: хранилище оборвало чтение",))?;
                Err(PyErr::from_value(py.import("media")?.call_method1(
                    "StorageError",
                    ("хранилище оборвало чтение",),
                )?))
            });
        }
        let manifest = Python::attach(|py| {
            self.delivery
                .files
                .bind(py)
                .call_method1(
                    "manifest",
                    (
                        py.import("db")?.getattr("VERSION")?,
                        &self.now,
                        user,
                        sections,
                    ),
                )
                .map(Bound::unbind)
        })?;
        self.entry(io, "manifest.json", manifest, Scope::default(), false)
            .await?;
        let directory = Python::attach(|py| self.delivery.end(py).map(Bound::unbind))?;
        io.emit(directory).await
    }
}

#[pyfunction]
fn archive_stream(uid: i64, sections: Value, rows: Value, mark: Value, digest: Value) -> Task {
    Task::new(move |io| async move {
        let export = Python::attach(|py| -> PyResult<_> {
            let t = py.import("takeout")?;
            let media = t.getattr("media")?;
            let writer =
                media.call_method1("ZipWriter", (media.call_method1("user_zone", (uid,))?,))?;
            let now = py.import("clock")?.call_method0("NOW")?;
            let paths = t.call_method1("_file_names", (&rows,))?;
            let protected = t
                .getattr("chat_project_files")?
                .getattr("protected_media")?;
            let files = t
                .getattr("core")?
                .call_method1("ArchiveIndex", (uid, &paths, &protected))?;
            let delivery = ArchiveDelivery::new(
                py.import("state")?.getattr("DB")?.unbind(),
                uid.into_pyobject(py)?.into_any().unbind(),
                files.unbind(),
                writer.unbind(),
                (
                    digest.into_bound(py),
                    t.getattr("lock_policy")?.getattr("stream_live")?,
                    t.getattr("_Revoked")?,
                ),
                t.getattr("protected_policy")?
                    .getattr("record_sql")?
                    .unbind(),
                protected.unbind(),
            );
            Ok(Export {
                delivery,
                paths: paths.unbind(),
                now: now.unbind(),
                chunk: t.getattr("CHUNK")?.extract()?,
            })
        });
        let result = match export {
            Ok(mut export) => export.write(&io, uid, sections, rows).await,
            Err(e) => Err(e),
        };
        Python::attach(|py| {
            let t = py.import("takeout")?;
            t.call_method1("_release", (uid, mark))?;
            if let Err(e) = result {
                if !e.is_instance(py, &t.getattr("_Revoked")?) {
                    return Err(e);
                }
            }
            Ok(py.None())
        })
    })
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(archive_stream, m)?)?;
    m.add_class::<ArchiveDelivery>()?;
    m.add_function(wrap_pyfunction!(archive_issue, m)?)?;
    m.add_function(wrap_pyfunction!(archive_response, m)?)?;
    Ok(())
}
