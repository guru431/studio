//! Обновление образцов и выбранного голоса в одной транзакции.
use crate::audio_execution::voice_retire_unused;
use crate::narration_operations::voice_commit_sample;
use crate::samples::{sample_plan, sample_range, sample_text};
use crate::sqlite::{Db, Obj, write};
use crate::translation_intake::fail;
use crate::voice_editor::{
    voice_add, voice_drop, voice_order, voice_replace, voice_restore_allowed, voice_retired,
    voice_samples_index,
};
use crate::voice_samples::{
    voice_archive, voice_batch_queries, voice_batch_title, voice_draft_ids, voice_media,
    voice_restore_counts, voice_revision, voice_sample_title, voice_title,
};
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PySet, PyTuple};

type Readers<'py> = (Obj<'py>, Obj<'py>, Obj<'py>);
type Recording<'py> = (Obj<'py>, Obj<'py>, Obj<'py>, Obj<'py>);

pub(super) fn checked<T>(app: &Obj<'_>, value: PyResult<T>) -> PyResult<T> {
    let py = app.py();
    match value {
        Err(e) if e.is_instance_of::<PyValueError>(py) => {
            let args = e.value(py).getattr("args")?;
            Err(PyErr::from_value(
                app.call_method1("_bad", args.cast::<PyTuple>()?)?,
            ))
        }
        other => other,
    }
}

#[pyfunction]
pub(super) fn voice_input<'py>(
    fields: &Obj<'py>,
    title: bool,
) -> PyResult<(String, Option<Obj<'py>>)> {
    let app = fields.py().import("voices")?;
    let raw = fields.call_method1("get", ("text", ""))?;
    let text = checked(
        &app,
        sample_text(raw.extract()?, app.getattr("TEXT_MAX")?.extract()?),
    )?;
    let name = if title {
        Some(checked(
            &app,
            voice_title(
                &fields.call_method1("get", ("name", ""))?,
                app.getattr("NAME_MAX")?.extract()?,
            ),
        )?)
    } else {
        None
    };
    Ok((text.to_owned(), name))
}

#[pyfunction]
pub(super) fn voice_sample_input<'py>(
    fields: &Obj<'py>,
    mime: &Obj<'py>,
) -> PyResult<(f64, f64, Obj<'py>, Obj<'py>)> {
    let py = fields.py();
    let app = py.import("voices")?;
    let (start, length) = match sample_range(
        fields,
        app.getattr("SAMPLE_MIN")?.extract()?,
        app.getattr("SAMPLE_MAX")?.extract()?,
    ) {
        Err(e) if e.is_instance_of::<PyValueError>(py) => {
            return fail(
                &app.getattr("HTTPException")?,
                422,
                "range",
                "начало и конец должны задавать фрагмент длительностью 5–60 секунд",
            );
        }
        result => result?,
    };
    let extension = app
        .getattr("media")?
        .getattr("EXT")?
        .call_method1("get", (mime, ".bin"))?;
    let temp = app.getattr("audio")?.getattr("temp")?;
    Ok((
        start,
        length,
        temp.call1((extension,))?,
        temp.call1((".wav",))?,
    ))
}

#[pyfunction]
pub(super) fn voice_discard_drafts<'py>(
    db: &Obj<'py>,
    uid: &Obj<'py>,
    uploads: &Obj<'py>,
    resolve: &Obj<'py>,
) -> PyResult<()> {
    let media = db.py().import("media")?;
    write(db, false, || {
        let drafts = voice_draft_ids(uploads, resolve)?;
        voice_retire_unused(
            db,
            uid,
            &drafts,
            &media.getattr("referenced")?,
            &media.getattr("queue")?,
        )
    })
}

fn archive(db: &Obj<'_>, sample: &Obj<'_>, now: &Obj<'_>, new_id: &Obj<'_>) -> PyResult<()> {
    for query in voice_archive(sample, &new_id.call0()?.getattr("hex")?, now)?.try_iter()? {
        db.call_method1("execute", query?.cast::<PyTuple>()?)?;
    }
    Ok(())
}

#[pyfunction]
pub(super) fn voice_commit_batch<'py>(
    db: &Obj<'py>,
    uid: &Obj<'py>,
    voice: &Obj<'py>,
    body: &Obj<'py>,
    load: &Obj<'py>,
    new_sample: &Obj<'py>,
) -> PyResult<()> {
    let app = db.py().import("voices")?;
    let name = checked(
        &app,
        voice_batch_title(
            body,
            app.getattr("NAME_MAX")?.extract()?,
            app.getattr("SAMPLES_MAX")?.extract()?,
        ),
    )?;
    write(db, false, || {
        app.getattr("operations")?.call_method1("check", (uid,))?;
        if !apply_batch(db, uid, voice, body, &name, &app, (load, new_sample))? {
            return fail(
                &app.getattr("HTTPException")?,
                409,
                "changed",
                "голос изменён — откройте его ещё раз",
            );
        }
        Ok(())
    })
}

fn apply_batch<'py>(
    db: &Obj<'py>,
    uid: &Obj<'py>,
    voice: &Obj<'py>,
    body: &Obj<'py>,
    name: &Obj<'py>,
    app: &Obj<'py>,
    draft: (&Obj<'py>, &Obj<'py>),
) -> PyResult<bool> {
    let now = app.getattr("clock")?.getattr("NOW")?;
    let new_id = app.getattr("uuid")?.getattr("uuid4")?;
    let revision = body.getattr("revision")?;
    let creating = revision.is_none();
    let samples = if creating {
        PyList::empty(db.py()).into_any()
    } else {
        let rows = app.call_method1("_samples", (uid, voice))?;
        if !revision.eq(voice_revision(
            &app.call_method1("_row", (uid, voice))?,
            &rows,
        )?)? {
            return Ok(false);
        }
        rows
    };
    let old = voice_samples_index(&samples)?;
    let none = db.py().None().into_bound(db.py());
    let plan = checked(
        app,
        sample_plan(
            &body.getattr("samples")?,
            &old,
            if creating { voice } else { &none },
            draft.0,
            draft.1,
            &now,
            app.getattr("TEXT_MAX")?.extract()?,
        ),
    )?;
    let selected = body.getattr("selected")?.extract()?;
    let (create, updates, retired) =
        voice_batch_queries(uid, voice, name, &plan, &old, selected, creating)?;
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
    recording: Recording<'py>,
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
pub(super) fn voice_receive_sample<'py>(
    db: &Obj<'py>,
    uid: i64,
    voice: &Obj<'py>,
    recording: Recording<'py>,
    previous: &Obj<'py>,
) -> PyResult<Bound<'py, PyDict>> {
    let app = db.py().import("voices")?;
    let text = recording.2.clone();
    let duration = recording.3.clone();
    let id = write(db, false, || {
        app.getattr("operations")?.call_method1("check", (uid,))?;
        voice_commit_sample(
            db,
            uid,
            voice,
            recording,
            previous,
            (
                app.getattr("_row")?,
                app.getattr("_sample_row")?,
                app.getattr("_select")?,
            ),
            (
                app.getattr("SAMPLES_MAX")?.extract()?,
                app.getattr("clock")?.getattr("NOW")?,
                app.getattr("uuid")?.getattr("uuid4")?,
            ),
            (app.getattr("_bad")?, app.getattr("HTTPException")?),
        )
    })?;
    Ok(obj!(db.py(), "id"=>id, "text"=>text, "duration"=>duration))
}

#[pyfunction]
pub(super) fn voice_change_sample<'py>(
    db: &Obj<'py>,
    uid: &Obj<'py>,
    voice: &Obj<'py>,
    id: &Obj<'py>,
    body: Option<&Obj<'py>>,
) -> PyResult<Option<Bound<'py, PyDict>>> {
    let app = db.py().import("voices")?;
    let sample = app.call_method1("_sample_row", (uid, voice, id))?;
    let read = app.getattr("_row")?;
    let select = app.getattr("_select")?;
    if let Some(body) = body {
        let text = body.getattr("text")?;
        let text = if text.is_none() {
            sample.get_item("ref_text")?
        } else {
            checked(
                &app,
                sample_text(text.extract()?, app.getattr("TEXT_MAX")?.extract()?),
            )?
            .into_pyobject(db.py())?
            .into_any()
        };
        let active = body.getattr("active")?.is_truthy()?;
        return write(db, false, || {
            voice_edit_text(db, uid, voice, &sample, &text, active, (read, select)).map(Some)
        });
    }
    write(db, false, || {
        if !voice_remove_member(
            db,
            uid,
            voice,
            &sample,
            &app.getattr("clock")?.getattr("NOW")?,
            (read, app.getattr("_samples")?, select),
        )? {
            return fail(
                &app.getattr("HTTPException")?,
                422,
                "samples",
                "нужен хотя бы один образец голоса",
            );
        }
        Ok(None)
    })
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
pub(super) fn voice_can_restore(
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
pub(super) fn voice_purge<'py>(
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
    m.add_function(wrap_pyfunction!(voice_input, m)?)?;
    m.add_function(wrap_pyfunction!(voice_sample_input, m)?)?;
    m.add_function(wrap_pyfunction!(voice_discard_drafts, m)?)?;
    m.add_function(wrap_pyfunction!(voice_receive_sample, m)?)?;
    m.add_function(wrap_pyfunction!(voice_change_sample, m)?)?;
    m.add_function(wrap_pyfunction!(voice_commit_batch, m)?)?;
    m.add_function(wrap_pyfunction!(voice_save_recording, m)?)?;
    m.add_function(wrap_pyfunction!(voice_edit_text, m)?)?;
    m.add_function(wrap_pyfunction!(voice_remove_member, m)?)?;
    m.add_function(wrap_pyfunction!(voice_trash_title, m)?)?;
    m.add_function(wrap_pyfunction!(voice_can_restore, m)?)?;
    m.add_function(wrap_pyfunction!(voice_purge, m)?)?;
    Ok(())
}
