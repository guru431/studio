//! Обновление образцов и выбранного голоса в одной транзакции.
use crate::sqlite::{Db, Obj};
use crate::voice_editor::{
    voice_add, voice_drop, voice_order, voice_replace, voice_restore_allowed, voice_retired,
    voice_samples_index,
};
use crate::voice_samples::{
    voice_archive, voice_batch_queries, voice_media, voice_restore_counts, voice_revision,
    voice_sample_title,
};
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PySet, PyTuple};

type Readers<'py> = (Obj<'py>, Obj<'py>, Obj<'py>);

fn archive(db: &Obj<'_>, sample: &Obj<'_>, now: &Obj<'_>, new_id: &Obj<'_>) -> PyResult<()> {
    for query in voice_archive(sample, &new_id.call0()?.getattr("hex")?, now)?.try_iter()? {
        db.call_method1("execute", query?.cast::<PyTuple>()?)?;
    }
    Ok(())
}

#[pyfunction]
fn voice_commit_batch<'py>(
    db: &Obj<'py>,
    uid: &Obj<'py>,
    voice: &Obj<'py>,
    body: &Obj<'py>,
    name: &Obj<'py>,
    readers: Readers<'py>,
    clock: (Obj<'py>, Obj<'py>),
) -> PyResult<bool> {
    let (read, samples_of, prepare) = readers;
    let (now, new_id) = clock;
    let revision = body.getattr("revision")?;
    let creating = revision.is_none();
    let samples = if creating {
        PyList::empty(db.py()).into_any()
    } else {
        let rows = samples_of.call1((uid, voice))?;
        if !revision.eq(voice_revision(&read.call1((uid, voice))?, &rows)?)? {
            return Ok(false);
        }
        rows
    };
    let old = voice_samples_index(&samples)?;
    let plan = prepare.call1((uid, body, &old, creating.then_some(voice)))?;
    let selected = body.getattr("selected")?.extract()?;
    let (create, updates, retired) =
        voice_batch_queries(uid, voice, name, plan.cast()?, &old, selected, creating)?;
    if let Some(q) = create {
        if !db
            .call_method1("execute", q.cast::<PyTuple>()?)?
            .getattr("rowcount")?
            .is_truthy()?
        {
            return Ok(false);
        }
    }
    for update in updates {
        let (previous, sql, args): (Obj, Obj, Obj) = update.extract()?;
        if !previous.is_none() {
            archive(db, &previous, &now.call0()?, &new_id)?;
        }
        db.call_method1("execute", (sql, args))?;
    }
    if !creating {
        // Удалённые из списка образцы остаются в корзине со своими файлами.
        let (sql, args) = voice_retired(&retired, &now.call0()?)?;
        db.batch(sql, args)?;
    }
    Ok(true)
}

#[pyfunction]
pub(super) fn voice_save_recording<'py>(
    db: &Obj<'py>,
    uid: i64,
    voice: &Obj<'py>,
    recording: (Obj<'py>, Obj<'py>, Obj<'py>, Obj<'py>),
    previous: &Obj<'py>,
    readers: Readers<'py>,
    limits: (usize, Obj<'py>, Obj<'py>),
) -> PyResult<Option<Obj<'py>>> {
    let (mut ident, media, text, duration) = recording;
    let (read, sample_row, select) = readers;
    let (maximum, now, new_id) = limits;
    let current = read.call1((uid, voice))?;
    if previous.is_none() {
        if current.get_item("sample_count")?.ge(maximum)? {
            return Ok(None);
        }
        ident = new_id.call0()?.getattr("hex")?;
        let (sql, args) = voice_add(uid, voice, &ident, &text, &media, &duration, &now.call0()?)?;
        db.run(sql, args)?;
    } else {
        let sample = sample_row.call1((uid, voice, &ident))?;
        let Some(change) = voice_replace(&current, previous, &sample, &media, &text, &duration)?
        else {
            return Ok(None);
        };
        archive(db, &sample, &now.call0()?, &new_id)?;
        let (sql, args, active): (Obj, Obj, bool) = change.extract()?;
        db.call_method1("execute", (sql, args))?;
        if active {
            select.call1((uid, voice, &ident))?;
        }
    }
    Ok(Some(ident))
}

#[pyfunction]
fn voice_edit_text<'py>(
    db: &Obj<'py>,
    uid: &Obj<'py>,
    voice: &Obj<'py>,
    sample: &Obj<'py>,
    text: &Obj<'py>,
    active: bool,
    readers: (Obj<'py>, Obj<'py>),
) -> PyResult<Bound<'py, PyDict>> {
    let (read, select) = readers;
    let id = sample.get_item("id")?;
    db.run(
        "UPDATE voice_samples SET ref_text = ? WHERE id = ? AND user_id = ?",
        (text, &id, uid),
    )?;
    if active
        || read
            .call1((uid, voice))?
            .get_item("media_id")?
            .eq(sample.get_item("media_id")?)?
    {
        select.call1((uid, voice, &id))?;
    }
    Ok(obj!(db.py(),"id"=>id,"text"=>text,"duration"=>sample.get_item("duration")?))
}

#[pyfunction]
fn voice_remove_member(
    db: &Obj<'_>,
    uid: &Obj<'_>,
    voice: &Obj<'_>,
    sample: &Obj<'_>,
    now: &Obj<'_>,
    readers: Readers<'_>,
) -> PyResult<bool> {
    let (read, samples_of, select) = readers;
    let Some(change) = voice_drop(&read.call1((uid, voice))?, sample, now)? else {
        return Ok(false);
    };
    let (sql, args, active): (Obj, Obj, bool) = change.extract()?;
    db.call_method1("execute", (sql, args))?;
    if active {
        let first = samples_of
            .call1((uid, voice))?
            .get_item(0)?
            .get_item("id")?;
        select.call1((uid, voice, first))?;
    }
    Ok(true)
}

#[pyfunction]
fn voice_trash_title(db: &Obj<'_>, row: &Obj<'_>) -> PyResult<String> {
    let queries = voice_order(row)?;
    let one = |i: usize| {
        db.call_method1("execute", queries.get_item(i)?.cast::<PyTuple>()?)?
            .call_method0("fetchone")
    };
    voice_sample_title(&one(0)?, one(1)?.get_item(0)?.extract()?)
}

#[pyfunction]
fn voice_can_restore(
    db: &Obj<'_>,
    uid: &Obj<'_>,
    ids: &Obj<'_>,
    read: &Obj<'_>,
    maximum: usize,
) -> PyResult<bool> {
    let (sql, args) = voice_restore_counts(uid, ids)?;
    let counts = db.all(sql, args)?;
    voice_restore_allowed(uid.extract()?, &counts, read, maximum)
}

#[pyfunction]
fn voice_purge<'py>(
    db: &Obj<'py>,
    uid: &Obj<'py>,
    ident: &Obj<'py>,
    sample: bool,
) -> PyResult<Option<Bound<'py, PySet>>> {
    let table = if sample { "voice_samples" } else { "voices" };
    let row = db.one(
        &format!("SELECT media_id FROM {table} WHERE id = ? AND user_id = ?"),
        (ident, uid),
    )?;
    if row.is_none() {
        return Ok(None);
    }
    let samples = if sample {
        PyTuple::empty(db.py()).into_any()
    } else {
        db.run(
            "SELECT media_id FROM voice_samples WHERE voice_id = ? AND user_id = ?",
            (ident, uid),
        )?
    };
    let mids = voice_media(&row, &samples)?;
    db.run(
        &format!("DELETE FROM {table} WHERE id = ? AND user_id = ?"),
        (ident, uid),
    )?;
    Ok(Some(mids))
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(voice_commit_batch, m)?)?;
    m.add_function(wrap_pyfunction!(voice_save_recording, m)?)?;
    m.add_function(wrap_pyfunction!(voice_edit_text, m)?)?;
    m.add_function(wrap_pyfunction!(voice_remove_member, m)?)?;
    m.add_function(wrap_pyfunction!(voice_trash_title, m)?)?;
    m.add_function(wrap_pyfunction!(voice_can_restore, m)?)?;
    m.add_function(wrap_pyfunction!(voice_purge, m)?)?;
    Ok(())
}
