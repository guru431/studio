//! Переходы между состояниями скана и перевода. База остаётся в потоке цикла событий.
use super::prefix;
use crate::{
    async_task::{Task, Value},
    document_batches::scan_waiting_count,
    document_jobs::document_card,
    scan_processing::{document_media_path, scan_change_name},
    scan_sources::{scan_page_access, translation_enqueue_file},
    sqlite::Obj,
    translation_delivery::{scan_tool_page, translation_mcp_error},
    translation_history::{translation_fetch, translation_finish, translation_restore_scans},
    translation_intake::translation_read_plan,
    translation_io::unread_scan,
    translation_service::translation_save_preferences,
    translation_updates::translation_page_states,
};
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList};

type Triple<'py> = (Obj<'py>, Obj<'py>, Obj<'py>);

#[pyfunction]
fn document_read_media(uid: i64, id: Value, translation: bool) -> Task {
    Task::new(move |io| async move {
        io.wait(|py| {
            let path = document_media_path(uid, id.bind(py), translation)?;
            let read = py
                .import("studio_native")?
                .getattr("core")?
                .getattr("document_media_bytes")?;
            py.import("asyncio")?
                .call_method1("to_thread", (read, path, translation))
        })
        .await
    })
}

#[pyfunction]
fn scan_file_for_export(uid: i64, id: Value) -> Task {
    Task::new(move |io| async move {
        let result = io
            .wait(|py| py.import("ocr")?.call_method1("_read", (uid, id)))
            .await;
        let Err(e) = result else { return result };
        Python::attach(|py| {
            let app = py.import("ocr")?;
            let (status, detail) = if e.is_instance(py, &app.getattr("_Missing")?) {
                (404, app.getattr("media")?.getattr("GONE")?)
            } else if e.is_instance(py, &app.getattr("OcrError")?) {
                (
                    503,
                    obj!(py, "code"=>"storage", "message"=>e.value(py).str()?).into_any(),
                )
            } else {
                return Err(e);
            };
            Err(PyErr::from_value(
                app.call_method1("HTTPException", (status, detail))?,
            ))
        })
    })
}

#[pyfunction]
fn document_tool_session(
    job: Value,
    input: Value,
    translation: Option<(String, String, String)>,
) -> Task {
    Task::new(move |io| async move {
        let scan = translation.is_none();
        let reply = io
            .wait(|py| {
                let uid = job.getattr(py, "user_id")?;
                let source = job.getattr(py, "mcp_source")?;
                let kind = if scan { "ocr" } else { "translate" };
                let session = py
                    .import("mcp_sections")?
                    .call_method1("media_tool", (uid, kind, &source))?;
                let native = py.import("studio_native")?;
                let core = native.getattr("core")?;
                if let Some((origin, lang, context)) = translation {
                    let call = core.getattr("translation_tool_request")?;
                    native.call_method1(
                        "within",
                        (session, call, job, source, input, origin, lang, context),
                    )
                } else {
                    native.call_method1(
                        "within",
                        (session, core.getattr("scan_tool_request")?, job, input),
                    )
                }
            })
            .await;
        Python::attach(|py| {
            let value = match reply {
                Err(e) if e.is_instance(py, &py.import("fastapi")?.getattr("HTTPException")?) => {
                    let message = translation_mcp_error(&e.value(py).getattr("detail")?, scan)?;
                    let (app, name) = if scan {
                        ("ocr", "PageFailed")
                    } else {
                        ("translate_text", "TranslateError")
                    };
                    return Err(PyErr::from_value(
                        py.import(app)?.call_method1(name, (message,))?,
                    ));
                }
                other => other?,
            };
            if !scan {
                return Ok(value);
            }
            // Проверку содержимого делаем уже после закрытия сеанса.
            let app = py.import("ocr")?;
            match scan_tool_page(
                value.bind(py),
                app.getattr("PAGE_TEXT_MAX")?.extract()?,
                app.getattr("EMPTY")?.extract()?,
            ) {
                Err(e) if e.is_instance_of::<PyValueError>(py) => Err(PyErr::from_value(
                    app.call_method1("PageFailed", (e.value(py).str()?,))?,
                )),
                result => result.map(Bound::unbind),
            }
        })
    })
}

#[pyfunction]
fn document_item_card<'py>(
    row: &Obj<'py>,
    translation: bool,
    previews: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    let py = row.py();
    let section = if translation { "translate" } else { "ocr" };
    let app = py.import(section)?;
    let previews = if translation && previews.is_none() && row.get_item("kind")?.eq("photo")? {
        app.call_method1(
            "_photo_previews",
            (PyList::new(py, [row.get_item("id")?])?,),
        )?
    } else {
        previews.clone()
    };
    let done = if translation {
        Some(app.getattr("DONE")?)
    } else {
        None
    };
    let card = document_card(
        row,
        app.getattr("JOBS")?.cast()?,
        &app.getattr("detail")?,
        &app.getattr("mcp_sections")?
            .getattr("public_media_source")?,
        done.as_ref().map(|value| value.extract()).transpose()?,
        &previews,
    )?;
    app.getattr("card")?
        .call_method1("mark", (card, section, row))
}

#[pyfunction]
fn scan_get_item<'py>(uid: i64, id: &Obj<'py>, brief: bool) -> PyResult<Obj<'py>> {
    let app = id.py().import("ocr")?;
    let row = app.call_method1("_row", (uid, id))?;
    app.call_method1(if brief { "_out" } else { "_full" }, (row,))
}

#[pyfunction]
fn scan_update_item<'py>(
    uid: i64,
    id: &Obj<'py>,
    page: Option<i64>,
    value: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    let app = id.py().import("ocr")?;
    if let Some(n) = page {
        app.call_method1("_edited", (uid, id, n, value))?;
        let message = if value.is_none() {
            "ocr %s: страница %d — распознанный текст"
        } else {
            "ocr %s: страница %d правлена"
        };
        app.getattr("log")?
            .call_method1("info", (message, prefix(id)?, n))?;
    } else {
        scan_change_name(&app.getattr("state")?.getattr("DB")?, uid, id, value)?;
        app.getattr("log")?
            .call_method1("info", ("ocr %s: переименован", prefix(id)?))?;
    }
    scan_get_item(uid, id, page.is_none())
}

#[pyfunction]
fn scan_readable<'py>(user_id: i64, sid: &Obj<'py>) -> PyResult<Obj<'py>> {
    let py = sid.py();
    let app = py.import("ocr")?;
    let row = app.call_method1("_row", (user_id, sid))?;
    scan_page_access(
        &app.getattr("state")?.getattr("DB")?,
        &row,
        sid,
        &py.None().into_bound(py),
        &app.getattr("TERMINAL")?,
        &app.getattr("HTTPException")?,
    )?;
    Ok(row)
}

#[pyfunction]
fn scan_prepare_layer<'py>(uid: i64, id: &Obj<'py>) -> PyResult<Bound<'py, PyDict>> {
    let app = id.py().import("ocr")?;
    let queued = app.call_method1("find_lines", (uid, id))?.is_truthy()?;
    if queued {
        app.call_method1("kick", (uid,))?;
    }
    Ok(obj!(id.py(), "ready"=>!queued))
}

#[pyfunction]
fn translation_read_file(user_id: i64, name: Value, data: Value) -> Task {
    Task::new(move |io| async move {
        io.wait(|py| {
            let app = py.import("translate")?;
            let (plan, name, reader) = translation_read_plan(
                user_id,
                name.bind(py),
                &app.getattr("documents")?.getattr("SUFFIXES")?,
                &app.getattr("sections")?.getattr("default")?,
                &app.getattr("HTTPException")?,
                app.getattr("FORMAT")?.extract()?,
            )?;
            let read = app.getattr("core")?.getattr("translation_read_input")?;
            app.getattr("asyncio")?
                .call_method1("to_thread", (read, plan, name, data, reader))
        })
        .await
    })
}

#[pyfunction]
fn translation_start_file<'py>(
    uid: i64,
    engine: Triple<'py>,
    file: Triple<'py>,
    languages: (Obj<'py>, Obj<'py>),
    parts: Triple<'py>,
    reader: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    let app = reader.py().import("translate")?;
    let ocr = app.getattr("ocr")?;
    let pages = parts.1.clone();
    let (tid, sid) = translation_enqueue_file(
        uid,
        engine,
        file,
        languages,
        parts,
        reader,
        (
            app.getattr("_check_queue")?,
            ocr.getattr("create")?,
            app.getattr("create")?,
        ),
    )?;
    if !sid.is_none() {
        ocr.call_method1("kick", (uid,))?;
        app.getattr("log")?.call_method1(
            "info",
            (
                "перевод %s: скан %s, %d стр. на распознавание",
                prefix(&tid)?,
                prefix(&sid)?,
                scan_waiting_count(&pages)?,
            ),
        )?;
    }
    app.call_method1("kick", (uid, "file"))?;
    Ok(tid)
}

#[pyfunction]
fn translation_save_glossary<'py>(uid: i64, body: &Obj<'py>) -> PyResult<Obj<'py>> {
    let app = body.py().import("translate")?;
    let count = translation_save_preferences(&app.getattr("state")?.getattr("DB")?, uid, body)?;
    app.getattr("log")?.call_method1(
        "info",
        ("перевод: глоссарий учётки %d — %d пар", uid, count),
    )?;
    app.call_method1("_glossary_out", (uid,))
}

#[pyfunction]
fn translation_finish_job(tid: &Obj<'_>, state_: &str, detail_: &str) -> PyResult<()> {
    let app = tid.py().import("translate")?;
    if translation_finish(
        &app.getattr("state")?.getattr("DB")?,
        tid,
        state_,
        detail_,
        &app.getattr("clock")?.call_method0("NOW")?,
    )? {
        app.getattr("push")?
            .call_method1("job_finished", ("translations", tid))?;
    }
    Ok(())
}

#[pyfunction]
fn translation_get_item<'py>(
    uid: i64,
    tid: &Obj<'py>,
    start: &Obj<'py>,
) -> PyResult<Bound<'py, PyDict>> {
    let app = tid.py().import("translate")?;
    let row = app.call_method1("_row", (uid, tid))?;
    translation_fetch(
        &app.getattr("state")?.getattr("DB")?,
        tid,
        &row,
        start,
        &app.getattr("_out")?,
        &app.getattr("JOBS")?.call_method1("get", (tid,))?,
    )
}

#[pyfunction]
fn translation_resume_item(uid: i64, tid: Value) -> Task {
    Task::new(move |io| async move {
        io.wait(|py| py.import("translate")?.call_method1("resume", (uid, &tid)))
            .await?;
        Python::attach(|py| {
            let app = py.import("translate")?;
            app.call_method1("_out", (app.call_method1("_row", (uid, tid))?,))
                .map(Bound::unbind)
        })
    })
}

#[pyfunction]
fn translation_cancel_scan(user_id: i64, scan_id: Value) -> Task {
    Task::new(move |io| async move {
        let cancel = io
            .wait(|py| {
                py.import("ocr")?
                    .call_method1("request_cancel", (user_id, scan_id))
            })
            .await;
        Python::attach(|py| {
            if let Err(e) = cancel {
                // Документ скана мог быть удалён.
                if !e.is_instance(py, &py.import("translate")?.getattr("HTTPException")?) {
                    return Err(e);
                }
            }
            Ok(py.None())
        })
    })
}

#[pyfunction]
fn translation_unread(sid: &Obj<'_>) -> PyResult<Option<String>> {
    let db = sid.py().import("state")?.getattr("DB")?;
    unread_scan(&translation_page_states(&db, sid)?)
}

#[pyfunction]
fn translation_restore_items(user_id: i64, ids: &Obj<'_>) -> PyResult<()> {
    let app = ids.py().import("translate")?;
    let restored = translation_restore_scans(
        &app.getattr("state")?.getattr("DB")?,
        user_id,
        ids,
        app.getattr("SCAN_WITH")?.extract()?,
        &app.getattr("search")?.getattr("reindex_item")?,
    )?;
    for sid in restored {
        app.getattr("log")?.call_method1(
            "info",
            ("перевод: скан %s возвращён с записью", prefix(&sid)?),
        )?;
    }
    Ok(())
}

#[pyfunction]
fn document_restart_queue(py: Python<'_>, translation: bool) -> PyResult<()> {
    let app = py.import(if translation { "translate" } else { "ocr" })?;
    let db = app.getattr("state")?.getattr("DB")?;
    let finish = app.getattr("_finish")?;
    let interrupted = app.getattr("INTERRUPTED")?;
    let (count, message) = if translation {
        let count = crate::translation_history::translation_recover(
            &db,
            &finish,
            interrupted.extract()?,
            &app.getattr("_photo_reader")?,
            &app.getattr("ocr")?.getattr("lease_lost")?,
            &app.getattr("HTTPException")?,
        )?;
        (count, "переводы: %d прервано перезапуском")
    } else {
        let count = crate::scan_history::scan_recover(
            &db,
            app.getattr("LEASE_KEY")?.extract()?,
            &app.getattr("lease_lost")?,
            &finish,
            interrupted.extract()?,
        )?;
        (count, "распознавания: %d прервано перезапуском")
    };
    if count != 0 {
        app.getattr("log")?
            .call_method1("warning", (message, count))?;
    }
    Ok(())
}

#[pyfunction]
fn scan_in_use(py: Python<'_>) -> PyResult<bool> {
    let app = py.import("ocr")?;
    Ok(app.getattr("EXTERNAL")?.is_truthy()?
        || crate::document_dispatch::scan_has_running(
            &app.getattr("state")?.getattr("DB")?,
            &app.getattr("RUNNING")?,
        )?)
}

#[pyfunction]
fn scan_layer_request<'py>(uid: i64, sid: &Obj<'py>) -> PyResult<Bound<'py, PyDict>> {
    let app = sid.py().import("ocr")?;
    let row = app.call_method1("_row", (uid, sid))?;
    crate::scan_intake::scan_layer_status(
        uid,
        sid,
        &row,
        &app.getattr("TERMINAL")?,
        &app.getattr("_lines_conn")?,
        &app.getattr("LINES_FAILED")?,
    )
}

#[pyfunction]
fn scan_pdf_layers<'py>(data: &Obj<'py>, scans: bool) -> PyResult<Obj<'py>> {
    let py = data.py();
    let app = py.import("ocr_render")?;
    crate::media_requests::document_pdf_layers(
        data,
        scans,
        py.import("document_worker")?.as_any(),
        &app.getattr("documents")?.getattr("pdf_pages")?,
        app.getattr("LAYER_MIN_CHARS")?.extract()?,
    )
}

#[pyfunction]
fn translation_snapshot_check(_slot: Value, job: Value, png: Value) -> Task {
    Task::new(move |io| async move {
        let content = io
            .wait(|py| {
                py.import("translate")?
                    .call_method1("_spotted", (&job, png))
            })
            .await?;
        Python::attach(|py| {
            py.import("translate")?.call_method1("_check", (job,))?;
            Ok(content)
        })
    })
}

#[pyfunction]
fn translation_read_snapshot(job: Value, png: Value) -> Task {
    Task::new(move |io| async move {
        io.wait(|py| {
            let native = py.import("studio_native")?;
            let slot = py.import("ocr")?.call_method1(
                "borrowed",
                (
                    job.getattr(py, "id")?,
                    job.getattr(py, "user_id")?,
                    job.getattr(py, "ocr_conn")?,
                ),
            )?;
            let check = native
                .getattr("core")?
                .getattr("translation_snapshot_check")?;
            native.call_method1("within", (slot, check, job, png))
        })
        .await
    })
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(document_restart_queue, m)?)?;
    m.add_function(wrap_pyfunction!(scan_in_use, m)?)?;
    m.add_function(wrap_pyfunction!(scan_layer_request, m)?)?;
    m.add_function(wrap_pyfunction!(scan_pdf_layers, m)?)?;
    m.add_function(wrap_pyfunction!(translation_read_snapshot, m)?)?;
    m.add_function(wrap_pyfunction!(translation_snapshot_check, m)?)?;
    m.add_function(wrap_pyfunction!(document_read_media, m)?)?;
    m.add_function(wrap_pyfunction!(scan_file_for_export, m)?)?;
    m.add_function(wrap_pyfunction!(document_tool_session, m)?)?;
    m.add_function(wrap_pyfunction!(document_item_card, m)?)?;
    m.add_function(wrap_pyfunction!(scan_get_item, m)?)?;
    m.add_function(wrap_pyfunction!(scan_update_item, m)?)?;
    m.add_function(wrap_pyfunction!(scan_readable, m)?)?;
    m.add_function(wrap_pyfunction!(scan_prepare_layer, m)?)?;
    m.add_function(wrap_pyfunction!(translation_read_file, m)?)?;
    m.add_function(wrap_pyfunction!(translation_start_file, m)?)?;
    m.add_function(wrap_pyfunction!(translation_save_glossary, m)?)?;
    m.add_function(wrap_pyfunction!(translation_finish_job, m)?)?;
    m.add_function(wrap_pyfunction!(translation_get_item, m)?)?;
    m.add_function(wrap_pyfunction!(translation_resume_item, m)?)?;
    m.add_function(wrap_pyfunction!(translation_cancel_scan, m)?)?;
    m.add_function(wrap_pyfunction!(translation_unread, m)?)?;
    m.add_function(wrap_pyfunction!(translation_restore_items, m)?)
}
