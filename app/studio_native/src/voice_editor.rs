//! Записи и образцы голоса. Владение, ревизия активного WAV и переходы корзины.
use crate::agent_json::json_encode;
use crate::voice_samples::{INSERT, TRASH};
use pyo3::IntoPyObjectExt;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList};

type Value<'py> = Bound<'py, PyAny>;
type List<'py> = Bound<'py, PyList>;
type Dict<'py> = Bound<'py, PyDict>;

#[pyfunction]
pub(super) fn voice_query<'py>(
    uid: i64,
    voice: &Value<'py>,
    live: &str,
    many: bool,
) -> PyResult<(String, Value<'py>)> {
    let count = format!(
        "(SELECT count(*) FROM voice_samples s WHERE s.voice_id = v.id AND {live}) AS sample_count"
    );
    if many {
        Ok((
            format!(
                "SELECT v.*, {count} FROM voices v WHERE user_id = ? AND deleted IS NULL ORDER BY created, id"
            ),
            (uid,).into_bound_py_any(voice.py())?,
        ))
    } else {
        Ok((
            format!(
                "SELECT v.*, {count} FROM voices v WHERE v.id = ? AND v.user_id = ? AND v.deleted IS NULL"
            ),
            (voice, uid).into_bound_py_any(voice.py())?,
        ))
    }
}

#[pyfunction]
pub(super) fn voice_sample_query<'py>(
    uid: i64,
    voice: &Value<'py>,
    sample: &Value<'py>,
    live: &str,
    many: bool,
) -> PyResult<(String, Value<'py>)> {
    if many {
        Ok((
            format!(
                "SELECT * FROM voice_samples s WHERE voice_id = ? AND user_id = ? AND {live} ORDER BY created, id"
            ),
            (voice, uid).into_bound_py_any(voice.py())?,
        ))
    } else {
        Ok((
            format!(
                "SELECT * FROM voice_samples s WHERE id = ? AND voice_id = ? AND user_id = ? AND {live}"
            ),
            (sample, voice, uid).into_bound_py_any(voice.py())?,
        ))
    }
}

#[pyfunction]
pub(super) fn voice_activate<'py>(
    uid: i64,
    voice: &Value<'py>,
    sample: &Value<'py>,
) -> PyResult<(&'static str, Value<'py>)> {
    Ok((
        "UPDATE voices SET media_id = ?, ref_text = ?, duration = ? WHERE id = ? AND user_id = ?",
        (
            sample.get_item("media_id")?,
            sample.get_item("ref_text")?,
            sample.get_item("duration")?,
            voice,
            uid,
        )
            .into_bound_py_any(voice.py())?,
    ))
}

#[pyfunction]
pub(super) fn voice_insert<'py>(
    voice: &Value<'py>,
    uid: i64,
    name: &Value<'py>,
    text: &Value<'py>,
    media: &Value<'py>,
    duration: &Value<'py>,
    now: &Value<'py>,
) -> PyResult<(&'static str, Value<'py>)> {
    Ok((
        "INSERT INTO voices(id, user_id, name, ref_text, media_id, duration, created) VALUES (?, ?, ?, ?, ?, ?, ?)",
        (voice, uid, name, text, media, duration, now).into_bound_py_any(voice.py())?,
    ))
}

#[pyfunction]
pub(super) fn voice_draft_payload<'py>(
    uid: i64,
    mid: &Value<'py>,
    duration: &Value<'py>,
    now: &Value<'py>,
    lifetime: &Value<'py>,
) -> PyResult<Value<'py>> {
    let payload =
        ("voice-draft", uid, mid, duration, now.add(lifetime)?).into_bound_py_any(mid.py())?;
    json_encode(&payload, true, true, false, None, None)
}

#[pyfunction]
pub(super) fn voice_live_draft<'py>(
    draft: Value<'py>,
    uid: i64,
    alive: &Value<'py>,
    referenced: &Value<'py>,
) -> PyResult<Option<Value<'py>>> {
    if draft.is_truthy()? {
        let media = draft.get_item(0)?;
        if alive.call1((uid, &media))?.is_truthy()?
            && !referenced.call1((uid, media))?.is_truthy()?
        {
            return Ok(Some(draft));
        }
    }
    Ok(None)
}

#[pyfunction]
fn voice_retirement<'py>(
    uid: i64,
    media_ids: &Value<'py>,
    referenced: &Value<'py>,
    lookup: &Value<'py>,
) -> PyResult<(List<'py>, List<'py>)> {
    retirement(uid, media_ids, referenced, |mid| lookup.call1((mid, uid)))
}

pub(super) fn retirement<'py>(
    uid: i64,
    media_ids: &Value<'py>,
    referenced: &Value<'py>,
    lookup: impl Fn(&Value<'py>) -> PyResult<Value<'py>>,
) -> PyResult<(List<'py>, List<'py>)> {
    let rows = PyList::empty(media_ids.py());
    let keys = PyList::empty(media_ids.py());
    for media in media_ids.try_iter()? {
        let media = media?;
        if !referenced.call1((uid, &media))?.is_truthy()? {
            let row = lookup(&media)?;
            if !row.is_none() {
                let key = row.get_item(0)?;
                rows.append((&key, row.get_item(1)?))?;
                keys.append((key,))?;
            }
        }
    }
    Ok((rows, keys))
}

#[pyfunction]
pub(super) fn voice_samples_index<'py>(samples: &Value<'py>) -> PyResult<Dict<'py>> {
    let rows = PyDict::new(samples.py());
    for row in samples.try_iter()? {
        let row = row?;
        rows.set_item(row.get_item("id")?, row)?;
    }
    Ok(rows)
}

#[pyfunction]
pub(super) fn voice_retired<'py>(
    retired: &Value<'py>,
    now: &Value<'py>,
) -> PyResult<(&'static str, List<'py>)> {
    let rows = PyList::empty(retired.py());
    for sid in retired.try_iter()? {
        rows.append((sid?, now))?;
    }
    Ok((TRASH, rows))
}

#[pyfunction]
pub(super) fn voice_replace<'py>(
    current: &Value<'py>,
    previous: &Value<'py>,
    sample: &Value<'py>,
    media: &Value<'py>,
    text: &Value<'py>,
    duration: &Value<'py>,
) -> PyResult<Option<Value<'py>>> {
    let before = previous.get_item("media_id")?;
    if !sample.get_item("media_id")?.eq(&before)? {
        return Ok(None);
    }
    let active = current.get_item("media_id")?.eq(before)?;
    let args = (media, text, duration, sample.get_item("id")?);
    Ok(Some(
        (
            "UPDATE voice_samples SET media_id = ?, ref_text = ?, duration = ? WHERE id = ?",
            args,
            active,
        )
            .into_bound_py_any(current.py())?,
    ))
}

#[pyfunction]
pub(super) fn voice_add<'py>(
    uid: i64,
    voice: &Value<'py>,
    sample: &Value<'py>,
    text: &Value<'py>,
    media: &Value<'py>,
    duration: &Value<'py>,
    now: &Value<'py>,
) -> PyResult<(&'static str, Value<'py>)> {
    Ok((
        INSERT,
        (sample, voice, uid, text, media, duration, now).into_bound_py_any(voice.py())?,
    ))
}

#[pyfunction]
pub(super) fn voice_drop<'py>(
    voice: &Value<'py>,
    sample: &Value<'py>,
    now: &Value<'py>,
) -> PyResult<Option<Value<'py>>> {
    if voice.get_item("sample_count")?.le(1)? {
        return Ok(None);
    }
    let args = (sample.get_item("id")?, now.call0()?);
    let active = voice
        .get_item("media_id")?
        .eq(sample.get_item("media_id")?)?;
    Ok(Some((TRASH, args, active).into_bound_py_any(voice.py())?))
}

#[pyfunction]
pub(super) fn voice_order<'py>(row: &Value<'py>) -> PyResult<Value<'py>> {
    (("SELECT name FROM voices WHERE id = ?",(row.get_item("voice_id")?,)),
     ("SELECT count(*) FROM voice_samples o, voice_samples s WHERE s.id = ? AND o.voice_id = s.voice_id \
       AND (o.created, o.id) <= (s.created, s.id)",(row.get_item("id")?,))).into_bound_py_any(row.py())
}

#[pyfunction]
pub(super) fn voice_restore_allowed(
    uid: i64,
    counts: &Value<'_>,
    lookup: &Value<'_>,
    maximum: usize,
) -> PyResult<bool> {
    for row in counts.try_iter()? {
        let row = row?;
        let current = lookup
            .call1((uid, row.get_item(0)?))?
            .get_item("sample_count")?;
        if current.add(row.get_item(1)?)?.gt(maximum)? {
            return Ok(false);
        }
    }
    Ok(true)
}

#[pyfunction]
pub(super) fn voice_probe_error<'py>(
    conn: &Value<'py>,
    probing: &Value<'py>,
    uid: i64,
) -> PyResult<Option<Dict<'py>>> {
    let py = conn.py();
    if !conn.getattr("kind")?.eq("srvllm")? {
        return Ok(Some(
            obj!(py,"code"=>"voice","message"=>"голос по образцу — у озвучки шлюза srvllm"),
        ));
    }
    if probing.contains(uid)? {
        return Ok(Some(
            obj!(py,"code"=>"busy","message"=>"проба уже идёт — дождитесь её"),
        ));
    }
    Ok(None)
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(voice_query, m)?)?;
    m.add_function(wrap_pyfunction!(voice_sample_query, m)?)?;
    m.add_function(wrap_pyfunction!(voice_activate, m)?)?;
    m.add_function(wrap_pyfunction!(voice_insert, m)?)?;
    m.add_function(wrap_pyfunction!(voice_draft_payload, m)?)?;
    m.add_function(wrap_pyfunction!(voice_live_draft, m)?)?;
    m.add_function(wrap_pyfunction!(voice_retirement, m)?)?;
    m.add_function(wrap_pyfunction!(voice_samples_index, m)?)?;
    m.add_function(wrap_pyfunction!(voice_retired, m)?)?;
    m.add_function(wrap_pyfunction!(voice_replace, m)?)?;
    m.add_function(wrap_pyfunction!(voice_add, m)?)?;
    m.add_function(wrap_pyfunction!(voice_drop, m)?)?;
    m.add_function(wrap_pyfunction!(voice_order, m)?)?;
    m.add_function(wrap_pyfunction!(voice_restore_allowed, m)?)?;
    m.add_function(wrap_pyfunction!(voice_probe_error, m)?)?;
    Ok(())
}
