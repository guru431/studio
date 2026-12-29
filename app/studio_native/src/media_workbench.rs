//! Условия запуска, подготовка выдачи файла и его передачи из «Медиа» в чат.
use crate::inputs::library_path;
use crate::media_control::{media_limits, media_sources, media_suffix};
use crate::media_index::media_disposition;
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::PyDict;
type Value<'py> = Bound<'py, PyAny>;
type Dict<'py> = Bound<'py, PyDict>;
type Refusal = (u16, &'static str, &'static str);

#[pyfunction]
pub(super) fn library_source_list<'py>(files: &Dict<'py>, maximum: usize) -> PyResult<Dict<'py>> {
    if files.is_empty() {
        return Err(PyValueError::new_err((
            422,
            "media_input",
            "В выбранных папках нет файлов",
        )));
    }
    if files.len() > maximum {
        return Err(PyValueError::new_err((
            413,
            "media_files",
            "В редактор можно добавить до 100 файлов из хранилища",
        )));
    }
    media_sources(files)
}

#[pyfunction]
pub(super) fn library_change_name<'py>(
    action: &str,
    name: &Value<'py>,
    ids: &Value<'py>,
) -> PyResult<Value<'py>> {
    let name = name.call_method0("strip")?;
    if action == "mkdir" {
        if name.contains("/")? || !library_path(&name) {
            return Err(PyValueError::new_err((
                422,
                "name",
                "Недопустимое имя файла или папки",
            )));
        }
    } else if !ids.is_truthy()? {
        return Err(PyValueError::new_err((422, "empty", "Выберите файлы")));
    }
    Ok(name)
}

#[pyfunction]
pub(super) fn library_response<'py>(
    name: &str,
    preview: bool,
    types: &Dict<'py>,
) -> PyResult<Option<Dict<'py>>> {
    let py = types.py();
    let headers = obj!(py,"Cache-Control"=>"private, no-store","X-Content-Type-Options"=>"nosniff");
    if preview {
        let Some(mime) = types.get_item(media_suffix(name))? else {
            return Ok(None);
        };
        if !mime.is_truthy()? {
            return Ok(None);
        }
        headers.set_item("Content-Security-Policy", "sandbox; default-src 'none'")?;
        Ok(Some(
            obj!(py,"media_type"=>mime,"content_disposition_type"=>"inline","filename"=>name,"headers"=>headers),
        ))
    } else {
        headers.set_item("Content-Disposition", media_disposition(name))?;
        Ok(Some(
            obj!(py,"media_type"=>"application/octet-stream","headers"=>headers),
        ))
    }
}

#[pyfunction]
fn media_transcribe_type<'py>(
    name: &str,
    audio: &Dict<'py>,
    extra: &Dict<'py>,
) -> PyResult<Option<Value<'py>>> {
    let ext = media_suffix(name);
    if let Some(mime) = audio.get_item(&ext)? {
        if mime.is_truthy()? {
            return Ok(Some(mime));
        }
    }
    extra.get_item(ext)
}

#[pyfunction]
pub(super) fn media_confirm(
    download: &Value<'_>,
    confirmed: bool,
    environment: &Value<'_>,
) -> PyResult<Option<Refusal>> {
    let setting = |key: &str| {
        environment
            .call_method1("get", (key, ""))?
            .extract::<String>()
    };
    let values = [
        setting("STUDIO_PLAYLIST_MAX_ITEMS")?,
        setting("STUDIO_CLIP_MAX_SECONDS")?,
        setting("STUDIO_PLAYLIST_CONFIRM_ITEMS")?,
        setting("STUDIO_VIDEO_CONFIRM_SECONDS")?,
    ];
    Ok(match media_limits(download, confirmed, values)? {
        Some("playlist") => Some((
            422,
            "playlist",
            "Задайте диапазон в пределах лимита плейлиста",
        )),
        Some("clip") => Some((
            422,
            "clip",
            "Задайте фрагмент в пределах лимита длительности",
        )),
        Some("media_confirm") => Some((
            409,
            "media_confirm",
            "Задание достигло порога подтверждения. Начать загрузку?",
        )),
        _ => None,
    })
}

#[pyfunction]
pub(super) fn media_resume_error(
    options: &Dict<'_>,
    worker: &Value<'_>,
    server: &Value<'_>,
) -> PyResult<Option<Refusal>> {
    if options.as_any().get_item("proxy")?.eq("configured")? && server.call0()?.is_none() {
        return Ok(Some((409, "media_proxy", "Прокси не настроен на сервере")));
    }
    if options
        .as_any()
        .call_method1("get", ("translate",))?
        .is_truthy()?
        && !worker
            .get_item("versions")?
            .call_method1("get", ("vot",))?
            .is_truthy()?
    {
        return Ok(Some((
            409,
            "media_vot",
            "AI-перевод аудио недоступен на сервере",
        )));
    }
    Ok(None)
}

#[pyfunction]
pub(super) fn media_required_input(job: &Value<'_>) -> PyResult<Option<&'static str>> {
    let kind = job.get_item("kind")?;
    if kind.eq("edit")? && !job.call_method1("get", ("sources",))?.is_truthy()? {
        return Ok(Some("files"));
    }
    if kind.eq("download")? && job.get_item("download")?.get_item("cookies")?.is_truthy()? {
        return Ok(Some("cookies"));
    }
    Ok(None)
}

#[pyfunction]
pub(super) fn media_upload_limit(
    maximum: i64,
    file_max: usize,
    count: usize,
    replacing: bool,
    sizes: &Value<'_>,
) -> PyResult<Option<i128>> {
    if count >= file_max && !replacing {
        return Ok(None);
    }
    let mut remaining = i128::from(maximum);
    for size in sizes.try_iter()? {
        remaining -= i128::from(size?.extract::<u64>()?);
    }
    Ok(Some(remaining))
}

#[pyfunction]
pub(super) fn media_result_name_at(
    names: &Value<'_>,
    index: &Value<'_>,
) -> PyResult<Option<String>> {
    if index.is_none() || index.lt(0)? || index.ge(names.len()?)? {
        return Ok(None);
    }
    let path = names.get_item(index)?;
    Ok(Some(
        path.extract::<&str>()?
            .rsplit('/')
            .find(|s| !matches!(*s, "" | "."))
            .unwrap_or_default()
            .to_owned(),
    ))
}

#[pyfunction]
pub(super) fn media_release_cache<'py>(
    cache: &Dict<'py>,
    worker: &Value<'py>,
    tool: &str,
    now: f64,
    latest: &Value<'py>,
) -> PyResult<Option<Dict<'py>>> {
    let release = if latest.is_none() {
        let Some(previous) = cache.get_item(tool)? else {
            return Ok(None);
        };
        if !previous.is_truthy()? || now - previous.get_item(0)?.extract::<f64>()? >= 300. {
            return Ok(None);
        }
        previous.get_item(1)?
    } else {
        cache.set_item(tool, (now, latest))?;
        latest.clone()
    };
    Ok(Some(
        obj!(cache.py(),"installed"=>worker.get_item("versions")?.get_item(tool)?,"latest"=>release),
    ))
}

#[pyfunction]
#[allow(clippy::too_many_arguments)]
pub(super) fn media_chat_record<'py>(
    item_id: &Value<'py>,
    chat_id: &Value<'py>,
    uid: &Value<'py>,
    name: &Value<'py>,
    mime: &Value<'py>,
    size: &Value<'py>,
    mid: &Value<'py>,
    now: &Value<'py>,
) -> PyResult<(&'static str, Value<'py>, Dict<'py>)> {
    let args = (item_id, chat_id, uid, name, mime, size, mid, now).into_pyobject(item_id.py())?;
    let item = obj!(item_id.py(),"id"=>item_id,"name"=>name,"media_id"=>mid);
    Ok((
        "INSERT INTO chat_media(id, chat_id, user_id, name, mime, size, media_id, created) \
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        args.into_any(),
        item,
    ))
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(library_source_list, m)?)?;
    m.add_function(wrap_pyfunction!(library_change_name, m)?)?;
    m.add_function(wrap_pyfunction!(library_response, m)?)?;
    m.add_function(wrap_pyfunction!(media_transcribe_type, m)?)?;
    m.add_function(wrap_pyfunction!(media_confirm, m)?)?;
    m.add_function(wrap_pyfunction!(media_resume_error, m)?)?;
    m.add_function(wrap_pyfunction!(media_required_input, m)?)?;
    m.add_function(wrap_pyfunction!(media_upload_limit, m)?)?;
    m.add_function(wrap_pyfunction!(media_result_name_at, m)?)?;
    m.add_function(wrap_pyfunction!(media_release_cache, m)?)?;
    m.add_function(wrap_pyfunction!(media_chat_record, m)?)?;
    Ok(())
}
