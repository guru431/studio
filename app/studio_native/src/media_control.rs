//! Настройки и ограничения медиатеки, подготовка команд обработчика.
use crate::downloads::download_limit;
use crate::schema::at;
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PyString};
use regex::Regex;
use std::sync::LazyLock;

type Value<'py> = Bound<'py, PyAny>;
type Dict<'py> = Bound<'py, PyDict>;
type List<'py> = Bound<'py, PyList>;

fn configured(settings: &Dict<'_>, kind: &str) -> PyResult<bool> {
    Ok(settings.as_any().get_item(kind)?.is_truthy()?
        && settings
            .as_any()
            .get_item(format!("{kind}_key"))?
            .is_truthy()?)
}

#[pyfunction]
pub fn media_capabilities<'py>(
    worker: &Dict<'py>,
    settings: &Dict<'py>,
    proxy: bool,
    address: &Value<'py>,
    upload_max: u64,
    now: f64,
) -> PyResult<Dict<'py>> {
    let py = worker.py();
    let ready = worker
        .get_item("ready")?
        .is_some_and(|v| v.is_truthy().unwrap_or(false))
        && now - worker.as_any().get_item("seen")?.extract::<f64>()? <= 20.;
    Ok(
        obj!(py,"ready"=>ready, "versions"=>worker.get_item("versions")?.unwrap_or_else(|| PyDict::new(py).into_any()),
        "gpu"=>worker.get_item("gpu")?.unwrap_or_else(||PyList::empty(py).into_any()),
        "remote"=>configured(settings,"remote")?,"asr"=>configured(settings,"asr")?,"proxy"=>proxy,"proxy_address"=>address,"upload_max"=>upload_max),
    )
}

#[pyfunction]
pub fn media_sources<'py>(files: &Dict<'py>) -> PyResult<Dict<'py>> {
    let py = files.py();
    let rows = PyList::empty(py);
    for (key, item) in files {
        let path = item.get_item("path")?;
        let name = path
            .extract::<&str>()?
            .rsplit('/')
            .find(|s| !matches!(*s, "" | "."))
            .unwrap_or_default();
        rows.append(obj!(py,"id"=>key,"name"=>name,"path"=>&path,"size"=>item.get_item("size")?))?;
    }
    Ok(obj!(py,"items"=>rows))
}

pub(super) fn media_suffix(path: &str) -> String {
    let name = path
        .rsplit('/')
        .find(|s| !matches!(*s, "" | "."))
        .unwrap_or_default();
    name.rfind('.')
        .filter(|i| *i > 0)
        .map(|pos| name[pos..].to_lowercase())
        .unwrap_or_default()
}

#[pyfunction]
pub fn media_previews(items: &List<'_>, types: &Dict<'_>) -> PyResult<()> {
    for item in items {
        if item.get_item("size")?.is_none() {
            continue;
        }
        let name = item.get_item("name")?;
        let suffix = media_suffix(name.extract()?);
        if let Some(mime) = types.get_item(suffix)? {
            if mime.is_truthy()? {
                item.set_item("preview", mime)?;
            }
        }
    }
    Ok(())
}

#[pyfunction]
pub fn media_release(value: &str, ffmpeg: bool) -> PyResult<String> {
    static TITLE: LazyLock<Regex> =
        LazyLock::new(|| Regex::new(r"<h[23][^>]*>FFmpeg (\d+\.\d+(?:\.\d+)?)\b").unwrap());
    static VERSION: LazyLock<Regex> =
        LazyLock::new(|| Regex::new(r"^v?\d+(?:\.\d+){1,3}$").unwrap());
    let latest = if ffmpeg {
        TITLE
            .captures(value)
            .and_then(|c| c.get(1))
            .map(|m| m.as_str())
            .unwrap_or_default()
    } else {
        value
    };
    if !VERSION.is_match(latest) {
        return Err(PyValueError::new_err("version"));
    }
    Ok(latest.to_owned())
}

#[pyfunction]
pub fn media_limits(
    download: &Value<'_>,
    confirmed: bool,
    values: [String; 4],
) -> PyResult<Option<&'static str>> {
    let [maximum, clip, amount, seconds] = values.map(|s| {
        if s.len() <= 8 && s.bytes().all(|b| b.is_ascii_digit()) {
            s.parse().unwrap_or_default()
        } else {
            0
        }
    });
    download_limit(download, confirmed, maximum, clip, amount, seconds)
}

#[pyfunction]
pub fn media_unavailable(
    body: &Value<'_>,
    worker: &Dict<'_>,
    settings: &Dict<'_>,
) -> PyResult<Option<(u16, &'static str, &'static str)>> {
    let download = body.getattr("download")?;
    if download.is_truthy()?
        && download.getattr("translate")?.is_truthy()?
        && !at(worker, &["versions", "vot"]).is_some_and(|v| v.is_truthy().unwrap_or(false))
    {
        return Ok(Some((
            409,
            "media_vot",
            "AI-перевод аудио недоступен на сервере",
        )));
    }
    let edit = body.getattr("edit")?;
    if edit.is_truthy()? {
        let asr = edit.getattr("asr")?.is_truthy()?;
        if asr && !configured(settings, "asr")? {
            return Ok(Some((
                409,
                "media_asr",
                "Распознавание речи не настроено на сервере",
            )));
        }
        if !asr && edit.getattr("remote")?.is_truthy()? && !configured(settings, "remote")? {
            return Ok(Some((
                409,
                "media_transcode",
                "Сервер конвертации не настроен",
            )));
        }
    }
    Ok(None)
}

#[pyfunction]
pub fn resume_options<'py>(
    original: &Value<'py>,
    cookies: bool,
    direct: bool,
) -> PyResult<Dict<'py>> {
    let options = original.get_item("download")?.cast::<PyDict>()?.copy()?;
    if !options
        .get_item("cookies")?
        .is_some_and(|v| v.is_truthy().unwrap_or(false))
    {
        options.set_item("cookies", cookies)?;
    }
    if options.as_any().get_item("cookies")?.is_truthy()? && options.contains("saved_cookies")? {
        options.del_item("saved_cookies")?;
    }
    if direct {
        options.set_item("proxy", "direct")?;
    }
    Ok(options)
}

#[pyfunction]
pub fn resume_job<'py>(
    original: &Value<'py>,
    uid: &Value<'py>,
    previous: &str,
    options: &Value<'py>,
    completed: &Value<'py>,
    now: f64,
) -> PyResult<Dict<'py>> {
    let job = obj!(original.py(),"kind"=>"download","owner"=>uid,"destination"=>original.call_method1("get",("destination",""))?,
        "created"=>now,"download"=>options,"previous"=>previous,"completed"=>completed);
    if options.get_item("proxy")?.eq("custom")? {
        job.set_item("proxy_sealed", original.get_item("proxy_sealed")?)?;
    }
    Ok(job)
}

// POSIX, как shlex.quote без локали. Пользовательские адреса идут отдельными argv.
fn quote(s: &str) -> String {
    if !s.is_empty()
        && s.bytes()
            .all(|b| b.is_ascii_alphanumeric() || b"_@%+=:,./-".contains(&b))
    {
        return s.into();
    }
    format!("'{}'", s.replace('\'', "'\"'\"'"))
}

fn join(flags: Vec<String>) -> String {
    flags.iter().map(|s| quote(s)).collect::<Vec<_>>().join(" ")
}

#[pyfunction]
pub fn download_script(ytdlp_bin: &str, flags: Vec<String>, overrides: Vec<String>) -> String {
    let flags = join(flags);
    let extra = join(overrides);
    format!(
        r#"#!/bin/sh
if [ -n "$STUDIO_DOWNLOAD_ARCHIVE" ]; then
    set -- --download-archive "$STUDIO_DOWNLOAD_ARCHIVE" "$@"
fi
if [ -n "$STUDIO_YOUTUBE_LOGIN" ]; then
    set -- --cookies "$STUDIO_YOUTUBE_LOGIN" "$@"
fi
exec "${{STUDIO_VERIFIED_YTDLP:-{ytdlp_bin}}}" {flags} "$@" {extra}
"#
    )
}

#[pyfunction]
pub fn converter_script(ffmpeg_bin: &str, command_path: &str) -> String {
    let program = quote(ffmpeg_bin);
    let command = quote(command_path);
    format!(
        r#"#!/bin/bash
args=()
record=false
for arg in "$@"; do
  if [[ "$arg" == -i ]]; then args+=(-protocol_whitelist file,pipe); fi
  if [[ "$arg" == -progress || "$arg" == -y ]]; then record=true; fi
  args+=("$arg")
done
if $record; then printf "%q " ffmpeg "${{args[@]}}" > {command}; fi
exec {program} "${{args[@]}}"
"#
    )
}

#[pyfunction]
pub fn worker_environment<'py>(
    base: &Dict<'py>,
    home: &str,
    deno: &str,
    proxy: &str,
    storage: &str,
) -> PyResult<Dict<'py>> {
    let env = base.copy()?;
    env.set_item("HOME", home)?;
    env.set_item("TMPDIR", home)?;
    env.set_item("DENO_DIR", deno)?;
    if !proxy.is_empty() {
        for key in [
            "http_proxy",
            "https_proxy",
            "HTTP_PROXY",
            "HTTPS_PROXY",
            "ALL_PROXY",
        ] {
            env.set_item(key, proxy)?;
        }
        env.set_item("NODE_USE_ENV_PROXY", "1")?;
        env.set_item("NO_PROXY", "127.0.0.1")?;
        env.set_item("no_proxy", "127.0.0.1")?;
    }
    if !storage.is_empty() {
        env.set_item("STUDIO_MEDIA_DATA", storage)?;
    }
    Ok(env)
}

#[pyfunction]
pub fn worker_services<'py>(services: &Dict<'py>) -> PyResult<Dict<'py>> {
    let env = PyDict::new(services.py());
    for (key, field) in [
        ("TRANSCODE_URL", "remote"),
        ("TRANSCODE_API_KEY", "remote_key"),
        ("ASR_URL", "asr"),
        ("ASR_API_KEY", "asr_key"),
        ("ASR_PIN", "asr_pin"),
    ] {
        if let Some(value) = services.get_item(field)? {
            if value.is_truthy()? {
                env.set_item(key, value)?;
            }
        }
    }
    Ok(env)
}

#[pyfunction]
pub fn track_inputs(mode: &str, count: usize, suffix: &str) -> PyResult<String> {
    let valid = match mode {
        "join" => (2..=50).contains(&count),
        "mix" | "replace" | "add" | "mux_subs" | "burn_subs" => count == 2,
        _ => count == 1,
    };
    if !valid {
        return Err(PyValueError::new_err("input count"));
    }
    if !matches!(mode, "mux_subs" | "burn_subs") {
        return Ok(String::new());
    }
    let ext = suffix.to_lowercase();
    if !matches!(ext.as_str(), ".srt" | ".vtt" | ".ass") {
        return Err(PyValueError::new_err("subtitle format"));
    }
    Ok(ext)
}

#[pyfunction]
pub fn output_files<'py>(candidates: &Value<'py>) -> PyResult<List<'py>> {
    let py = candidates.py();
    let result = PyList::empty(py);
    // Имена скачанных файлов могут содержать surrogateescape.
    let omitted = (".part", ".ytdl", ".tmp", ".part-frag").into_pyobject(py)?;
    'candidate: for candidate in candidates.try_iter()? {
        let (file, parts): (Value, Value) = candidate?.extract()?;
        for part in parts.try_iter()? {
            if part?.call_method1("startswith", (".",))?.is_truthy()? {
                continue 'candidate;
            }
        }
        if !file
            .getattr("name")?
            .call_method1("endswith", (&omitted,))?
            .is_truthy()?
        {
            result.append(file)?;
        }
    }
    result.call_method("sort", (), Some(&obj!(py,"key"=>py.get_type::<PyString>())))?;
    Ok(result)
}

#[pyfunction]
pub fn worker_limit(
    files: u64,
    size: u64,
    work_files: u64,
    work_size: u64,
    max_files: u64,
    reserve: u64,
    available: u64,
) -> &'static str {
    if files.saturating_add(work_files) > max_files || work_size > reserve {
        "size"
    } else if size > available.saturating_mul(2) {
        "quota"
    } else {
        ""
    }
}

#[pyfunction]
pub fn download_failure(login: bool, error: &str, status: &Dict<'_>) -> PyResult<String> {
    Ok(if login {
        "youtube_login"
    } else if !error.is_empty() {
        error
    } else if status.contains("retry")? {
        "network"
    } else {
        "empty"
    }
    .to_owned())
}
