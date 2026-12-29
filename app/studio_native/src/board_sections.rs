//! Опрос очередей разных разделов. Порядок важен при одинаковом времени записей.
use crate::board_sources::{board_answers, board_gallery, board_history_rows, board_speech};
use crate::job_activity::activity_page;
use crate::job_board::{job_descriptions, job_scans};
use crate::job_panels::job_panels;
use crate::media_completion::media_details;
use crate::sqlite::Obj;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PyTuple};

type Dict<'py> = Bound<'py, PyDict>;
type List<'py> = Bound<'py, PyList>;
type Labels<'py> = (Dict<'py>, Obj<'py>, Dict<'py>, Obj<'py>, Obj<'py>);
type Sources<'py> = (
    Obj<'py>,
    Obj<'py>,
    Obj<'py>,
    Obj<'py>,
    Obj<'py>,
    Obj<'py>,
    Obj<'py>,
);
type Services<'py> = (Obj<'py>, Obj<'py>, Obj<'py>, Obj<'py>, Obj<'py>, Obj<'py>);

#[pyfunction]
#[allow(clippy::too_many_arguments)]
fn board_sections<'py>(
    db: &Obj<'py>,
    uid: &Obj<'py>,
    after: &Obj<'py>,
    hidden: &Obj<'py>,
    labels: Labels<'py>,
    sources: Sources<'py>,
    services: Services<'py>,
    limits: (Obj<'py>, Obj<'py>, usize, f64),
) -> PyResult<List<'py>> {
    let py = db.py();
    let (states, cancel, models, titles, running) = labels;
    let (images, videos, transcripts, ocr, translate, speech, chat) = sources;
    let (locks, push, active, card, item, clock) = services;
    let (terminal, limit, length, recent) = limits;
    let output = PyList::empty(py);
    let account = uid.extract::<i64>()?;
    let since = after.extract::<f64>()?;
    let rows = |table: &str, columns: &str, skip| {
        board_history_rows(
            db,
            (table, columns),
            uid,
            &running.get_item(table)?,
            &terminal,
            skip,
            (after.clone(), limit.clone()),
        )
    };
    let empty = || (String::new(), PyTuple::empty(py));
    let panels =
        |section: &str, table: &str, columns: &str, jobs: Obj<'py>, skip| -> PyResult<()> {
            let (going, done) = rows(table, columns, skip)?;
            let unread = if section == "ocr" {
                let ids = PyList::empty(py);
                for row in done.try_iter()? {
                    let row = row?;
                    if row.get_item("state")?.eq("done")? {
                        ids.append(row.get_item("id")?)?;
                    }
                }
                push.call_method1("unread_scans", (ids,))?
            } else {
                PyTuple::empty(py).into_any()
            };
            let notice = push
                .getattr("JOB_NOTICES")?
                .get_item("scans")?
                .get_item(2)?
                .get_item("ru")?;
            let path = cancel.get_item(section)?;
            let labels = (states.clone(), path.extract()?, models.clone());
            let items = job_panels(
                section,
                &going.add(done)?,
                jobs.cast()?,
                labels,
                &card,
                &transcripts.getattr("waiting")?,
                (unread, notice),
            )?;
            output.call_method1("extend", (items,))?;
            Ok(())
        };
    panels("photo", "images", "*", images.getattr("JOBS")?, empty())?;
    for row in job_descriptions(
        account,
        &images.getattr("JOBS")?.call_method0("values")?,
        &images.getattr("TEXT_KINDS")?,
        since,
        &titles,
        &states,
        &cancel.get_item("photo")?,
        &card,
    )? {
        output.append(row)?;
    }
    panels(
        "video",
        "videos",
        "*",
        videos.getattr("TRANSFERS")?,
        empty(),
    )?;
    let gallery = board_gallery(
        db,
        uid,
        after,
        images.getattr("MCP_PHOTOS")?.extract()?,
        videos.getattr("MCP_VIDEOS")?.extract()?,
        &active,
        &cancel,
    )?;
    output.call_method1("extend", (gallery,))?;
    panels(
        "transcribe",
        "transcripts",
        "*",
        transcripts.getattr("JOBS")?,
        empty(),
    )?;
    let skip = job_scans(
        locks
            .call_method1("hidden_scans", (uid, hidden))?
            .extract()?,
        uid,
        ocr.getattr("SERVED")?.extract()?,
    )?;
    panels("ocr", "scans", "*", ocr.getattr("JOBS")?, skip)?;
    let skip = locks
        .call_method1("hidden_translations", (uid, hidden))?
        .extract()?;
    panels(
        "translate",
        "translations",
        "id, name, state, detail, created, finished",
        translate.getattr("JOBS")?,
        skip,
    )?;
    let columns = format!(
        "id, user_id, chat_id, created, queued, state, detail, finished, substr(text, 1, {}) AS text",
        length.saturating_add(1)
    );
    let (going, done) = rows("speeches", &columns, empty())?;
    let hooks = (
        speech.getattr("JOBS")?.extract()?,
        speech.getattr("waiting")?,
        item,
    );
    let spoken = board_speech(
        db,
        account,
        going.cast()?,
        done.cast()?,
        length,
        clock.call0()?.extract::<f64>()? - recent,
        hooks,
    )?;
    output.call_method1("extend", (spoken,))?;
    if !hidden.contains("chat")? {
        let answers = board_answers(
            db,
            uid,
            since,
            chat.getattr("ANSWERED")?.cast()?,
            chat.getattr("STREAMS")?.cast()?,
            &card,
        )?;
        output.call_method1("extend", (answers,))?;
    }
    Ok(output)
}

#[pyfunction]
fn board_history_page<'py>(
    rows: &List<'py>,
    queues: &Dict<'py>,
    hidden: &Obj<'py>,
    limit: usize,
    uid: &Obj<'py>,
    single: bool,
    collect: &Obj<'py>,
) -> PyResult<Dict<'py>> {
    let page = activity_page(rows, queues, hidden, limit)?;
    if single {
        for item in page.as_any().get_item("items")?.try_iter()? {
            collect.call1((uid, item?))?;
        }
    }
    Ok(page)
}

#[pyfunction]
fn board_history_details<'py>(rows: &List<'py>, info: &Obj<'py>) -> PyResult<()> {
    for row in rows.iter() {
        if row.get_item("section")?.eq("media")? {
            row.call_method1("update", (media_details(info)?,))?;
        }
    }
    Ok(())
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(board_sections, m)?)?;
    m.add_function(wrap_pyfunction!(board_history_page, m)?)?;
    m.add_function(wrap_pyfunction!(board_history_details, m)?)?;
    Ok(())
}
