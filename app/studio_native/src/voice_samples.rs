//! Подготовка правок образцов голоса. Сервер применяет весь план в одной транзакции.
use crate::agent_json::json_encode;
use crate::digests::sha256_hex;
use crate::speech_records::voice_changes;
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::PySet;
use pyo3::types::{PyDict, PyList};
type Value<'py> = Bound<'py, PyAny>;
type List<'py> = Bound<'py, PyList>;
type Dict<'py> = Bound<'py, PyDict>;

#[pyfunction]
pub(super) fn voice_revision(voice: &Value<'_>, samples: &Value<'_>) -> PyResult<String> {
    let py = voice.py();
    let rows = PyList::empty(py);
    for sample in samples.try_iter()? {
        let fields = PyList::empty(py);
        fields.call_method1("extend", (sample?,))?;
        rows.append(fields)?;
    }
    let snapshot = PyList::new(
        py,
        [
            voice.get_item("name")?,
            voice.get_item("media_id")?,
            rows.into_any(),
        ],
    )?;
    let encoded = json_encode(&snapshot, true, true, false, None, None)?;
    sha256_hex(&encoded.call_method1("encode", ("utf-8",))?)
}

#[pyfunction]
pub(super) fn voice_asr_error(text: &Value<'_>, limit: usize) -> PyResult<Option<String>> {
    if !text.is_truthy()? {
        return Ok(Some(
            "в образце не удалось распознать речь — запишите ещё раз или введите текст вручную"
                .to_owned(),
        ));
    }
    Ok((text.len()? > limit)
        .then(|| format!("распознанный текст длиннее {limit} знаков — выберите запись покороче")))
}

#[pyfunction]
pub(super) fn voice_title<'py>(value: &Value<'py>, maximum: usize) -> PyResult<Value<'py>> {
    let name = value.call_method0("strip")?;
    if !(1..=maximum).contains(&name.len()?) {
        return Err(PyValueError::new_err((
            "name",
            format!("имя голоса — от 1 до {maximum} знаков"),
        )));
    }
    Ok(name)
}

#[pyfunction]
pub(super) fn voice_batch_title<'py>(
    body: &Value<'py>,
    maximum: usize,
    samples_max: usize,
) -> PyResult<Value<'py>> {
    let name = voice_title(&body.getattr("name")?, maximum)?;
    let count = body.getattr("samples")?.len()?;
    if count > samples_max || body.getattr("selected")?.ge(count)? {
        return Err(PyValueError::new_err((
            "samples",
            "неверный список образцов голоса",
        )));
    }
    Ok(name)
}

#[pyfunction]
pub(super) fn voice_draft_info<'py>(
    record: &Value<'py>,
    uid: &Value<'py>,
    now: &Value<'py>,
) -> PyResult<Option<(Value<'py>, Value<'py>)>> {
    let fields = record.try_iter()?.collect::<PyResult<Vec<_>>>()?;
    let [purpose, owner, mid, duration, expires] = fields.as_slice() else {
        return Err(PyValueError::new_err("draft"));
    };
    if purpose.eq("voice-draft")? && owner.eq(uid)? && now.le(expires)? {
        return Ok(Some((mid.clone(), duration.clone())));
    }
    Ok(None)
}

#[pyfunction]
pub(super) fn voice_draft_ids<'py>(
    uploads: &Value<'py>,
    resolve: &Value<'py>,
) -> PyResult<Bound<'py, PySet>> {
    let ids = PySet::empty(uploads.py())?;
    for token in uploads.try_iter()? {
        let draft = resolve.call1((token?,))?;
        if draft.is_truthy()? {
            ids.add(draft.get_item(0)?)?;
        }
    }
    Ok(ids)
}

pub(super) const INSERT: &str = "INSERT INTO voice_samples(id,voice_id,user_id,ref_text,media_id,duration,created) VALUES (?, ?, ?, ?, ?, ?, ?)";
pub(super) const TRASH: &str = "INSERT INTO voice_sample_trash(id, deleted) VALUES (?, ?)";

#[pyfunction]
pub(super) fn voice_archive<'py>(
    sample: &Value<'py>,
    archived: &Value<'py>,
    now: &Value<'py>,
) -> PyResult<Value<'py>> {
    let fields = (
        archived,
        sample.get_item("voice_id")?,
        sample.get_item("user_id")?,
        sample.get_item("ref_text")?,
        sample.get_item("media_id")?,
        sample.get_item("duration")?,
        now,
    );
    Ok(((INSERT, fields), (TRASH, (archived, now)))
        .into_pyobject(sample.py())?
        .into_any())
}

type VoiceBatch<'py> = (Option<Value<'py>>, List<'py>, Bound<'py, PySet>);

#[pyfunction]
pub(super) fn voice_batch_queries<'py>(
    uid: &Value<'py>,
    voice: &Value<'py>,
    name: &Value<'py>,
    plan: &List<'py>,
    old: &Dict<'py>,
    selected: usize,
    creating: bool,
) -> PyResult<VoiceBatch<'py>> {
    let py = plan.py();
    let none = py.None().into_bound(py);
    let (changes, active, retired) =
        voice_changes(plan, old, selected, if creating { voice } else { &none })?;
    // voices_sample_ai уже создаёт первый образец при вставке голоса.
    let create = if creating {
        let first = plan.get_item(0)?;
        let sql = "INSERT OR IGNORE INTO voices(id, user_id, name, ref_text, media_id, duration, created) \
                 VALUES (?, ?, ?, ?, ?, ?, ?)";
        let values = (
            voice,
            uid,
            name,
            first.get_item(1)?,
            first.get_item(2)?,
            first.get_item(3)?,
            first.get_item(4)?,
        );
        Some((sql, values).into_pyobject(py)?.into_any())
    } else {
        None
    };
    let updates = PyList::empty(py);
    for change in changes {
        let (insert, archive, fields): (bool, Value, Value) = change.extract()?;
        if insert {
            let values = (
                fields.get_item(0)?,
                voice,
                uid,
                fields.get_item(1)?,
                fields.get_item(2)?,
                fields.get_item(3)?,
                fields.get_item(4)?,
            );
            updates.append((archive, INSERT, values))?;
        } else {
            updates.append((
                archive,
                "UPDATE voice_samples SET ref_text = ?, media_id = ?, duration = ? WHERE id = ?",
                fields,
            ))?;
        }
    }
    if let Some(active) = active {
        updates.append((
            py.None(),
            "UPDATE voices SET name = ?, ref_text = ?, media_id = ?, duration = ? WHERE id = ?",
            (
                name,
                active.get_item(0)?,
                active.get_item(1)?,
                active.get_item(2)?,
                voice,
            ),
        ))?;
    }
    Ok((create, updates, retired))
}

#[pyfunction]
pub(super) fn voice_sample_title(voice: &Value<'_>, index: usize) -> PyResult<String> {
    let name = if voice.is_truthy()? {
        voice.get_item("name")?.str()?.to_string()
    } else {
        String::new()
    };
    Ok(format!("{name} · {index}"))
}

#[pyfunction]
pub(super) fn voice_restore_counts<'py>(
    uid: &Value<'py>,
    ids: &Value<'py>,
) -> PyResult<(&'static str, Value<'py>)> {
    let args = (uid, json_encode(ids, true, true, false, None, None)?).into_pyobject(uid.py())?;
    Ok((
        "SELECT voice_id, count(*) FROM voice_samples WHERE user_id = ? \
        AND id IN (SELECT value FROM json_each(?)) GROUP BY voice_id",
        args.into_any(),
    ))
}

#[pyfunction]
pub(super) fn voice_media<'py>(
    row: &Value<'py>,
    samples: &Value<'py>,
) -> PyResult<Bound<'py, PySet>> {
    let ids = PySet::empty(row.py())?;
    for sample in samples.try_iter()? {
        ids.add(sample?.get_item(0)?)?;
    }
    ids.add(row.get_item("media_id")?)?;
    Ok(ids)
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(voice_revision, m)?)?;
    m.add_function(wrap_pyfunction!(voice_asr_error, m)?)?;
    m.add_function(wrap_pyfunction!(voice_title, m)?)?;
    m.add_function(wrap_pyfunction!(voice_batch_title, m)?)?;
    m.add_function(wrap_pyfunction!(voice_draft_info, m)?)?;
    m.add_function(wrap_pyfunction!(voice_draft_ids, m)?)?;
    m.add_function(wrap_pyfunction!(voice_archive, m)?)?;
    m.add_function(wrap_pyfunction!(voice_batch_queries, m)?)?;
    m.add_function(wrap_pyfunction!(voice_sample_title, m)?)?;
    m.add_function(wrap_pyfunction!(voice_restore_counts, m)?)?;
    m.add_function(wrap_pyfunction!(voice_media, m)?)?;
    Ok(())
}
