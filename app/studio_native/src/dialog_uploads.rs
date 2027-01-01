//! Черновики вложений, ссылки на распознавание и уборка пустых диалогов.
use crate::dialog_attachment_rules::dialog_create_scan;
use crate::sqlite::{Db, Obj};
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList};

#[pyfunction]
fn dialog_add_upload<'py>(
    db: &Obj<'py>,
    uid: i64,
    id: &Obj<'py>,
    file: (Obj<'py>, Obj<'py>, Obj<'py>),
    text: &Obj<'py>,
    now: &Obj<'py>,
    protected: &Obj<'py>,
) -> PyResult<Bound<'py, PyDict>> {
    let (kind, name, media) = file;
    let chars = if text.is_truthy()? { text.len()? } else { 0 };
    db.run("INSERT INTO attachments(id, user_id, message_id, kind, name, media_id, text, chars, created, cleaner_used) \
        VALUES (?, ?, NULL, ?, ?, ?, ?, ?, ?, ?)",(id,uid,&kind,&name,&media,text,chars,now,protected))?;
    Ok(obj!(db.py(),"id"=>id,"kind"=>kind,"name"=>name,"chars"=>chars,"media_id"=>media))
}

#[pyfunction]
fn dialog_rescan<'py>(
    db: &Obj<'py>,
    uid: i64,
    attachment: &Obj<'py>,
) -> PyResult<Option<Obj<'py>>> {
    if db
        .one(
            "SELECT 1 FROM attachments WHERE id = ? AND user_id = ?",
            (attachment, uid),
        )?
        .is_none()
    {
        return Ok(None);
    }
    // Пустой список — вложение на месте, но скана больше нет.
    db.all(
        "SELECT id FROM scans WHERE user_id = ? AND attachment_id = ? AND deleted IS NULL \
        ORDER BY created DESC, rowid DESC LIMIT 1",
        (uid, attachment),
    )
    .map(Some)
}

#[pyfunction]
pub(super) fn dialog_sweep_uploads<'py>(
    db: &Obj<'py>,
    now: &Obj<'py>,
    ttl: f64,
) -> PyResult<Obj<'py>> {
    db.run(
        "DELETE FROM chat_daily_usage WHERE created < ?",
        (now.call0()?.extract::<f64>()? - 7. * 86400.,),
    )?;
    db.all(
        "SELECT * FROM attachments WHERE message_id IS NULL AND created < ?",
        (now.call0()?.extract::<f64>()? - ttl,),
    )
}

#[pyfunction]
pub(super) fn dialog_unread_uploads<'py>(
    db: &Obj<'py>,
    chat: &Obj<'py>,
    target: &Obj<'py>,
) -> PyResult<Bound<'py, PyList>> {
    let rows = db.run(
        "SELECT a.id FROM attachments a JOIN messages m ON m.id = a.message_id \
        WHERE m.chat_id = ? AND m.unchosen = 0 AND (m.created, m.rowid) < (?, ?) \
        AND a.kind = 'document' AND a.text IS NULL",
        (chat, target.get_item("created")?, target.get_item("rowid")?),
    )?;
    let unread = PyList::empty(db.py());
    for row in rows.try_iter()? {
        unread.append(row?.get_item("id")?)?;
    }
    Ok(unread)
}

#[pyfunction]
pub(super) fn dialog_flag_upload<'py>(db: &Obj<'py>, attachment: &Obj<'py>) -> PyResult<()> {
    db.run(
        "UPDATE attachments SET cleaner_used = 1 WHERE id = ?",
        (attachment,),
    )?;
    Ok(())
}

#[pyfunction]
pub(super) fn dialog_drop_upload<'py>(db: &Obj<'py>, attachment: &Obj<'py>) -> PyResult<i64> {
    db.run(
        "DELETE FROM attachments WHERE id = ? AND message_id IS NULL",
        (attachment,),
    )?
    .getattr("rowcount")?
    .extract()
}

#[pyfunction]
fn dialog_find_upload<'py>(
    db: &Obj<'py>,
    attachment: &Obj<'py>,
    uid: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    db.one(
        "SELECT * FROM attachments WHERE id = ? AND user_id = ?",
        (attachment, uid),
    )
}

#[pyfunction]
pub(super) fn dialog_sweep_empty<'py>(db: &Obj<'py>, cutoff: &Obj<'py>) -> PyResult<i64> {
    db.run(
        "DELETE FROM chats WHERE title IS NULL AND updated < ? AND NOT EXISTS (SELECT 1 FROM \
        messages m WHERE m.chat_id = chats.id)",
        (cutoff,),
    )?
    .getattr("rowcount")?
    .extract()
}

#[pyfunction]
pub(super) fn dialog_preview_guard<'py>(
    db: &Obj<'py>,
    chat: &Obj<'py>,
    uid: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    db.one(
        "SELECT protected_used FROM chats WHERE id = ? AND user_id = ? AND deleted IS NULL",
        (chat, uid),
    )
}

#[pyfunction]
pub(super) fn dialog_preview_file<'py>(
    db: &Obj<'py>,
    chat: &Obj<'py>,
    attachment: &Obj<'py>,
    uid: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    db.one(
        "SELECT a.name, a.media_id, media.mime FROM attachments a JOIN messages msg ON msg.id = \
        a.message_id JOIN media ON media.id = a.media_id AND media.user_id = a.user_id WHERE \
        msg.chat_id = ? AND a.id = ? AND a.user_id = ?",
        (chat, attachment, uid),
    )
}

#[pyfunction]
pub(super) fn dialog_export_file<'py>(
    db: &Obj<'py>,
    media: &Obj<'py>,
    uid: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    db.one(
        "SELECT download_name,rel_path,size,created FROM media WHERE id=? AND user_id=?",
        (media, uid),
    )
}

type UploadPlan<'py> = (Obj<'py>, Obj<'py>, bool);
type Material<'py> = (
    &'static str,
    Obj<'py>,
    Obj<'py>,
    Obj<'py>,
    Obj<'py>,
    Obj<'py>,
);
type File<'py> = (Obj<'py>, Obj<'py>, Obj<'py>);

#[pyfunction]
pub(super) fn chat_upload_plan<'py>(
    uid: &Obj<'py>,
    name: &Obj<'py>,
    data: &Obj<'py>,
) -> PyResult<UploadPlan<'py>> {
    let py = uid.py();
    let app = py.import("chat_uploads")?;
    let path = app
        .getattr("PurePosixPath")?
        .call1((name.call_method0("lower")?,))?;
    let suffix = path.getattr("suffix")?;
    let photo = app.getattr("IMAGE_SUFFIXES")?.contains(&suffix)?
        || (!app
            .getattr("documents")?
            .getattr("SUFFIXES")?
            .contains(&suffix)?
            && app.call_method1("_is_photo", (data,))?.is_truthy()?);
    if photo {
        let max = app.getattr("MAX_UPLOAD")?.extract::<usize>()?;
        if data.len()? > max {
            return Err(PyErr::from_value(app.call_method1(
                "UploadError",
                (format!("фото должно быть не больше {} МиБ", max >> 20), 413),
            )?));
        }
    }
    let reader = if !photo && suffix.eq(".pdf")? {
        app.getattr("sections")?
            .call_method1("default", (uid, "ocr"))?
    } else {
        py.None().into_bound(py)
    };
    Ok((suffix, reader, photo))
}

// Вызывается в рабочем потоке. Состояние БД и выбор подключения остаются на основном цикле.
#[pyfunction]
pub(super) fn chat_upload_read<'py>(
    name: &Obj<'py>,
    data: &Obj<'py>,
    plan: UploadPlan<'py>,
    ocr: &Obj<'py>,
) -> PyResult<Material<'py>> {
    let py = name.py();
    let app = py.import("chat_uploads")?;
    let (suffix, reader, photo) = plan;
    let empty = || py.None().into_bound(py);
    if photo {
        let body = app.call_method1("normalize_image", (data,))?;
        let filename = app
            .getattr("PurePosixPath")?
            .call1((name,))?
            .getattr("stem")?
            .add(".png")?;
        return Ok((
            "image",
            pyo3::types::PyString::new(py, "image/png").into_any(),
            body,
            filename,
            empty(),
            empty(),
        ));
    }
    let (text, scan) =
        if !reader.is_none() && reader.get_item(0)?.getattr("proxied")?.is_truthy()? {
            let pages = app
                .getattr("ocr_render")?
                .call_method1("pdf_scan_pages", (data,))?;
            ocr.call_method1("plan_pages", (pages,))?.extract()?
        } else if suffix.eq(".pdf")? {
            let pages = app
                .getattr("ocr_render")?
                .call_method1("pdf_layer_pages", (data,))?;
            (app.call_method1("_layer_text", (pages, reader))?, empty())
        } else {
            (
                app.getattr("documents")?
                    .call_method1("extract", (name, data))?,
                empty(),
            )
        };
    Ok((
        "document",
        app.getattr("DOC_MIME")?.get_item(suffix)?,
        data.clone(),
        name.clone(),
        text,
        scan,
    ))
}

#[pyfunction]
pub(super) fn chat_upload_commit<'py>(
    db: &Obj<'py>,
    uid: &Obj<'py>,
    id: &Obj<'py>,
    file: File<'py>,
    info: (Obj<'py>, Obj<'py>, bool),
    settings: File<'py>,
    services: File<'py>,
) -> PyResult<Bound<'py, PyDict>> {
    let (text, now, protected) = info;
    let (chat, reader, scan) = settings;
    let (ocr, cleaner, log) = services;
    let out = dialog_add_upload(
        db,
        uid.extract()?,
        id,
        file.clone(),
        &text,
        &now,
        &protected.into_pyobject(db.py())?.to_owned().into_any(),
    )?;
    let prefix = pyo3::types::PySlice::new(db.py(), 0, 8, 1);
    let short = id.get_item(&prefix)?;
    if scan.is_none() {
        log.call_method1(
            "info",
            (
                "вложение %s: %s, %d знаков",
                short,
                file.0,
                out.as_any().get_item("chars")?,
            ),
        )?;
    } else {
        let upload = (id.clone(), file.2, file.1, scan);
        let details = dialog_create_scan(
            db,
            uid,
            (chat, protected),
            reader.extract()?,
            upload,
            &ocr,
            &cleaner,
        )?;
        out.set_item("ocr", &details)?;
        ocr.call_method1("kick", (uid,))?;
        let sid = details.as_any().get_item("id")?.get_item(prefix)?;
        log.call_method1(
            "info",
            (
                "вложение %s: скан, %d стр. на распознавание (%s)",
                short,
                details.as_any().get_item("pages")?,
                sid,
            ),
        )?;
    }
    Ok(out)
}

#[pyfunction]
pub(super) fn chat_upload_removal<'py>(
    db: &Obj<'py>,
    uid: &Obj<'py>,
    att: &Obj<'py>,
    pending: &Obj<'py>,
    gone: &Obj<'py>,
    error: &Obj<'py>,
) -> PyResult<(Obj<'py>, Obj<'py>)> {
    let row = dialog_find_upload(db, att, uid)?;
    if row.is_none() {
        return Err(PyErr::from_value(gone.call1(("такого вложения нет",))?));
    }
    if !row.get_item("message_id")?.is_none() {
        let detail = obj!(db.py(),"code"=>"sent","message"=>"вложение уже отправлено");
        return Err(PyErr::from_value(error.call1((409, detail))?));
    }
    Ok((row, pending.call1((uid, PyList::new(db.py(), [att])?))?))
}

#[pyfunction]
pub(super) fn chat_upload_retry<'py>(
    db: &Obj<'py>,
    uid: i64,
    att: &Obj<'py>,
    ocr: &Obj<'py>,
    gone: &Obj<'py>,
) -> PyResult<Bound<'py, PyDict>> {
    let Some(rows) = dialog_rescan(db, uid, att)? else {
        return Err(PyErr::from_value(gone.call1(("такого вложения нет",))?));
    };
    if !rows.is_truthy()? {
        return Err(PyErr::from_value(
            gone.call1(("скана этого вложения больше нет",))?,
        ));
    }
    let id = rows.get_item(0)?.get_item("id")?;
    ocr.call_method1("retry", (uid, &id))?;
    ocr.call_method1("kick", (uid,))?;
    Ok(obj!(db.py(),"ocr"=>obj!(db.py(),"id"=>id)))
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(chat_upload_plan, m)?)?;
    m.add_function(wrap_pyfunction!(chat_upload_read, m)?)?;
    m.add_function(wrap_pyfunction!(chat_upload_commit, m)?)?;
    m.add_function(wrap_pyfunction!(chat_upload_removal, m)?)?;
    m.add_function(wrap_pyfunction!(chat_upload_retry, m)?)?;
    m.add_function(wrap_pyfunction!(dialog_add_upload, m)?)?;
    m.add_function(wrap_pyfunction!(dialog_rescan, m)?)?;
    m.add_function(wrap_pyfunction!(dialog_sweep_uploads, m)?)?;
    m.add_function(wrap_pyfunction!(dialog_unread_uploads, m)?)?;
    m.add_function(wrap_pyfunction!(dialog_flag_upload, m)?)?;
    m.add_function(wrap_pyfunction!(dialog_drop_upload, m)?)?;
    m.add_function(wrap_pyfunction!(dialog_find_upload, m)?)?;
    m.add_function(wrap_pyfunction!(dialog_sweep_empty, m)?)?;
    m.add_function(wrap_pyfunction!(dialog_preview_guard, m)?)?;
    m.add_function(wrap_pyfunction!(dialog_preview_file, m)?)?;
    m.add_function(wrap_pyfunction!(dialog_export_file, m)?)?;
    Ok(())
}
