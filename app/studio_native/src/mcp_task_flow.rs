//! Задания разделов MCP. Проверки перед и после передачи файлов, повторы, выдача.
use crate::agent_json::json_decode;
use crate::discovery::mcp_accepts_name;
use crate::download_tickets::mcp_stream_headers;
use crate::mcp_activity::{mcp_history_exists, mcp_legacy_transcript};
use crate::mcp_exchange::mcp_entry;
use crate::mcp_pipeline::mcp_retry_ids;
use crate::mcp_store::{mcp_delete_record, mcp_prepare_run, mcp_remove_gallery_file};
use crate::mcp_work::{mcp_speech_batch, mcp_upload_plan};
use crate::sqlite::{Obj, write};
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PySet, PyString};

type Dict<'py> = Bound<'py, PyDict>;
type List<'py> = Bound<'py, PyList>;
type Pair<'py> = (Obj<'py>, Obj<'py>);
type Triple<'py> = (Obj<'py>, Obj<'py>, Obj<'py>);
type Checks<'py> = (Obj<'py>, Obj<'py>, Obj<'py>, Obj<'py>);
type Uploads<'py> = (List<'py>, Obj<'py>, bool);
type Proposal<'py> = (Obj<'py>, bool, Option<Obj<'py>>, Option<Uploads<'py>>);
type Retry<'py> = (Obj<'py>, List<'py>, List<'py>, Obj<'py>);

#[pyfunction]
pub(crate) fn mcp_photo_origin<'py>(
    session: &Obj<'py>,
    section: &str,
    body: &Obj<'py>,
    checks: Triple<'py>,
) -> PyResult<()> {
    let id = body.getattr("photo_job_id")?;
    if !id.is_truthy()? {
        return Ok(());
    }
    let (history, stamp, refused) = checks;
    let prior = history.call1((session.getattr("uid")?, "photo", id))?;
    if section != "photo"
        || !prior.get_item("server_id")?.eq(session.getattr("sid")?)?
        || !prior.get_item("tool")?.eq(body.getattr("tool")?)?
        || !prior
            .get_item("stamp")?
            .eq(stamp.call1((session.getattr("stamp")?,))?)?
    {
        return Err(PyErr::from_value(
            refused.call1(("Подключение или права MCP изменились",))?,
        ));
    }
    Ok(())
}

#[pyfunction]
pub(super) fn mcp_task_plan<'py>(
    tools: &Obj<'py>,
    listed: &Obj<'py>,
    body: &Obj<'py>,
    flags: (bool, bool),
    limits: (usize, usize),
    upload: (Obj<'py>, String, Obj<'py>, Obj<'py>),
    callbacks: Triple<'py>,
) -> PyResult<Proposal<'py>> {
    let (prepare, section, video, photo) = upload;
    let (select, refused, bounds) = callbacks;
    let named = mcp_accepts_name(listed, "artifact_upload")?;
    let transfer = mcp_entry(listed, "name", &prepare, false)?;
    let plan = mcp_prepare_run(tools, body, flags.0, flags.1, limits, &select)?;
    if let Ok(reason) = plan.extract::<&str>() {
        let issue = match reason {
            "files" => refused.call1(("Инструмент не принимает этот файл MCP", "invalid", 422))?,
            "mask" => refused.call1((
                "Для правки кистью нужно одно исходное фото и одна маска",
                "invalid",
                422,
            ))?,
            "parts" => refused.call1((
                "Слишком много частей озвучки для выбранного инструмента",
                "too_big",
                413,
            ))?,
            _ => refused.call1(("Инструмент недоступен в этом разделе MCP",))?,
        };
        return Err(PyErr::from_value(issue));
    }
    let uploads = if body.getattr("voice_id")?.is_truthy()? {
        None
    } else {
        bounds.call1((plan.get_item(0)?, plan.get_item(1)?))?;
        let files = mcp_upload_plan(&section, body, &video, &photo)?;
        let mask = body
            .getattr("files")?
            .call_method1("get", ("mask_artifact_id",))?;
        let full = body.getattr("tool")?.eq("upscale_image")?;
        Some((files, mask, full))
    };
    Ok((plan, named, transfer, uploads))
}

#[pyfunction]
pub(super) fn mcp_task_ready<'py>(
    session: &Obj<'py>,
    body: &Obj<'py>,
    tool: &Obj<'py>,
    args: &Dict<'py>,
    parts: &Obj<'py>,
    mcp: &Obj<'py>,
    checks: Checks<'py>,
) -> PyResult<Option<Dict<'py>>> {
    let (bounds, allowed, check, source) = checks;
    bounds.call1((tool, args))?;
    let uid = session.getattr("uid")?;
    let sid = session.getattr("sid")?;
    if !allowed
        .call1((&uid, &sid, body.getattr("tool")?))?
        .is_truthy()?
    {
        return Err(PyErr::from_value(mcp.call_method1(
            "refused",
            ("Инструмент недоступен в этом разделе MCP", "invalid", 422),
        )?));
    }
    if mcp
        .call_method1("row", (&uid, &sid))?
        .get_item("protected")?
        .is_truthy()?
        && mcp
            .call_method1("has_url", (body.getattr("arguments")?,))?
            .is_truthy()?
    {
        return Err(PyErr::from_value(mcp.call_method1(
            "refused",
            (mcp.getattr("URL_REFUSED")?, "protected"),
        )?));
    }
    if body.getattr("record")?.is_truthy()? {
        check.call1((&uid,))?;
    }
    if parts.len()? > 1 {
        return Ok(Some(mcp_speech_batch(parts, args, tool)?));
    }
    let origin = body.getattr("origin")?;
    if !origin.is_none() {
        source.call1((uid, origin, session.getattr("url")?))?;
    }
    Ok(None)
}

#[pyfunction]
pub(crate) fn mcp_retry_source<'py>(
    uid: &Obj<'py>,
    section: &str,
    row: &Obj<'py>,
    active: &Obj<'py>,
    source: &Obj<'py>,
    refused: &Obj<'py>,
) -> PyResult<Retry<'py>> {
    let py = uid.py();
    let raw = row.get_item("result")?;
    let saved = if raw.is_truthy()? {
        json_decode(&raw)?
    } else {
        PyDict::new(py).into_any()
    };
    let ids = mcp_retry_ids(&saved)?;
    let Some(ids) = ids.filter(|_| matches!(section, "photo" | "video")) else {
        return Err(PyErr::from_value(refused.call1((
            "Нет доступной повторной передачи",
            "gone",
            409,
        ))?));
    };
    if row.get_item("remote_id")?.is_truthy()? || active.contains(row.get_item("id")?)? {
        return Err(PyErr::from_value(refused.call1((
            "Нет доступной повторной передачи",
            "gone",
            409,
        ))?));
    }
    let pending = saved.get_item("retry_artifacts")?.cast_into::<PyList>()?;
    let origin = obj!(py,"server_id"=>row.get_item("server_id")?,"tool"=>row.get_item("tool")?,"stamp"=>row.get_item("stamp")?,"arguments"=>PyDict::new(py));
    let item = source.call1((uid, section, origin))?;
    // Успешная запись удаляет файл из retry_artifacts. Обходим снимок очереди.
    let snapshot = pending.get_slice(0, pending.len());
    Ok((saved, ids, snapshot, item))
}

#[pyfunction]
fn mcp_deletion_route<'py>(
    db: &Obj<'py>,
    uid: &Obj<'py>,
    section: &str,
    row: &Obj<'py>,
    active: &Obj<'py>,
    refused: &Obj<'py>,
) -> PyResult<bool> {
    let rid = row.get_item("id")?;
    if section == "transcribe" && mcp_legacy_transcript(db, &rid, uid)?.is_truthy()? {
        return Ok(true);
    }
    if section == "translate" {
        let result = row.get_item("result")?;
        if result.is_truthy()?
            && json_decode(&result)?
                .call_method1("get", ("translation_id",))?
                .is_truthy()?
        {
            return Err(PyErr::from_value(refused.call1((
                "Запись истории MCP недоступна",
                "not_found",
                404,
            ))?));
        }
    }
    if row.get_item("remote_id")?.is_truthy()?
        || row.get_item("status")?.eq("saving")?
        || active.contains(rid)?
    {
        return Err(PyErr::from_value(
            refused.call1(("Дождитесь завершения задания MCP",))?,
        ));
    }
    Ok(false)
}

#[pyfunction]
pub(super) fn mcp_delete_history<'py>(
    db: &Obj<'py>,
    uid: &Obj<'py>,
    section: &str,
    row: &Obj<'py>,
    active: &Obj<'py>,
    refused: &Obj<'py>,
) -> PyResult<Option<List<'py>>> {
    if mcp_deletion_route(db, uid, section, row, active, refused)? {
        return Ok(None); // Прежняя расшифровка удаляется через свой раздел.
    }
    write(db, false, || {
        mcp_delete_record(db, uid, section, &row.get_item("id")?)
    })
    .map(Some)
}

#[pyfunction]
pub(super) fn mcp_delete_gallery<'py>(
    db: &Obj<'py>,
    row: &Obj<'py>,
    files: Triple<'py>,
    active: Pair<'py>,
    exception: &Obj<'py>,
) -> PyResult<Bound<'py, PySet>> {
    if active.0.contains(row.get_item("status")?)?
        || active.1.contains(row.get_item("mcp_job_id")?)?
    {
        let detail = obj!(db.py(),"code"=>"running","message"=>"Дождитесь завершения задания MCP");
        return Err(PyErr::from_value(exception.call1((409, detail))?));
    }
    write(db, false, || {
        mcp_remove_gallery_file(db, row, &files.0, &files.1, &files.2)
    })
}

#[pyfunction]
pub(super) fn mcp_gallery_inputs<'py>(
    uid: &Obj<'py>,
    body: &Obj<'py>,
    file: &Obj<'py>,
    image: &Obj<'py>,
    mime: &Obj<'py>,
    mask: &Obj<'py>,
    check: &Obj<'py>,
) -> PyResult<(Dict<'py>, List<'py>)> {
    let existing = PyDict::new(uid.py());
    let pending = PyList::empty(uid.py());
    if body.getattr("record")?.is_truthy()? {
        check.call1((uid,))?;
        let source = file.getattr("media_id")?;
        if source.is_none() {
            pending.append(("gallery_source", image, mime, "studio-source.png", true))?;
        } else {
            existing.set_item("gallery_source", source)?;
        }
        if !mask.is_none() {
            let id = body
                .getattr("files")?
                .get_item("mask_artifact_id")?
                .getattr("media_id")?;
            if id.is_none() {
                pending.append(("gallery_mask", mask, "image/png", "studio-mask.png", false))?;
            } else {
                existing.set_item("gallery_mask", id)?;
            }
        }
    }
    Ok((existing, pending))
}

#[pyfunction]
pub(crate) fn mcp_watch_action<'py>(
    db: &Obj<'py>,
    row: &Obj<'py>,
    queue: &Obj<'py>,
    end: &Obj<'py>,
) -> PyResult<(bool, Option<Dict<'py>>)> {
    let remote = row.get_item("remote_id")?;
    if !remote.eq(queue)? {
        return Ok((false, Some(obj!(db.py(),"job_id"=>remote))));
    }
    let rid = row.get_item("id")?;
    if mcp_history_exists(db, &rid)?.is_truthy()? {
        if row.get_item("status")?.eq("queued")? {
            return Ok((true, None));
        }
        end.call1((rid, "failed", "Не удалось запустить часть озвучки MCP"))?;
    }
    Ok((false, None))
}

#[pyfunction]
pub(crate) fn mcp_watch_failure(error: &Obj<'_>, rid: &Obj<'_>, end: &Obj<'_>) -> PyResult<()> {
    let detail = error.getattr("detail")?;
    if error.getattr("status_code")?.eq(401)?
        || (detail.is_instance_of::<PyDict>()
            && matches!(
                detail.call_method1("get", ("code",))?.extract::<&str>(),
                Ok("history_changed" | "cleaner_forced")
            ))
    {
        end.call1((rid, "cancelled"))?;
    }
    Ok(())
}

#[pyfunction]
pub(super) fn mcp_artifact_headers<'py>(
    session: &Obj<'py>,
    request: &Obj<'py>,
    make: &Obj<'py>,
) -> PyResult<Option<Dict<'py>>> {
    let py = session.py();
    let base = session.call_method("headers", (), Some(&obj!(py,"rpc"=>false)))?;
    let headers = make.call1((base,))?;
    headers.set_item("Accept-Encoding", "identity")?;
    headers.call_method1("pop", ("Range", py.None()))?;
    let value = request
        .getattr("headers")?
        .call_method1("get", ("range", ""))?;
    let range = value.extract::<&str>()?;
    if !range.is_empty() {
        if !crate::link_delivery::valid_range(range) {
            return Ok(None);
        }
        headers.set_item("Range", range)?;
    }
    Ok(Some(
        py.get_type::<PyDict>().call1((headers,))?.cast_into()?,
    ))
}

#[pyfunction]
pub(super) fn mcp_artifact_response<'py>(
    response: &Obj<'py>,
    mime: &Obj<'py>,
    name: &Obj<'py>,
    limit: u64,
    inline: &Obj<'py>,
    media: &Obj<'py>,
    errors: Pair<'py>,
) -> PyResult<Dict<'py>> {
    let (refused, gone) = errors;
    let status = response.getattr("status_code")?.extract()?;
    let headers = mcp_stream_headers(status, &response.getattr("headers")?, Some(limit))?;
    if status == 404 {
        return Err(PyErr::from_value(refused.call1((
            gone,
            "not_found",
            404,
        ))?));
    }
    let Some(out) = headers else {
        return Err(PyErr::from_value(
            refused.call1(("Файл MCP недоступен или превышает предел загрузки",))?,
        ));
    };
    if status != 416 && !inline.contains(mime)? {
        let disposition = if name.is_truthy()? {
            media.call_method1("disposition", (name,))?
        } else {
            let extension = media.getattr("EXT")?.call_method1("get", (mime, ".bin"))?;
            PyString::new(
                response.py(),
                &format!("attachment; filename=\"result{extension}\""),
            )
            .into_any()
        };
        out.set_item("Content-Disposition", disposition)?;
    }
    Ok(out)
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(mcp_photo_origin, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_task_plan, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_task_ready, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_retry_source, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_deletion_route, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_delete_history, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_delete_gallery, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_gallery_inputs, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_watch_action, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_watch_failure, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_artifact_headers, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_artifact_response, m)?)?;
    Ok(())
}
