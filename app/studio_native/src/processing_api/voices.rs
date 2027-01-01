//! Черновики голоса, проверка версии и работа с корзиной.
use super::{prefix, recordings::new_id};
use crate::{
    async_task::{Task, Value},
    audio_updates::{voice_move_to_trash, voice_update_name},
    narration::voice_details,
    sqlite::Obj,
    translation_intake::fail,
    voice_changes::{
        checked, voice_can_restore, voice_change_sample, voice_commit_batch, voice_discard_drafts,
    },
    voice_editor::voice_draft_payload,
    voice_samples::voice_title,
};
use pyo3::prelude::*;
use pyo3::types::PyDict;

#[pyfunction]
fn voice_read_details<'py>(uid: &Obj<'py>, id: &Obj<'py>) -> PyResult<Bound<'py, PyDict>> {
    let app = id.py().import("voices")?;
    let row = app.call_method1("_row", (uid, id))?;
    let samples = app.call_method1("_samples", (uid, id))?;
    let revision = app.call_method1("_revision", (&row, &samples))?;
    voice_details(&row, &samples, revision.extract()?)
}

#[pyfunction]
fn voice_sample_title_input<'py>(value: &Obj<'py>) -> PyResult<Obj<'py>> {
    let app = value.py().import("voices")?;
    checked(
        &app,
        voice_title(value, app.getattr("NAME_MAX")?.extract()?),
    )
}

#[pyfunction]
fn voice_save_draft(uid: i64, wav: Value, duration: Value) -> Task {
    Task::new(move |io| async move {
        let id = io
            .wait(|py| {
                py.import("media")?
                    .call_method1("save_async", (uid, wav, "audio/wav", "voice-sample.wav"))
            })
            .await?;
        Python::attach(|py| {
            let app = py.import("voices")?;
            let payload = voice_draft_payload(
                uid,
                id.bind(py),
                duration.bind(py),
                &app.getattr("clock")?.call_method0("NOW")?,
                &app.getattr("DRAFT_SEC")?,
            )?;
            app.getattr("security")?
                .call_method1("encrypt", (payload,))?
                .call_method1("decode", ("ascii",))
                .map(Bound::unbind)
        })
    })
}

fn drafts<'py>(app: &Obj<'py>, uid: &Obj<'py>) -> PyResult<Obj<'py>> {
    app.py()
        .import("functools")?
        .call_method1("partial", (app.getattr("_draft")?, uid))
}

#[pyfunction]
fn voice_discard_request(uid: &Obj<'_>, uploads: &Obj<'_>) -> PyResult<()> {
    let app = uid.py().import("voices")?;
    voice_discard_drafts(
        &app.getattr("state")?.getattr("DB")?,
        uid,
        uploads,
        &drafts(&app, uid)?,
    )
}

#[pyfunction]
fn voice_save_request<'py>(
    uid: &Obj<'py>,
    id: &Obj<'py>,
    body: &Obj<'py>,
    batch: bool,
) -> PyResult<Obj<'py>> {
    let py = id.py();
    let app = py.import("voices")?;
    let db = app.getattr("state")?.getattr("DB")?;
    if batch {
        voice_commit_batch(
            &db,
            uid,
            id,
            body,
            &drafts(&app, uid)?,
            wrap_pyfunction!(new_id, py)?.as_any(),
        )?;
        app.getattr("log")?.call_method1(
            "info",
            ("пользователь %d: голос %s сохранён", uid, prefix(id)?),
        )?;
    } else {
        app.call_method1("_row", (uid, id))?;
        let name = app.call_method1("_title", (body.getattr("name")?,))?;
        voice_update_name(&db, &name, id, uid)?;
    }
    app.call_method1("_out", (app.call_method1("_row", (uid, id))?,))
}

#[pyfunction]
fn voice_trash_request(uid: &Obj<'_>, id: &Obj<'_>, sample: Option<&Obj<'_>>) -> PyResult<()> {
    let app = uid.py().import("voices")?;
    let db = app.getattr("state")?.getattr("DB")?;
    let label = if let Some(sample) = sample {
        voice_change_sample(&db, uid, id, sample, None)?;
        "пользователь %d: образец голоса %s в корзине"
    } else {
        app.call_method1("_row", (uid, id))?;
        voice_move_to_trash(&db, &app.getattr("clock")?.call_method0("NOW")?, id)?;
        "пользователь %d: голос %s в корзине"
    };
    app.getattr("log")?
        .call_method1("info", (label, uid, prefix(id)?))?;
    Ok(())
}

#[pyfunction]
fn voice_restore_check(user_id: &Obj<'_>, ids: &Obj<'_>) -> PyResult<()> {
    let app = user_id.py().import("voices")?;
    let limit = app.getattr("SAMPLES_MAX")?.extract()?;
    if !voice_can_restore(
        &app.getattr("state")?.getattr("DB")?,
        user_id,
        ids,
        &app.getattr("_row")?,
        limit,
    )? {
        return fail(
            &app.getattr("HTTPException")?,
            409,
            "samples",
            &format!("у голоса уже {limit} образцов — удалите лишний, чтобы вернуть этот"),
        );
    }
    Ok(())
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(voice_read_details, m)?)?;
    m.add_function(wrap_pyfunction!(voice_sample_title_input, m)?)?;
    m.add_function(wrap_pyfunction!(voice_save_draft, m)?)?;
    m.add_function(wrap_pyfunction!(voice_discard_request, m)?)?;
    m.add_function(wrap_pyfunction!(voice_save_request, m)?)?;
    m.add_function(wrap_pyfunction!(voice_trash_request, m)?)?;
    m.add_function(wrap_pyfunction!(voice_restore_check, m)?)
}
