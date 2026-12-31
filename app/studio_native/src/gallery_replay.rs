//! Снимки маршрутов фото, допуск перезапуска, страницы ленты и ошибки видео.
use crate::agent_json::{json_decode, json_encode};
use crate::gallery::{image_view, mcp_photo_view};
use crate::gallery_state::{photo_deliver, photo_end_queued};
use crate::gallery_tasks::{gallery_page, photo_recovered};
use pyo3::IntoPyObjectExt;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList};

type Value<'py> = Bound<'py, PyAny>;
type List<'py> = Bound<'py, PyList>;
type Dict<'py> = Bound<'py, PyDict>;

// Вставки — фиксированные списки и условия сервера. Фильтры запроса передаются отдельно.
#[pyfunction]
fn gallery_feed_sql(tools: &Value<'_>, photo_result: Option<&str>) -> String {
    if let Some(photo_result) = photo_result {
        return format!(
            r#"
SELECT COALESCE(m.id, j.id) AS id, j.user_id, j.id AS mcp_job_id, j.server AS mcp_server,
       j.tool, j.status, j.error, j.model, j.prompt, j.created, j.finished, m.id AS media_id, j.server_id,
       json_extract(j.result, '$.photo') AS photo,
       substr(json_extract(j.result, '$.text'), 1, 100) AS report
FROM mcp_section_jobs j
LEFT JOIN mcp_section_files f ON f.job_id = j.id AND f.user_id = j.user_id AND {photo_result}
  AND EXISTS (SELECT 1 FROM media mf WHERE mf.id = f.media_id AND mf.user_id = j.user_id AND mf.mime LIKE 'image/%')
LEFT JOIN media m ON m.id = f.media_id AND m.user_id = j.user_id
WHERE j.section = 'photo' AND j.tool IN {tools}
  AND (m.id IS NOT NULL OR (f.media_id IS NULL AND j.status <> 'completed'))
  AND NOT EXISTS (SELECT 1 FROM mcp_gallery_trash g WHERE g.id = COALESCE(m.id, j.id) AND g.user_id = j.user_id)
"#
        );
    }
    format!(
        r#"
SELECT COALESCE(f.media_id, j.id) AS id, j.user_id, j.id AS mcp_job_id, j.server_id, j.server, j.tool, j.stamp,
       j.status, j.error, COALESCE(NULLIF(j.model, ''), CASE
           WHEN instr(substr(json_extract(j.result, '$.text'), 1, 256), '. Запрос для Wan:') > 0 THEN 'wan' ELSE '' END
       ) AS model, j.model AS requested_model, j.prompt, j.created, j.finished, f.media_id,
       json_extract(j.result, '$.video') AS video, substr(json_extract(j.result, '$.text'), 1, 256) AS report,
       source.id AS source_media_id
FROM mcp_section_jobs j
LEFT JOIN (
    SELECT f.job_id, f.user_id, f.media_id FROM mcp_section_files f JOIN media m ON m.id = f.media_id
    WHERE m.user_id = f.user_id AND m.mime LIKE 'video/%'
) f ON f.job_id = j.id AND f.user_id = j.user_id
LEFT JOIN media source ON source.id = json_extract(j.result, '$.video.source_media_id') AND source.user_id = j.user_id
WHERE j.section = 'video' AND j.tool IN {tools}
  AND (f.media_id IS NOT NULL OR j.status <> 'completed')
  AND NOT EXISTS (SELECT 1 FROM mcp_gallery_trash g WHERE g.id = COALESCE(f.media_id, j.id) AND g.user_id = j.user_id)
"#
    )
}

#[pyfunction]
pub(super) fn gallery_row<'py>(
    uid: i64,
    ident: Value<'py>,
    video: bool,
) -> (String, (Value<'py>, i64)) {
    let table = if video { "videos" } else { "images" };
    (
        format!("SELECT * FROM {table} WHERE id = ? AND user_id = ? AND deleted IS NULL"),
        (ident, uid),
    )
}

#[pyfunction]
fn photo_gateways<'py>(links: &Value<'py>) -> PyResult<List<'py>> {
    let result = PyList::empty(links.py());
    for link in links.try_iter()? {
        let conn = link?.getattr("connection")?;
        if conn.getattr("kind")?.eq("srvllm")? && conn.getattr("proxied")?.is_truthy()? {
            result.append(conn)?;
        }
    }
    Ok(result)
}

#[pyfunction]
fn photo_route<'py>(
    endpoint: &Value<'py>,
    alias: &Value<'py>,
    mode: &Value<'py>,
) -> PyResult<Value<'py>> {
    let route = PyList::empty(endpoint.py());
    route.call_method1("extend", (endpoint,))?;
    route.append(alias)?;
    route.append(mode)?;
    json_encode(&route, true, true, false, None, None)
}

#[pyfunction]
pub(super) fn photo_restart_target<'py>(
    row: &Value<'py>,
    chain: &Value<'py>,
    gateways: &Value<'py>,
    upscale_mode: &Value<'py>,
    resolve: &Value<'py>,
) -> PyResult<Option<Value<'py>>> {
    let py = row.py();
    let route = row.get_item("route")?;
    if !route.is_truthy()? {
        return Ok(None);
    }
    let saved = json_decode(&route)?.get_item(0)?;
    let uid = row.get_item("user_id")?;
    let model = row.get_item("model")?;
    let step = chain.call1((&uid, row))?.get_item(-1)?;
    if step.get_item("kind")?.eq("upscale")? {
        for conn in gateways.call1((uid,))?.try_iter()? {
            let conn = conn?;
            if conn.getattr("id")?.eq(&saved)?
                && upscale_mode.call1((&conn, &model))?.is_truthy()?
            {
                let scale = step.call_method1("get", ("scale", 2))?;
                return Ok(Some((conn, model, scale).into_bound_py_any(py)?));
            }
        }
        return Ok(None);
    }
    let (conn, alias): (Value, Value) = resolve.call1((uid, "photo", saved, model))?.extract()?;
    Ok(Some((conn, alias, py.None()).into_bound_py_any(py)?))
}

#[pyfunction]
pub(super) fn photo_restart_job<'py>(
    row: &Value<'py>,
    target: &Value<'py>,
    route: &Value<'py>,
    mask_allowed: &Value<'py>,
    detail: &str,
) -> PyResult<Option<Dict<'py>>> {
    if target.is_none() {
        return Ok(None);
    }
    let (conn, model, scale): (Value, Value, Value) = target.extract()?;
    if conn.is_none()
        || !route.call1((&conn, &model))?.eq(row.get_item("route")?)?
        || (!row.get_item("mask_media_id")?.is_none()
            && !mask_allowed.call1((&conn, &model))?.is_truthy()?)
    {
        return Ok(None);
    }
    photo_recovered(row, &conn, &model, detail, &scale).map(Some)
}

#[pyfunction]
pub(super) fn photo_shutdown(
    jobs: &Value<'_>,
    interrupted: &str,
    restarting: &str,
    now: &Value<'_>,
    store: &Value<'_>,
) -> PyResult<()> {
    for job in jobs.try_iter()? {
        let job = job?;
        if job.getattr("state")?.eq("queued")? {
            let reason = if job.getattr("resumed")?.is_truthy()? {
                interrupted
            } else {
                restarting
            };
            photo_end_queued(&job, "error", reason, now.call0()?.extract()?)?;
            store.call1((job,))?;
        }
    }
    Ok(())
}

#[pyfunction]
pub(super) fn photo_text_view<'py>(
    job: &Value<'py>,
    uid: &Value<'py>,
    kind: &Value<'py>,
    now: &Value<'py>,
    words: &Value<'py>,
) -> PyResult<(bool, Option<Dict<'py>>)> {
    let py = job.py();
    if job.is_none() || !job.getattr("user_id")?.eq(uid)? || !job.getattr("kind")?.eq(kind)? {
        return Ok((
            false,
            Some(obj!(py,"code"=>"gone","message"=>"задание забыто или не существовало")),
        ));
    }
    if !job.getattr("state")?.eq("done")? {
        return Ok((true, None));
    }
    if let Some(result) = photo_deliver(job, now)? {
        Ok((true, Some(result)))
    } else {
        Ok((
            false,
            Some(obj!(py,"code"=>"gone","message"=>words.get_item(kind)?.get_item(1)?)),
        ))
    }
}

#[pyfunction]
pub(super) fn photo_feed<'py>(
    native: &Value<'py>,
    remote: &Value<'py>,
    limit: usize,
    newer: bool,
    local: &Value<'py>,
) -> PyResult<Dict<'py>> {
    let py = native.py();
    let records = PyList::empty(py);
    records.call_method1("extend", (native,))?;
    records.call_method1("extend", (remote,))?;
    let args = obj!(py,"with_chain"=>false);
    let items = PyList::empty(py);
    for row in gallery_page(&records, limit, newer)? {
        if row.call_method0("keys")?.contains("mcp_job_id")? {
            items.append(mcp_photo_view(&row)?)?;
        } else {
            items.append(local.call((row,), Some(&args))?)?;
        }
    }
    Ok(obj!(py,"items"=>items))
}

#[pyfunction]
pub(super) fn photo_list_entry<'py>(
    row: &Value<'py>,
    chain: &Value<'py>,
    jobs: &Dict<'py>,
    end: f64,
) -> PyResult<Dict<'py>> {
    let started = if let Some(job) = jobs.get_item(row.get_item("id")?)?.filter(|v| !v.is_none()) {
        job.getattr("started")?
    } else {
        row.get_item("created")?
    };
    image_view(row, chain, started.extract()?, end)
}

#[pyfunction]
pub(super) fn video_feed<'py>(
    native: &Value<'py>,
    remote: &Value<'py>,
    steps: &Value<'py>,
    limit: usize,
    newer: bool,
    local: &Value<'py>,
    external: &Value<'py>,
) -> PyResult<Dict<'py>> {
    let py = native.py();
    let items = PyList::empty(py);
    let args = obj!(py,"with_chain"=>false);
    for row in native.try_iter()? {
        let row = row?;
        args.set_item("steps", steps.get_item(row.get_item("id")?)?)?;
        items.append(local.call((row,), Some(&args))?)?;
    }
    let args = obj!(py,"with_chain"=>false);
    for row in remote.try_iter()? {
        items.append(external.call((row?,), Some(&args))?)?;
    }
    Ok(obj!(py,"items"=>gallery_page(&items,limit,newer)?))
}

#[pyfunction]
pub(super) fn video_partial<'py>(
    ident: Value<'py>,
    state: &str,
    clause: &str,
) -> Option<(String, (Value<'py>,))> {
    matches!(state,"failed"|"cancelled").then(||(
        format!("SELECT media_id FROM videos WHERE id=? AND {clause} AND assembled_seconds>0 AND media_id IS NOT NULL"),(ident,)))
}

#[pyfunction]
pub(super) fn video_unreachable<'py>(
    error: &Value<'py>,
    timeout: &Value<'py>,
    seconds: &Value<'py>,
) -> PyResult<(u16, Dict<'py>)> {
    let py = error.py();
    if error.is_instance(timeout)? {
        return Ok((
            504,
            obj!(py,"code"=>"timeout","message"=>format!("шлюз не ответил за {seconds} с")),
        ));
    }
    let kind = error.get_type().name()?;
    Ok((
        502,
        obj!(py,"code"=>"gateway","message"=>format!("шлюз недоступен: {kind}")),
    ))
}

#[pyfunction]
pub(super) fn video_lost<'py>(
    detail: &Value<'py>,
    chosen: bool,
    unfound: &str,
    manual: &str,
) -> PyResult<Dict<'py>> {
    let note = if chosen { unfound } else { manual };
    let message = detail.get_item("message")?;
    Ok(obj!(detail.py(),"code"=>detail.get_item("code")?,"message"=>format!("{message} — {note}")))
}

#[pyfunction]
pub(super) fn video_repeat_note<'py>(detail: &Value<'py>) -> PyResult<Value<'py>> {
    if detail.is_instance_of::<PyDict>() {
        detail.call_method1("get", ("message",))
    } else {
        Ok(detail.str()?.into_any())
    }
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(gallery_feed_sql, m)?)?;
    m.add_function(wrap_pyfunction!(gallery_row, m)?)?;
    m.add_function(wrap_pyfunction!(photo_gateways, m)?)?;
    m.add_function(wrap_pyfunction!(photo_route, m)?)?;
    m.add_function(wrap_pyfunction!(photo_restart_target, m)?)?;
    m.add_function(wrap_pyfunction!(photo_restart_job, m)?)?;
    m.add_function(wrap_pyfunction!(photo_shutdown, m)?)?;
    m.add_function(wrap_pyfunction!(photo_text_view, m)?)?;
    m.add_function(wrap_pyfunction!(photo_feed, m)?)?;
    m.add_function(wrap_pyfunction!(photo_list_entry, m)?)?;
    m.add_function(wrap_pyfunction!(video_feed, m)?)?;
    m.add_function(wrap_pyfunction!(video_partial, m)?)?;
    m.add_function(wrap_pyfunction!(video_unreachable, m)?)?;
    m.add_function(wrap_pyfunction!(video_lost, m)?)?;
    m.add_function(wrap_pyfunction!(video_repeat_note, m)?)?;
    Ok(())
}
