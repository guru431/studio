//! Eligibility for speech and sharing, including changes in protection since creation.
use crate::audio_dispatch::speech_translation_query;
use crate::audio_history::{speech_dialog, speech_sample};
use crate::owner_records::protected_record;
use crate::speech_history::{speech_latest, speech_translation_routed};
use crate::sqlite::{Db, Obj};
use pyo3::prelude::*;
use pyo3::types::PyDict;

#[pyfunction]
pub(super) fn reading_voice<'py>(
    db: &Obj<'py>,
    uid: &Obj<'py>,
    conn: &Obj<'py>,
    model: &Obj<'py>,
    order: &str,
    presets: &Obj<'py>,
    fallback: &Obj<'py>,
) -> PyResult<Option<(Obj<'py>, Obj<'py>)>> {
    let (sql, args) = speech_latest(uid, conn, model, order)?;
    let last = db.one(&sql, args)?;
    if conn.getattr("kind")?.eq("srvllm")? {
        return speech_sample(db, uid, &last);
    }
    let voices = presets.call1((conn, model))?;
    crate::narration::voice_default(
        voices.cast::<PyDict>()?,
        &last,
        conn.getattr("s06")?.is_truthy()?,
        fallback,
    )
}

#[pyfunction]
pub(super) fn reading_origin<'py>(
    db: &Obj<'py>,
    uid: &Obj<'py>,
    origin: &Obj<'py>,
    dialog_routed: &Obj<'py>,
    private_scan: &Obj<'py>,
    connection_routed: &Obj<'py>,
) -> PyResult<Option<&'static str>> {
    let kind = origin.getattr("kind")?;
    if kind.eq("chat")? {
        let (dialog, routed) = speech_dialog(db, uid, &origin.getattr("id")?)?;
        if routed || dialog_routed.call1((uid, dialog))?.is_truthy()? {
            return Ok(Some("cleaner_dialog"));
        }
    } else if kind.eq("translate")? || kind.eq("ocr")? {
        let scan = kind.eq("ocr")?;
        let table = if scan { "scans" } else { "translations" };
        let id = origin.getattr("id")?;
        if protected_record(db, table, uid.extract()?, &id)? {
            return Ok(Some("protected"));
        }
        if scan {
            if db
                .one("SELECT 1 FROM scans WHERE id=? AND user_id=?", (&id, uid))?
                .is_truthy()?
                && private_scan.call1((id,))?.is_truthy()?
            {
                return Ok(Some("cleaner_ocr"));
            }
        } else {
            let (sql, args) = speech_translation_query(uid.extract()?, id);
            let row = db.one(sql, args)?;
            let routed = match speech_translation_routed(&row)? {
                Some(routed) => routed,
                None => connection_routed
                    .call1((uid, row.get_item("connection_id")?))?
                    .is_truthy()?,
            };
            if routed {
                return Ok(Some("cleaner_translate"));
            }
        }
    }
    Ok(None)
}

#[pyfunction]
pub(super) fn delivery_item<'py>(
    db: &Obj<'py>,
    kind: &str,
    row: &Obj<'py>,
    galleries: &Obj<'py>,
    require: &Obj<'py>,
) -> PyResult<Option<&'static str>> {
    match kind {
        "translations" if row.get_item("mcp_share_blocked")?.is_truthy()? => {
            return Ok(Some(
                "Перевод защищённого источника нельзя открыть по ссылке",
            ));
        }
        "transcripts" | "scans" | "speeches" => {
            require.call1((row,))?;
        }
        "speech_chats" => {
            for entry in row.try_iter()? {
                require.call1((entry?,))?;
            }
        }
        _ => {}
    }
    if galleries.contains(kind)?
        && row.call_method0("keys")?.contains("mcp_server_id")?
        && db
            .one(
                "SELECT 1 FROM mcp_servers WHERE id = ? AND protected = 0",
                (row.get_item("mcp_server_id")?,),
            )?
            .is_none()
    {
        return Ok(Some("Файл защищённого источника нельзя открыть по ссылке"));
    }
    Ok(None)
}

#[pyfunction]
pub(super) fn delivery_pin_failure<'py>(
    db: &Obj<'py>,
    row: &Obj<'py>,
    ip: &Obj<'py>,
    detail: &Obj<'py>,
    record: &Obj<'py>,
    reserved: i64,
    limits: (i64, i64),
) -> PyResult<Option<i64>> {
    let (maximum, pause) = limits;
    let uid = row.get_item("user_id")?;
    let id = row.get_item("id")?;
    let fails = db
        .one(
            "UPDATE chat_shares SET fails = fails + 1 WHERE id = ? RETURNING fails",
            (&id,),
        )?
        .get_item(0)?
        .extract::<i64>()?;
    let options = obj!(db.py(),"detail"=>detail,"ip"=>ip);
    record.call((&uid, "share_pin_fail"), Some(&options))?;
    if fails >= maximum {
        db.run("DELETE FROM chat_shares WHERE id = ?", (id,))?;
        options.set_item("detail", "revoked")?;
        record.call((uid, "share_locked"), Some(&options))?;
        return Ok(Some(fails));
    }
    if reserved == pause {
        options.set_item("detail", "pause")?;
        record.call((uid, "share_locked"), Some(&options))?;
    }
    Ok(None)
}

#[pyfunction]
pub(super) fn delivery_password_failure<'py>(
    db: &Obj<'py>,
    row: &Obj<'py>,
    request: &Obj<'py>,
    ip: &Obj<'py>,
    record: &Obj<'py>,
    maximum: i64,
) -> PyResult<bool> {
    let uid = row.get_item("user_id")?;
    let id = row.get_item("id")?;
    let fails=db.one("INSERT INTO project_link_failures(link_id,failures) VALUES(?,1) ON CONFLICT(link_id) DO UPDATE \
                      SET failures=failures+1 RETURNING failures",(&id,))?.get_item(0)?;
    let notice = |event: &str| -> PyResult<()> {
        let options = obj!(db.py(),"ip"=>ip.call1((request,))?);
        record.call((&uid, event), Some(&options))?;
        Ok(())
    };
    notice("file_link_password_fail")?;
    if fails.ge(maximum)? {
        db.run("DELETE FROM project_links WHERE id=?", (id,))?;
        notice("file_link_revoke")?;
        return Ok(true);
    }
    Ok(false)
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(reading_voice, m)?)?;
    m.add_function(wrap_pyfunction!(reading_origin, m)?)?;
    m.add_function(wrap_pyfunction!(delivery_item, m)?)?;
    m.add_function(wrap_pyfunction!(delivery_pin_failure, m)?)?;
    m.add_function(wrap_pyfunction!(delivery_password_failure, m)?)?;
    Ok(())
}
