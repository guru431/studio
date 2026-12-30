//! Подготовка файлов запуска, выбор следующего задания и журнал процесса.
use crate::media_control::{converter_script, download_script, track_inputs, worker_services};
use crate::media_runner::worker_download_commands;
use crate::tracks::track_commands;
use crate::workbench::{download_config, edit_config};
use crate::worker_control::worker_waiting;
use crate::worker_pipeline::{worker_ini, worker_line_event};
use crate::worker_schedule::{worker_candidate, worker_edit};
use pyo3::IntoPyObjectExt;
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList};

type Value<'py> = Bound<'py, PyAny>;
type Dict<'py> = Bound<'py, PyDict>;
type List<'py> = Bound<'py, PyList>;
type Command<'py> = (List<'py>, Dict<'py>);
type DownloadTools<'py> = (Value<'py>, Value<'py>);
type EditTools<'py> = (Value<'py>, Value<'py>, u64);

fn helper_command<'py>(mode: &str, args: &Value<'py>) -> PyResult<Command<'py>> {
    let py = args.py();
    let command = PyList::new(py, [mode])?;
    for arg in args.try_iter()? {
        command.append(arg?.str()?)?;
    }
    Ok((PyList::new(py, [command])?, PyDict::new(py)))
}

fn child<'py>(path: &Value<'py>, name: &str) -> PyResult<Value<'py>> {
    path.call_method1("joinpath", (name,))
}

fn write_text(path: &Value<'_>, text: &str) -> PyResult<()> {
    path.call_method(
        "write_text",
        (text,),
        Some(&obj!(path.py(),"encoding"=>"utf-8")),
    )?;
    Ok(())
}

#[pyfunction]
fn worker_download_plan<'py>(
    path: &Value<'py>,
    output: &Value<'py>,
    opts: &Dict<'py>,
    proxy: &str,
    available: u64,
    binary: &str,
    tools: DownloadTools<'py>,
) -> PyResult<Command<'py>> {
    let (script, copy) = tools;
    let py = path.py();
    let run = child(path, "run")?;
    run.call_method1("mkdir", (0o700,))?;
    let urls = opts.as_any().get_item("urls")?;
    if opts.call_method1("get", ("metadata_only",))?.is_truthy()? {
        write_text(&child(&run, "source.url")?, urls.get_item(0)?.extract()?)?;
        let args = (binary, proxy, child(output, "info.json")?).into_bound_py_any(py)?;
        return helper_command("--metadata", &args);
    }
    let cookies = child(&run, "cookies.txt")?;
    if opts.as_any().get_item("cookies")?.is_truthy()?
        || opts.call_method1("get", ("saved_cookies",))?.is_truthy()?
    {
        copy.call1((child(path, "cookies.txt")?, &cookies))?;
    }
    let runner = run.call_method1("joinpath", (script.getattr("name")?,))?;
    copy.call1((script, &runner))?;
    let (config, flags, overrides, subtitles, translate) = download_config(
        opts,
        proxy,
        available,
        output.str()?.extract()?,
        cookies.str()?.extract()?,
        child(&run, ".merge-progress")?
            .call_method0("as_posix")?
            .extract()?,
    )?;
    let ini = child(path, "config.ini")?;
    write_text(&ini, &worker_ini(&config)?)?;
    let launcher = child(path, "yt-dlp")?;
    write_text(&launcher, &download_script(binary, flags, overrides))?;
    launcher.call_method1("chmod", (0o700,))?;
    let verified = if translate {
        // Скрипт поставщика сбрасывает проверку сертификатов VOT. Восстанавливаем её перед запуском.
        let executable = child(&run, "vot-verified")?;
        let body = "#!/bin/sh\nexport NODE_TLS_REJECT_UNAUTHORIZED=1\nexec /usr/local/bin/vot-cli-live \"$@\"\n";
        executable.call_method(
            "write_text",
            (body,),
            Some(&obj!(py,"encoding"=>"utf-8","newline"=>"\n")),
        )?;
        executable.call_method1("chmod", (0o700,))?;
        Some(executable.str()?.extract::<String>()?)
    } else {
        None
    };
    worker_download_commands(
        urls.cast()?,
        runner.str()?.extract()?,
        ini.str()?.extract()?,
        launcher.str()?.extract()?,
        subtitles,
        verified.as_deref(),
    )
}

#[pyfunction]
pub(super) fn worker_track_plan<'py>(
    run: &Value<'py>,
    output: &Value<'py>,
    inputs: &List<'py>,
    opts: &Dict<'py>,
    ffmpeg: &str,
    tools: EditTools<'py>,
) -> PyResult<Command<'py>> {
    let (copy, limits, reserve) = tools;
    let py = run.py();
    let mode = opts.as_any().get_item("operation")?.extract::<String>()?;
    let suffix = if inputs.len() == 2 {
        inputs.get_item(1)?.getattr("suffix")?.extract::<String>()?
    } else {
        String::new()
    };
    let ext = track_inputs(&mode, inputs.len(), &suffix)?;
    let ensure_run = || run.call_method("mkdir", (0o700,), Some(&obj!(py,"exist_ok"=>true)));
    if mode == "unpack" {
        ensure_run()?;
        let limits = limits.call0()?;
        let args = (
            inputs.get_item(0)?,
            output,
            limits.get_item(0)?,
            limits.get_item(1)?,
            reserve,
        )
            .into_bound_py_any(py)?;
        return helper_command("--unpack", &args);
    }
    if !ext.is_empty() {
        let input = inputs.get_item(1)?;
        if input
            .call_method0("stat")?
            .getattr("st_size")?
            .gt(16 << 20)?
        {
            return Err(PyValueError::new_err("subtitle format"));
        }
        if mode == "burn_subs" {
            ensure_run()?;
            copy.call1((input, child(run, &format!("captions{ext}"))?))?;
        }
    }
    let names = inputs
        .iter()
        .map(|p| p.str()?.extract())
        .collect::<PyResult<Vec<String>>>()?;
    let (commands, manifest) = track_commands(
        ffmpeg,
        names,
        run.str()?.extract()?,
        output.str()?.extract()?,
        opts,
        &ext,
    )?;
    if matches!(mode.as_str(), "join" | "cut") {
        ensure_run()?;
    }
    if let Some((name, playlist)) = manifest {
        child(run, &name)?.call_method(
            "write_text",
            (playlist,),
            Some(&obj!(py,"encoding"=>"ascii","newline"=>"\n")),
        )?;
    }
    Ok((PyList::new(py, commands)?, PyDict::new(py)))
}

#[pyfunction]
pub(super) fn worker_edit_plan<'py>(
    run: &Value<'py>,
    work: &Value<'py>,
    opts: &Value<'py>,
    services: &Value<'py>,
    binary: &str,
    script: &str,
) -> PyResult<Command<'py>> {
    let ffmpeg = child(run, "ffmpeg")?;
    let command = converter_script(binary, child(run, ".ffmpeg-command")?.str()?.extract()?);
    write_text(&ffmpeg, &command)?;
    ffmpeg.call_method1("chmod", (0o700,))?;
    let doctor = !opts.is_truthy()?;
    let env = if doctor {
        PyDict::new(run.py())
    } else {
        let output = child(work, "output")?;
        let config = edit_config(
            opts.cast()?,
            child(work, "inputs")?.str()?.extract()?,
            output.str()?.extract()?,
            child(&output, "ffmpeg_convert.log")?.str()?.extract()?,
        )?;
        write_text(&child(run, "config.ini")?, &worker_ini(&config)?)?;
        worker_services(services.cast()?)?
    };
    worker_edit(&child(run, script)?, doctor, &env)
}

#[pyfunction]
pub(super) fn worker_process_line(
    job: &Value<'_>,
    raw: &[u8],
    stream: &Value<'_>,
    index: usize,
    total: usize,
    space_of: &Value<'_>,
    monotonic: &Value<'_>,
) -> PyResult<()> {
    let (space, data) = worker_line_event(job, raw, index, total)?;
    if space {
        let free = space_of.call1((job.getattr("data")?,))?.getattr("free")?;
        job.getattr("status")?.set_item("disk_free", free)?;
    }
    if let Some(data) = data {
        let size = job
            .getattr("log_bytes")?
            .add(stream.call_method1("write", (data,))?)?;
        job.setattr("log_bytes", size)?;
        stream.call_method0("flush")?;
    }
    let now = monotonic.call0()?.extract::<f64>()?;
    if now - job.getattr("last_save")?.extract::<f64>()? >= 0.4 {
        job.call_method0("save")?;
        job.setattr("last_save", now)?;
    }
    Ok(())
}

#[pyfunction]
pub(super) fn worker_next<'py>(
    folders: &Value<'py>,
    status: &Value<'py>,
    cancelled: &Value<'py>,
) -> PyResult<Option<Value<'py>>> {
    let queued = worker_waiting(folders, status, cancelled)?;
    let items = PyList::empty(folders.py());
    for path in queued {
        let time = child(&path, "status.json")?
            .call_method0("stat")?
            .getattr("st_mtime")?;
        items.append((path, time))?;
    }
    worker_candidate(&items)
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(worker_download_plan, m)?)?;
    m.add_function(wrap_pyfunction!(worker_track_plan, m)?)?;
    m.add_function(wrap_pyfunction!(worker_edit_plan, m)?)?;
    m.add_function(wrap_pyfunction!(worker_process_line, m)?)?;
    m.add_function(wrap_pyfunction!(worker_next, m)?)?;
    Ok(())
}
