//! Последовательность команд медиаворкера. Один набор попыток на элемент плейлиста.
use crate::{
    media_retry::DownloadAttempts,
    sqlite::Obj,
    worker_operations::worker_output_records,
    worker_runtime::{worker_command_env, worker_repeat_command},
    worker_schedule::worker_progress,
};
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList};

type D<'py> = Bound<'py, PyDict>;
type Command<'py> = (Obj<'py>, D<'py>, usize, usize);

#[pyclass(module = "studio_native._core")]
pub(super) struct WorkerCommands {
    data: Py<PyAny>,
    kind: String,
    commands: Py<PyAny>,
    env: Py<PyDict>,
    extra: Py<PyDict>,
    archives: Py<PyDict>,
    binary: Py<PyAny>,
    current: Option<Py<PyDict>>,
    attempts: Option<DownloadAttempts>,
    index: usize,
    count: usize,
    #[pyo3(get)]
    pub(super) failed: bool,
    #[pyo3(get)]
    pub(super) reason: String,
}

impl WorkerCommands {
    fn retry(&mut self, job: &Obj<'_>, action: &str, updated: &Obj<'_>) -> PyResult<bool> {
        let py = job.py();
        let fields = self
            .current
            .as_ref()
            .ok_or_else(|| PyValueError::new_err("no command"))?;
        let (again, binary) = worker_repeat_command(
            job,
            action,
            fields.bind(py),
            self.extra.bind(py),
            self.binary.bind(py),
            updated,
        )?;
        self.binary = binary.unbind();
        Ok(again)
    }
}

#[pymethods]
impl WorkerCommands {
    #[new]
    pub(super) fn new(
        data: Py<PyAny>,
        kind: String,
        commands: &Obj<'_>,
        env: Py<PyDict>,
        extra: Py<PyDict>,
        archives: Py<PyDict>,
        binary: Py<PyAny>,
    ) -> PyResult<Self> {
        Ok(Self {
            data,
            kind,
            commands: commands.clone().unbind(),
            env,
            extra,
            archives,
            binary,
            current: None,
            attempts: None,
            index: 0,
            count: commands.len()?,
            failed: false,
            reason: String::new(),
        })
    }

    pub(super) fn current<'py>(&mut self, job: &Obj<'py>) -> PyResult<Option<Command<'py>>> {
        let py = job.py();
        if self.index >= self.count {
            return Ok(None);
        }
        let fields = if let Some(fields) = self.current.as_ref() {
            fields.bind(py).clone()
        } else {
            let Some(fields) = worker_command_env(
                job,
                self.data.bind(py),
                &self.kind,
                self.env.bind(py),
                self.extra.bind(py),
                self.archives.bind(py),
                self.index,
            )?
            else {
                self.reason = "cancelled".to_owned();
                self.index = self.count;
                return Ok(None);
            };
            self.current = Some(fields.clone().unbind());
            fields
        };
        let command = self.commands.bind(py).get_item(self.index)?;
        Ok(Some((command, fields, self.index, self.count)))
    }

    // True просит у Python проверенную версию yt-dlp. Если она та же, команда не
    // перезапускается и разбор исходной ошибки продолжается со следующей попытки.
    pub(super) fn completed(
        &mut self,
        job: &Obj<'_>,
        code: &Obj<'_>,
        reason: &str,
    ) -> PyResult<bool> {
        let py = job.py();
        if self.index >= self.count || self.current.is_none() {
            return Err(PyValueError::new_err("no command"));
        }
        if self.kind == "download" {
            let attempts = match self.attempts.as_mut() {
                Some(attempts) => attempts,
                None => {
                    let opts = self.data.bind(py).get_item("download")?;
                    self.attempts.insert(DownloadAttempts::new(opts.cast()?)?)
                }
            };
            let cancel = job.getattr("path")?.call_method1("joinpath", ("cancel",))?;
            if !cancel.call_method0("exists")?.is_truthy()? {
                let action = attempts.retry(
                    code.extract()?,
                    reason,
                    job.getattr("youtube_login")?.is_truthy()?,
                    job.getattr("download_error")?.extract()?,
                );
                if let Some(action) = action {
                    if action == "refresh" {
                        return Ok(true);
                    }
                    self.retry(job, action, &py.None().into_bound(py))?;
                    return Ok(false);
                }
            }
        }
        let status = job.getattr("status")?;
        let (failed, advance) = worker_progress(
            status.cast()?,
            self.failed,
            code,
            reason,
            &self.kind,
            self.index,
            self.count,
        )?;
        self.failed = failed;
        self.reason = reason.to_owned();
        self.attempts = None;
        self.current = None;
        if advance {
            self.index += 1;
            job.call_method0("save")?;
        } else {
            self.index = self.count;
        }
        Ok(false)
    }

    pub(super) fn refreshed(
        &mut self,
        job: &Obj<'_>,
        updated: &Obj<'_>,
        code: &Obj<'_>,
        reason: &str,
    ) -> PyResult<()> {
        if !self.retry(job, "refresh", updated)? {
            self.completed(job, code, reason)?;
        }
        Ok(())
    }
}

#[pyfunction]
pub(super) fn worker_publish_outputs<'py>(
    job: &Obj<'py>,
    data: &D<'py>,
    outputs: &Obj<'py>,
    failed: bool,
    reason: &str,
    archives: &D<'py>,
    library: &Obj<'py>,
) -> PyResult<(Bound<'py, PyList>, String)> {
    let py = job.py();
    let (files, downloads, reason, publish) =
        worker_output_records(job, data, outputs, failed, reason, archives)?;
    if !publish {
        return Ok((files, reason));
    }
    let options = obj!(py,"downloads"=>downloads);
    let status = match library.call_method(
        "publish",
        (job.getattr("path")?, data, &files),
        Some(&options),
    ) {
        Err(err) if err.is_instance(py, &library.getattr("Full")?) => "quota",
        Err(err) if err.is_instance(py, &library.getattr("Conflict")?) => "conflict",
        Err(err) => return Err(err),
        Ok(done) if !done.is_truthy()? => "cancelled",
        Ok(_) => return Ok((files, reason)),
    };
    Ok((PyList::empty(py), status.to_owned()))
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_class::<WorkerCommands>()?;
    m.add_function(wrap_pyfunction!(worker_publish_outputs, m)?)?;
    Ok(())
}
