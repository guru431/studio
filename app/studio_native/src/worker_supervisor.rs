//! Очередь изолированного воркера. Между проверкой владельца и запуском отмена всё ещё возможна.
use crate::{
    sqlite::Obj, worker_control::worker_failure, worker_launch::worker_next,
    worker_operations::worker_confirm_start, worker_pipeline::worker_version,
};
use pyo3::class::{PyTraverseError, PyVisit};
use pyo3::exceptions::PyOSError;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList};

fn report(py: Python<'_>, message: &str, error: &Obj<'_>) -> PyResult<()> {
    py.import("builtins")?.call_method(
        "print",
        (message, error.get_type().name()?),
        Some(&obj!(py,"flush"=>true)),
    )?;
    Ok(())
}

#[pyfunction]
pub(super) fn worker_failed_job(
    job: &Obj<'_>,
    error: &Obj<'_>,
    spool: &Obj<'_>,
    now: &Obj<'_>,
) -> PyResult<()> {
    let py = job.py();
    report(py, "Media job failed:", error)?;
    let status = job.getattr("status")?;
    worker_failure(status.cast()?, error, &spool.getattr("SPACE_ERRORS")?, now)?;
    let file = job
        .getattr("path")?
        .call_method1("joinpath", ("status.json",))?;
    match spool.call_method1("write", (file, status)) {
        Err(e) if e.is_instance_of::<PyOSError>(py) => {
            report(py, "Media job status unavailable:", e.value(py))
        }
        result => {
            result?;
            Ok(())
        }
    }
}

#[pyfunction]
fn worker_tool_version(
    tool: &Obj<'_>,
    flags: &Obj<'_>,
    env: &Obj<'_>,
    subprocess: &Obj<'_>,
) -> PyResult<String> {
    let py = tool.py();
    let command = PyList::new(py, [tool])?;
    command.call_method1("extend", (flags,))?;
    let opts = obj!(py, "env"=>env, "timeout"=>4, "stderr"=>subprocess.getattr("DEVNULL")?);
    match subprocess.call_method("check_output", (command,), Some(&opts)) {
        Ok(raw) => Ok(worker_version(raw.extract()?)),
        Err(e)
            if e.is_instance_of::<PyOSError>(py)
                || e.is_instance(py, &subprocess.getattr("SubprocessError")?) =>
        {
            Ok(String::new())
        }
        Err(e) => Err(e),
    }
}

#[pyclass(module = "studio_native._core")]
struct WorkerSupervisor {
    root: Py<PyAny>,
    env: Py<PyDict>,
    spool: Py<PyAny>,
    clock: Py<PyAny>,
    next_reap: f64,
    #[pyo3(get)]
    task: Option<Py<PyAny>>,
}

const MAINTENANCE_INTERVAL: f64 = 10.;

#[pymethods]
impl WorkerSupervisor {
    #[new]
    fn new(
        root: &Obj<'_>,
        env: Py<PyDict>,
        spool: Py<PyAny>,
        clock: &Obj<'_>,
        reap: &Obj<'_>,
    ) -> PyResult<Self> {
        reap.call((root,), Some(&obj!(root.py(), "startup"=>true)))?;
        Ok(Self {
            root: root.clone().unbind(),
            env,
            spool,
            clock: clock.clone().unbind(),
            next_reap: clock.call_method0("monotonic")?.extract::<f64>()? + MAINTENANCE_INTERVAL,
            task: None,
        })
    }

    fn maintenance(&mut self, reap: &Obj<'_>, settings: &Obj<'_>) -> PyResult<bool> {
        let py = reap.py();
        if let Some(task) = &self.task {
            let task = task.bind(py);
            if !task.call_method0("done")?.is_truthy()? {
                return Ok(false);
            }
            if !task.call_method0("cancelled")?.is_truthy()? {
                let error = task.call_method0("exception")?;
                if !error.is_none() {
                    report(py, "Media task failed:", &error)?;
                }
            }
            self.task = None;
        }
        let clock = self.clock.bind(py);
        if clock.call_method0("monotonic")?.lt(self.next_reap)? {
            return Ok(false);
        }
        reap.call1((self.root.bind(py),))?;
        self.next_reap = clock.call_method0("monotonic")?.extract::<f64>()? + MAINTENANCE_INTERVAL;
        Ok(self.env.bind(py).as_any().get_item("ready")?.is_truthy()?
            && settings
                .call_method1("get", ("STUDIO_YTDLP_UPDATES",))?
                .eq("1")?)
    }

    fn changed(&self, binary: &Obj<'_>) -> PyResult<bool> {
        self.env
            .bind(binary.py())
            .call_method1("get", ("selected_ytdlp",))?
            .ne(binary)
    }

    fn update(&self, binary: &Obj<'_>, version: &Obj<'_>) -> PyResult<()> {
        let env = self.env.bind(binary.py());
        env.set_item("selected_ytdlp", binary)?;
        env.as_any()
            .get_item("versions")?
            .set_item("yt-dlp", version)
    }

    fn select<'py>(&self, py: Python<'py>) -> PyResult<Option<Obj<'py>>> {
        if self.task.is_some() || !self.env.bind(py).as_any().get_item("ready")?.is_truthy()? {
            return Ok(None);
        }
        let spool = self.spool.bind(py);
        let jobs = spool.call_method1("jobs", (self.root.bind(py),))?;
        worker_next(&jobs, &spool.getattr("status")?, py.None().bind(py))
    }

    fn launch(&mut self, path: &Obj<'_>, verdict: &Obj<'_>, job: &Obj<'_>) -> PyResult<()> {
        if self.task.is_none() && worker_confirm_start(path, verdict)? {
            let work = job.call1((path,))?.call_method0("process")?;
            self.task = Some(
                path.py()
                    .import("asyncio")?
                    .call_method1("create_task", (work,))?
                    .unbind(),
            );
        }
        Ok(())
    }

    fn heartbeat(&self, py: Python<'_>) -> PyResult<()> {
        let status = self.env.bind(py).copy()?;
        status.set_item("seen", self.clock.bind(py).call_method0("time")?)?;
        let file = self
            .root
            .bind(py)
            .call_method1("joinpath", ("worker.json",))?;
        self.spool.bind(py).call_method1("write", (file, status))?;
        Ok(())
    }

    fn __traverse__(&self, visit: PyVisit<'_>) -> Result<(), PyTraverseError> {
        visit.call(&self.root)?;
        visit.call(&self.env)?;
        visit.call(&self.spool)?;
        visit.call(&self.clock)?;
        visit.call(&self.task)
    }

    fn __clear__(&mut self) {
        self.task = None;
    }
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_class::<WorkerSupervisor>()?;
    m.add_function(wrap_pyfunction!(worker_failed_job, m)?)?;
    m.add_function(wrap_pyfunction!(worker_tool_version, m)?)?;
    Ok(())
}
