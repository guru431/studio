//! Команды воркера, вход в изоляцию и проверка диска до публикации результатов.
use crate::{
    media_staging::media_sandbox_command, sqlite::Obj, worker_commands::worker_publish_outputs,
    worker_control::evaluate_budget, worker_schedule::worker_launcher,
};
use pyo3::exceptions::{PyException, PyFileNotFoundError, PyOSError};
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PyTuple};

type L<'py> = Bound<'py, PyList>;
type D<'py> = Bound<'py, PyDict>;
type Triple<'py> = (Obj<'py>, Obj<'py>, Obj<'py>);

fn helper(mode: &Obj<'_>) -> PyResult<Option<&'static str>> {
    Ok(if mode.eq("--unpack")? {
        Some("media_unpack")
    } else if mode.eq("--metadata")? {
        Some("media_metadata")
    } else {
        None
    })
}

#[pyfunction]
pub(super) fn worker_process_args<'py>(
    executable: &Obj<'py>,
    sandbox: &Obj<'py>,
    path: &Obj<'py>,
    command: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    let py = path.py();
    if helper(&command.get_item(0)?)?.is_some() {
        let args = PyList::new(py, [path])?;
        args.call_method1("extend", (command,))?;
        return worker_launcher(executable, sandbox, &args)?.0.get_item(0);
    }
    let args = PyList::new(py, [executable, sandbox, path.str()?.as_any()])?;
    args.call_method1("extend", (command,))?;
    Ok(args.into_any())
}

#[pyfunction]
fn worker_enter_sandbox(
    argv: &L<'_>,
    limits: (u64, u64),
    restrict: &Obj<'_>,
    resource: &Obj<'_>,
    exec: &Obj<'_>,
) -> PyResult<i32> {
    let py = argv.py();
    let Some(launch) = media_sandbox_command(argv, limits.0, limits.1)? else {
        return Ok(125);
    };
    let (work, command, media, office, limit): (Obj, L, bool, bool, u64) = launch.extract()?;
    let program = command.get_item(0)?;
    // Импортируем обработчик до Landlock. Содержимое задания он получит только после обоих ограничений.
    let run = if media {
        helper(&program)?
            .map(|module| py.import(module)?.getattr("run"))
            .transpose()?
    } else {
        None
    };
    let start = || -> PyResult<i32> {
        let directory = py.import("pathlib")?.call_method1("Path", (work,))?;
        restrict.call(
            (directory,),
            Some(&obj!(py,"media_tools"=>media,"office"=>office)),
        )?;
        resource.call_method1(
            "setrlimit",
            (resource.getattr("RLIMIT_FSIZE")?, (limit, limit)),
        )?;
        if let Some(run) = run {
            let args = PyTuple::new(py, command.get_slice(1, command.len()).iter())?;
            return match run.call1(args) {
                Ok(_) => Ok(0),
                Err(err) if err.is_instance_of::<PyException>(py) => Ok(1),
                Err(err) => Err(err),
            };
        }
        exec.call1((program, command))?;
        Ok(0)
    };
    match start() {
        Err(err) if err.is_instance_of::<PyOSError>(py) => Ok(125),
        result => result,
    }
}

#[pyfunction]
fn worker_inspect_disk(
    fields: (Obj<'_>, Obj<'_>, Obj<'_>, u64),
    spool: &Obj<'_>,
    maximum: u64,
    archive: &Obj<'_>,
    space: &Obj<'_>,
) -> PyResult<(&'static str, Option<u64>)> {
    let (path, data, track, quota) = fields;
    let run = path.call_method1("joinpath", ("run",))?;
    let usage = || {
        let output = spool.call_method1("usage", (data.call_method1("joinpath", ("output",))?,))?;
        let working =
            spool.call_method1("usage", (data.call_method1("joinpath", ("home",))?, run))?;
        PyResult::Ok((output.extract()?, working.extract()?))
    };
    let (output, working) = match usage() {
        // FFmpeg успел переместить файл между перечислением и stat.
        Err(e) if e.is_instance_of::<PyFileNotFoundError>(path.py()) => return Ok(("", None)),
        result => result?,
    };
    let limits = (
        maximum,
        spool.getattr("WORK_RESERVE")?.extract()?,
        spool.getattr("DISK_FLOOR")?.extract()?,
    );
    evaluate_budget((track, quota), output, working, limits, archive, || {
        space.call1((data,))?.getattr("free")?.extract()
    })
}

#[pyfunction]
fn worker_collect<'py>(
    job: &Obj<'py>,
    data: &D<'py>,
    outcome: (bool, &str, bool),
    archives: &D<'py>,
    library: &Obj<'py>,
    files: Triple<'py>,
) -> PyResult<(L<'py>, String)> {
    let (failed, reason, keep) = outcome;
    let (outputs, partial, limit) = files;
    let path = job.getattr("path")?;
    let results = outputs.call1((&path,))?;
    if keep
        && !path
            .call_method1("joinpath", ("purge",))?
            .call_method0("exists")?
            .is_truthy()?
    {
        let dir = job.getattr("data")?;
        partial.call1((
            dir.call_method1("joinpath", ("output",))?,
            dir.call_method1("joinpath", ("partial",))?,
            path,
            limit,
        ))?;
    }
    // Незавершённый плейлист отдаёт в медиатеку только записи с подтверждением after_move.
    worker_publish_outputs(job, data, &results, failed, reason, archives, library)
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(worker_process_args, m)?)?;
    m.add_function(wrap_pyfunction!(worker_enter_sandbox, m)?)?;
    m.add_function(wrap_pyfunction!(worker_inspect_disk, m)?)?;
    m.add_function(wrap_pyfunction!(worker_collect, m)?)?;
    Ok(())
}
