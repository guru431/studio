//! Порядок проверок между порциями ZIP. В потоке нет курсора и второго экземпляра данных.
use crate::archive_index::export_info;
use crate::archive_store::archive_readable;
use crate::archive_stream::archive_file_header;
use crate::export_state::export_limits;
use crate::sqlite::Obj;
use pyo3::exceptions::PyOSError;
use pyo3::prelude::*;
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
fn archive_issue<'py>(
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
fn archive_response<'py>(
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

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_class::<ArchiveDelivery>()?;
    m.add_function(wrap_pyfunction!(archive_issue, m)?)?;
    m.add_function(wrap_pyfunction!(archive_response, m)?)?;
    Ok(())
}
