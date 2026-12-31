//! Команды и события обработчика медиа, план постановки в очередь.
use crate::inputs::download_profile;
use crate::media_completion::service_urls;
use crate::schema::at;
use crate::text::trim;
use crate::worker::{worker_output, youtube_login};
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList};

type Value<'py> = Bound<'py, PyAny>;
type Dict<'py> = Bound<'py, PyDict>;
type List<'py> = Bound<'py, PyList>;

#[pyfunction]
pub(super) fn worker_tools<'py>(
    restricted: bool,
    versions: &Dict<'py>,
    scripts: bool,
    intel: bool,
) -> PyResult<Dict<'py>> {
    let ready = restricted
        && versions.as_any().get_item("ffmpeg")?.is_truthy()?
        && versions.as_any().get_item("yt-dlp")?.is_truthy()?
        && scripts;
    let gpu = if intel { vec!["intel"] } else { vec![] };
    Ok(obj!(versions.py(),"ready"=>ready,"versions"=>versions,"gpu"=>gpu))
}

#[pyfunction]
pub(super) fn worker_download_commands<'py>(
    urls: &List<'py>,
    runner: &str,
    config: &str,
    launcher: &str,
    subtitles: bool,
    verified: Option<&str>,
) -> PyResult<(List<'py>, Dict<'py>)> {
    let py = urls.py();
    let extra = obj!(py,"YTDLP_BIN"=>launcher);
    if let Some(verified) = verified.filter(|s| !s.is_empty()) {
        extra.set_item("VOT_BIN", verified)?;
    }
    let commands = PyList::empty(py);
    for url in urls {
        let command = PyList::new(py, ["/bin/bash", runner, "--config", config])?;
        if subtitles {
            command.append("--subs")?;
        }
        command.append(url)?;
        commands.append(command)?;
    }
    Ok((commands, extra))
}

#[pyfunction]
pub(super) fn worker_reuse(original: &Dict<'_>, job: &Value<'_>) -> PyResult<bool> {
    let owner = original.call_method1("get", ("owner",))?;
    Ok(owner.eq(job.get_item("owner")?)?
        && download_profile(original)?.eq(download_profile(job)?)?)
}

#[pyfunction]
pub(super) fn worker_needs(data: &Value<'_>) -> PyResult<(String, bool, bool)> {
    let kind = data.get_item("kind")?.extract::<String>()?;
    let service = kind.ends_with("edit")
        && ["asr", "remote"]
            .iter()
            .any(|key| at(data, &["edit", key]).is_some_and(|v| v.is_truthy().unwrap_or(false)));
    let broker = kind == "download" || service;
    Ok((kind, service, broker))
}

#[pyfunction]
pub(super) fn worker_job_services<'py>(
    counts: &Dict<'py>,
    proxy: &str,
    key: &Value<'py>,
) -> PyResult<Dict<'py>> {
    let services = service_urls(counts, proxy)?;
    for kind in services.keys() {
        services.set_item(format!("{kind}_key"), key)?;
    }
    Ok(services)
}

#[pyfunction]
pub(super) fn worker_secrets<'py>(services: &Dict<'py>) -> PyResult<Vec<Value<'py>>> {
    let mut keys = Vec::new();
    for (key, value) in services {
        if key.extract::<&str>()?.ends_with("_key") && value.is_truthy()? {
            keys.push(value);
        }
    }
    Ok(keys)
}

#[pyfunction]
pub(super) fn worker_command(data: &[u8], paths: Vec<String>) -> Option<String> {
    let raw = String::from_utf8_lossy(data);
    let mut command = trim(&raw).to_owned();
    if command.is_empty() {
        return None;
    }
    for path in paths {
        command = command.replace(&(path + "/"), "");
    }
    Some(command)
}

#[pyfunction]
pub(super) fn worker_begin<'py>(
    job: &Value<'py>,
    env: &Dict<'py>,
    extra: &Dict<'py>,
    archives: &Dict<'py>,
    index: usize,
) -> PyResult<Dict<'py>> {
    let command = env.copy()?;
    command.update(extra.as_mapping())?;
    if let Some(archive) = archives.get_item(index)? {
        command.set_item("STUDIO_DOWNLOAD_ARCHIVE", archive)?;
    }
    job.setattr("youtube_login", false)?;
    job.setattr("download_error", "")?;
    job.getattr("status")?
        .call_method1("pop", ("route", job.py().None()))?;
    Ok(command)
}

#[pyfunction]
pub(super) fn worker_event<'py>(
    job: &Value<'py>,
    line: &str,
    paths: Vec<String>,
    event: bool,
) -> PyResult<(bool, Option<Value<'py>>)> {
    let py = job.py();
    let output = worker_output(
        py,
        line,
        paths,
        job.getattr("secrets")?.extract()?,
        event,
        job.getattr("log_bytes")?.extract()?,
    )?;
    let status = job.getattr("status")?;
    let mut space = false;
    if let Some(reason) = output.get_item("reason")? {
        space = reason.eq("space")?;
        status.set_item("reason", reason)?;
    }
    for key in ["youtube_login", "download_error"] {
        if let Some(value) = output.get_item(key)? {
            job.setattr(key, value)?;
        }
    }
    if let Some(command) = output.get_item("command")? {
        status.set_item("command", command)?;
    }
    Ok((space, output.get_item("data")?))
}

#[pyfunction]
pub(super) fn media_resume_info<'py>(
    job: &Value<'py>,
    untracked: bool,
    next_id: &Value<'py>,
) -> PyResult<Dict<'py>> {
    let cookies = job
        .get_item("download")?
        .call_method1("get", ("cookies", false))?;
    let info = obj!(job.py(),"cookies"=>cookies,"untracked_files"=>untracked);
    if next_id.is_truthy()? {
        info.set_item("job_id", next_id)?;
    }
    Ok(info)
}

#[pyfunction]
pub(super) fn media_job_log(result: &Dict<'_>, kind: &str, data: &[u8]) -> PyResult<()> {
    let log = String::from_utf8_lossy(data);
    result.set_item("log", log.as_ref())?;
    if kind == "download"
        && result.call_method1("get", ("reason",))?.eq("empty")?
        && youtube_login(&log)
    {
        result.set_item("reason", "youtube_login")?;
    }
    Ok(())
}

#[pyfunction]
pub(super) fn media_source_status(
    entries: &Dict<'_>,
    sources: &Value<'_>,
    free: u64,
) -> PyResult<Option<(u16, &'static str, &'static str)>> {
    if free == 0 {
        return Ok(Some((
            507,
            "media_quota",
            "Хранилище Медиа заполнено. Освободите место и повторите задание.",
        )));
    }
    for key in sources.try_iter()? {
        if let Some(item) = entries.get_item(key?)? {
            if !item.get_item("size")?.is_none() {
                continue;
            }
        }
        return Ok(Some((404, "not_found", "Файл не найден")));
    }
    Ok(None)
}

#[pyfunction]
pub(super) fn media_proxy_mode<'py>(
    download: &Dict<'py>,
    uid: &Value<'py>,
    personal: &Value<'py>,
    server: &Value<'py>,
) -> PyResult<Value<'py>> {
    let proxy_url = download.call_method1("pop", ("proxy_url",))?;
    let proxy = download.as_any().get_item("proxy")?;
    if proxy.eq("default")? {
        let selected = if personal.call1((uid,))?.is_truthy()? {
            "personal"
        } else if server.call0()?.is_truthy()? {
            "configured"
        } else {
            "direct"
        };
        download.set_item("proxy", selected)?;
    } else if proxy.eq("configured")? && server.call0()?.is_none() {
        return Err(PyValueError::new_err("Прокси не настроен на сервере"));
    }
    Ok(proxy_url)
}

#[pyfunction]
pub(super) fn media_job_inputs(body: &Value<'_>, maximum: u64) -> PyResult<u64> {
    if body.getattr("edit")?.is_truthy()?
        && (!body.getattr("sources")?.is_truthy()? || body.getattr("library_audio")?.is_truthy()?)
    {
        return Ok(maximum * 2);
    }
    Ok(0)
}

#[pyfunction]
pub(super) fn media_job_page<'py>(items: &List<'py>) -> PyResult<Dict<'py>> {
    let mut ordered = Vec::with_capacity(items.len());
    for item in items {
        ordered.push((item.get_item("created")?.extract::<f64>()?, item));
    }
    ordered.sort_by(|a, b| b.0.partial_cmp(&a.0).unwrap_or(std::cmp::Ordering::Equal));
    let rows = PyList::new(items.py(), ordered.into_iter().map(|(_, item)| item))?;
    Ok(obj!(items.py(),"items"=>rows))
}

#[pyfunction]
pub(super) fn media_job_space(
    py: Python<'_>,
    floor: u64,
    reserve: u64,
    inputs: u64,
    free: u64,
) -> PyResult<Option<Dict<'_>>> {
    let needed = if inputs == 0 {
        floor
    } else {
        floor + reserve + inputs
    };
    if free >= needed {
        return Ok(None);
    }
    Ok(Some(
        obj!(py,"code"=>"media_space","message"=>"Недостаточно места для обработки медиа","disk_free"=>free,"required"=>needed),
    ))
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(worker_tools, m)?)?;
    m.add_function(wrap_pyfunction!(worker_download_commands, m)?)?;
    m.add_function(wrap_pyfunction!(worker_reuse, m)?)?;
    m.add_function(wrap_pyfunction!(worker_needs, m)?)?;
    m.add_function(wrap_pyfunction!(worker_job_services, m)?)?;
    m.add_function(wrap_pyfunction!(worker_secrets, m)?)?;
    m.add_function(wrap_pyfunction!(worker_command, m)?)?;
    m.add_function(wrap_pyfunction!(worker_begin, m)?)?;
    m.add_function(wrap_pyfunction!(worker_event, m)?)?;
    m.add_function(wrap_pyfunction!(media_resume_info, m)?)?;
    m.add_function(wrap_pyfunction!(media_job_log, m)?)?;
    m.add_function(wrap_pyfunction!(media_source_status, m)?)?;
    m.add_function(wrap_pyfunction!(media_proxy_mode, m)?)?;
    m.add_function(wrap_pyfunction!(media_job_inputs, m)?)?;
    m.add_function(wrap_pyfunction!(media_job_page, m)?)?;
    m.add_function(wrap_pyfunction!(media_job_space, m)?)?;
    Ok(())
}
